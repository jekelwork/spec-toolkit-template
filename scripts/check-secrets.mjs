#!/usr/bin/env node
// Lightweight secret gate for staged files, run by the pre-commit hook. Node builtins only, so it works
// before `npm ci` and has no build-time dependencies.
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

// Every file and every size: a secret in a large or binary file is as leaked as one in a small text file.
// A path that does not exist (a deleted file) is skipped; any other error is reported, never skipped.
let failed = false
const files = process.argv.slice(2).filter((f) => {
  try {
    return statSync(f).isFile()
  } catch (error) {
    if (error?.code === 'ENOENT') return false
    console.error(`✖ ${f}: cannot be read (${error?.code ?? 'unknown error'}); check it by hand`)
    failed = true
    return false
  }
})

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

for (const file of files) {
  try {
    const buf = readFileSync(file)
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
        `✖ ${file}: could not be scanned (${error?.code ?? error?.message ?? 'unknown error'}); check it by hand`,
      )
    }
    failed = true
  }
}
if (failed) {
  console.error('\nRefusing to commit. Move the value to .env (git-ignored) or a Secret manifest.')
  process.exit(1)
}
