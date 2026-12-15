#!/usr/bin/env node
// Lightweight secret gate, run by the pre-commit hook. Node builtins only, so it works before `npm ci`
// and has no build-time dependencies.
//   node scripts/check-secrets.mjs --staged   scans what the commit stores: each staged entry's content
//                                             as the Git index holds it (a symlink is its link path;
//                                             a submodule has no content and is skipped)
//   node scripts/check-secrets.mjs <paths>    scans the files at those paths on disk
import { spawnSync } from 'node:child_process'
import { readFileSync, statSync } from 'node:fs'

const PATTERNS = [
  [/-----BEGIN (RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----/, 'private key'],
  [/AKIA[0-9A-Z]{16}/, 'AWS access key id'],
  [/ghp_[A-Za-z0-9]{36}/, 'GitHub personal token'],
  [/gho_[A-Za-z0-9]{36}/, 'GitHub OAuth token'],
  [/ghs_[A-Za-z0-9]{36}/, 'GitHub App installation token'],
  [/ghu_[A-Za-z0-9]{36}/, 'GitHub user-to-server token'],
  [/ghr_[A-Za-z0-9]{36}/, 'GitHub refresh token'],
  [/github_pat_[A-Za-z0-9_]{60,}/, 'GitHub fine-grained token'],
  [/xox[baprs]-[0-9A-Za-z-]{10,}/, 'Slack token'],
  [
    /https:\/\/hooks\.slack\.com\/(services|workflows|triggers)\/[A-Za-z0-9/_-]{20,}/,
    'Slack webhook URL',
  ],
  [/sk-ant-[A-Za-z0-9_-]{20,}/, 'Anthropic API key'],
  [/sk-(?:(?:proj|svcacct)-)?[A-Za-z0-9_-]{32,}/, 'OpenAI-style API key'],
  // Each attempt starts at the start of a base64url run (the lookbehind), and the lookahead checks that
  // the run's first dot-free segment holds `eyJ` plus 10 more characters, so a JWT glued to any prefix
  // is found without quadratic backtracking.
  [
    /(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*?eyJ[A-Za-z0-9_-]{10})[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}/,
    'JWT',
  ],
  [
    /(?:[Cc]lient[_-]?[Ss]ecret|CLIENT[_-]?SECRET)['"]?\s*[=:]\s*['"]?[A-Za-z0-9~._-]{20,}/,
    'client secret assignment',
  ],
  [/AccountKey=[A-Za-z0-9+/=]{60,}/, 'Azure storage account key'],
]

let failed = false

const USAGE = 'usage: check-secrets.mjs --staged | <path>...'
const args = process.argv.slice(2)
const stagedMode = args.length === 1 && args[0] === '--staged'
if (args.length === 0 || (!stagedMode && args.some((arg) => arg.startsWith('-')))) {
  console.error(USAGE)
  process.exit(2)
}

// Control and bidirectional-formatting characters in a printed file name or Git message would change how
// the terminal shows the report, so each is printed as a \uXXXX escape.
function escapeControlCharacters(text) {
  return text.replace(
    /[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069\ufeff]/g,
    (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, '0')}`,
  )
}

// Runs git with an argument array (no shell) and the inherited environment, so GIT_INDEX_FILE is kept.
// The output buffer has no limit: a large staged file must not fail the run.
function git(args, input) {
  // --no-replace-objects: a replace ref must not swap the staged blob for another one.
  const result = spawnSync('git', ['--no-replace-objects', ...args], { maxBuffer: Infinity, input })
  if (result.error) throw new Error(result.error.code ?? result.error.message)
  if (result.signal) throw new Error(`git was stopped by ${result.signal}`)
  if (result.status !== 0) {
    const detail = result.stderr.toString('utf8').trim().split('\n')[0]
    throw new Error(escapeControlCharacters(detail) || `git exited with status ${result.status}`)
  }
  return result.stdout
}

const RAW_DIFF_HEADER =
  /^:(\d{6}) (\d{6}) ([0-9a-f]{40}|[0-9a-f]{64}) ([0-9a-f]{40}|[0-9a-f]{64}) ([ACMT])$/

// The staged entries as { path, id }, read from the Git index. Deletions are left out (nothing is
// stored); submodules (mode 160000) are left out too (no blob). Throws when Git cannot list them.
function listStaged() {
  // Outside a repository `git diff` compares files instead of reading the index, so ask first.
  git(['rev-parse', '--git-dir'])
  // --no-relative: paths are from the repository root even when `diff.relative` is set. --no-renames
  // means R and C never occur.
  const fields = git([
    'diff',
    '--cached',
    '--raw',
    '-z',
    '--no-abbrev',
    '--no-renames',
    '--no-relative',
    '--diff-filter=ACMT',
  ])
    .toString('utf8')
    .split('\0')
  // With -z, each entry is ":<old mode> <new mode> <old id> <new id> <status>", then the path; the
  // output ends with a NUL, so the last field is empty.
  if (fields.length % 2 !== 1 || fields.at(-1) !== '') {
    throw new Error('unexpected output from git diff')
  }
  const entries = []
  for (let i = 0; i < fields.length - 1; i += 2) {
    const header = RAW_DIFF_HEADER.exec(fields[i])
    if (!header || fields[i + 1] === '') throw new Error('unexpected output from git diff')
    const [, , mode, , id] = header
    if (mode === '160000') continue
    entries.push({ path: fields[i + 1], id })
  }
  return entries
}

// The content of each blob id, in order, from one `git cat-file --batch` run (one process per file is
// too slow for a large commit). An id Git cannot read gives an Error instead of its content.
function readBlobs(ids) {
  const out = git(['cat-file', '--batch'], ids.map((id) => `${id}\n`).join(''))
  const unexpected = () => new Error('unexpected output from git cat-file')
  const blobs = []
  let pos = 0
  for (const id of ids) {
    const eol = out.indexOf(10, pos)
    if (eol === -1) throw unexpected()
    const header = out.toString('utf8', pos, eol).split(' ')
    if (header[0] !== id) throw unexpected()
    pos = eol + 1
    if (header.length === 2 && header[1] === 'missing') {
      blobs.push(new Error(`${id} is not readable as a blob`))
      continue
    }
    // "<id> <type> <size>", then the content and a newline.
    if (header.length !== 3 || !/^\d+$/.test(header[2])) throw unexpected()
    const size = Number(header[2])
    if (pos + size >= out.length || out[pos + size] !== 10) throw unexpected()
    blobs.push(
      header[1] === 'blob'
        ? out.subarray(pos, pos + size)
        : new Error(`${id} is not readable as a blob`),
    )
    pos += size + 1
  }
  if (pos !== out.length) throw unexpected()
  return blobs
}

function reportStagedFailure(action, error) {
  console.error(`✖ staged files: could not be ${action} (${error.message}); check them by hand`)
  failed = true
  return []
}

// The staged entries as sources. A failure is reported once and gives no sources.
function stagedSources() {
  let entries
  try {
    entries = listStaged()
  } catch (error) {
    return reportStagedFailure('listed', error)
  }
  if (entries.length === 0) return []
  let blobs
  try {
    blobs = readBlobs(entries.map((entry) => entry.id))
  } catch (error) {
    return reportStagedFailure('read', error)
  }
  return entries.map(({ path }, i) => ({
    label: escapeControlCharacters(path),
    read: () => {
      if (blobs[i] instanceof Error) throw blobs[i]
      return blobs[i]
    },
  }))
}

// A path that does not exist (a deleted file) is skipped; any other error is reported, never skipped.
function pathSources(paths) {
  return paths
    .filter((f) => {
      try {
        return statSync(f).isFile()
      } catch (error) {
        if (error?.code === 'ENOENT') return false
        console.error(
          `✖ ${escapeControlCharacters(f)}: cannot be read (${error?.code ?? 'unknown error'}); check it by hand`,
        )
        failed = true
        return false
      }
    })
    .map((f) => ({ label: escapeControlCharacters(f), read: () => readFileSync(f) }))
}

// Every file and every size: a secret in a large or binary file is as leaked as one in a small text file.
// Each source is { label, read }, where read() returns the bytes to scan.
const sources = stagedMode ? stagedSources() : pathSources(args)

// Offsets of each line start, computed once per file so every match finds its line in O(log n).
function findLineStarts(text) {
  const starts = [0]
  for (let i = text.indexOf('\n'); i !== -1; i = text.indexOf('\n', i + 1)) starts.push(i + 1)
  return starts
}

// Index of the last line start at or before `offset`.
function lineIndexOf(starts, offset) {
  let lo = 0
  let hi = starts.length - 1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (starts[mid] <= offset) lo = mid
    else hi = mid - 1
  }
  return lo
}

for (const { label: file, read } of sources) {
  try {
    const buf = read()
    let text = buf.toString('utf8')
    // Scan every file. With NUL bytes in it, such as UTF-16 text, scan the text with the NULs removed;
    // that leaves the line breaks, so line numbers stay right for ASCII text. Because NULs are removed
    // before matching, patterns must not depend on what follows the value.
    if (buf.includes(0)) text = text.replaceAll('\0', '')
    const lineStarts = findLineStarts(text)
    for (const [re, label] of PATTERNS) {
      // Every match, not the first: a fixture marked `secret-scan:ignore` early in a file must not hide a
      // real key further down it.
      for (const m of text.matchAll(new RegExp(re.source, 'g'))) {
        const index = lineIndexOf(lineStarts, m.index)
        const line = index + 1
        const end = text.indexOf('\n', lineStarts[index])
        const lineText = text.slice(lineStarts[index], end === -1 ? text.length : end)
        // Deliberate fixtures (tests, docs) opt out with this marker after the value, on the same line.
        const matchEnd = m.index + m[0].length - lineStarts[index]
        if (lineText.indexOf('secret-scan:ignore', matchEnd) !== -1) continue
        console.error(`✖ ${file}:${line}: looks like a ${label}`)
        failed = true
      }
    }
  } catch (error) {
    // A token-like run of millions of characters overflows the regex engine's stack.
    if (error instanceof RangeError && !error.code) {
      console.error(`✖ ${file}: has a token-like run too long to scan; check it by hand`)
    } else {
      console.error(
        `✖ ${file}: could not be scanned (${escapeControlCharacters(String(error?.code ?? error?.message ?? 'unknown error'))}); check it by hand`,
      )
    }
    failed = true
  }
}
if (failed) {
  console.error('\nRefusing to commit. Move the value to .env (git-ignored) or a secret manager.')
  process.exit(1)
}
