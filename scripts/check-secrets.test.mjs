import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import {
  chmodSync,
  mkdtempSync,
  mkdirSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { delimiter, dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, test } from 'node:test'

const scanner = fileURLToPath(new URL('./check-secrets.mjs', import.meta.url))
const githubToken = `ghp_${'a'.repeat(36)}`
const openaiKeys = [
  ['legacy', `sk-${'a'.repeat(40)}`],
  ['project', `sk-proj-${'aB1_-'.repeat(10)}`],
  ['service account', `sk-svcacct-${'aB1_-'.repeat(10)}`],
]
let directory
const RUN_LENGTH = 8_000_000 // two runs this long overflow the regex stack (about 6 million each here)

beforeEach(() => {
  directory = mkdtempSync(join(tmpdir(), 'check-secrets-test-'))
})

afterEach(() => {
  rmSync(directory, { recursive: true, force: true })
})

function scan(path, content) {
  const file = join(directory, path)
  mkdirSync(dirname(file), { recursive: true })
  writeFileSync(file, content)
  const result = spawnSync(process.execPath, [scanner, file], { encoding: 'utf8' })
  assert.ifError(result.error)
  assert.equal(result.signal, null)
  return result
}

for (const path of ['.env.example', 'app/.env.example']) {
  test(`rejects credentials in ${path}`, () => {
    const result = scan(path, `TOKEN=${githubToken}\n`)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes(`${path}:1: looks like a GitHub personal token`))
  })
}

test('accepts example environment files with placeholders', () => {
  const result = scan('app/.env.example', 'OPENAI_API_KEY=your-api-key\nTOKEN=\n')
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

test('allows an explicitly ignored fixture in an example environment file', () => {
  const result = scan('app/.env.example', `TOKEN=${githubToken} # secret-scan:ignore\n`)
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

for (const [format, key] of openaiKeys) {
  test(`rejects an OpenAI ${format} key`, () => {
    const result = scan('credentials.txt', `OPENAI_API_KEY=${key}\n`)
    assert.equal(result.status, 1)
    assert.match(result.stderr, /:1: looks like a OpenAI-style API key/)
  })

  test(`allows an explicitly ignored OpenAI ${format} fixture`, () => {
    const result = scan('credentials.txt', `OPENAI_API_KEY=${key} # secret-scan:ignore\n`)
    assert.equal(result.status, 0)
    assert.equal(result.stderr, '')
  })
}

test('an ignored fixture does not hide a later credential', () => {
  const result = scan(
    'app/.env.example',
    `TOKEN=${githubToken} # secret-scan:ignore\nTOKEN=${githubToken}\n`,
  )
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('.env.example:2: looks like a GitHub personal token'))
  assert.ok(!result.stderr.includes('.env.example:1:'))
})

for (const [prefix, label] of [
  ['ghu_', 'GitHub user-to-server token'],
  ['ghr_', 'GitHub refresh token'],
]) {
  const token = `${prefix}${'a'.repeat(36)}`

  test(`rejects a ${label}`, () => {
    const result = scan('credentials.txt', `TOKEN=${token}\n`)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes(`:1: looks like a ${label}`))
  })

  test(`allows an explicitly ignored ${label} fixture`, () => {
    const result = scan('credentials.txt', `TOKEN=${token} # secret-scan:ignore\n`)
    assert.equal(result.status, 0)
    assert.equal(result.stderr, '')
  })
}

test('reports a match on the last line without a trailing newline', () => {
  const result = scan('credentials.txt', `one\ntwo\nTOKEN=${githubToken}`)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('credentials.txt:3: looks like a GitHub personal token'))
})

test('handles CRLF line endings: numbering by newline and the ignore marker', () => {
  const result = scan(
    'credentials.txt',
    `a\r\nTOKEN=${githubToken} # secret-scan:ignore\r\nb\r\nTOKEN=${githubToken}\r\n`,
  )
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('credentials.txt:4: looks like a GitHub personal token'))
  assert.ok(!result.stderr.includes('credentials.txt:2:'))
})

test('scans a file with many matches quickly', () => {
  const fixture = `TOKEN=${githubToken} # secret-scan:ignore\n`
  const count = 30000
  const start = Date.now()
  const result = scan('big.txt', `${fixture.repeat(count)}TOKEN=${githubToken}\n`)
  const elapsed = Date.now() - start
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes(`big.txt:${count + 1}: looks like a GitHub personal token`))
  assert.ok(!result.stderr.includes('big.txt:1:'))
  assert.equal(result.stderr.split('\n').filter((l) => l.startsWith('✖')).length, 1)
  assert.ok(elapsed < 5000, `scan took ${elapsed} ms, expected under 5000 ms`)
})

test('reports a token at column 0 of a line after an ignored line', () => {
  const result = scan('credentials.txt', `x # secret-scan:ignore\n${githubToken}\n`)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('credentials.txt:2: looks like a GitHub personal token'))
  assert.ok(!result.stderr.includes('credentials.txt:1:'))
})

test('scans a long run of JWT-like prefixes quickly and still reports a later token', () => {
  const start = Date.now()
  const result = scan('jwt-run.txt', `${'eyJ'.repeat(80000)}\n${githubToken}\n`)
  const elapsed = Date.now() - start
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('jwt-run.txt:2: looks like a GitHub personal token'))
  assert.ok(elapsed < 5000, `scan took ${elapsed} ms, expected under 5000 ms`)
})

const jwt = `eyJ${'a'.repeat(20)}.eyJ${'b'.repeat(20)}.${'c'.repeat(20)}`
for (const [name, content] of [
  ['after a space', `Authorization: Bearer ${jwt}\n`],
  ['at column 0', `${jwt}\n`],
  ['after =', `TOKEN=${jwt}\n`],
  ['after Bearer%20', `Authorization=Bearer%20${jwt}\n`],
  ['after ?token%3D', `https://example.test/?token%3D${jwt}\n`],
  ['after an escaped newline in JSON', `{"log":"line\\n${jwt}"}\n`],
  ['after token_', `token_${jwt}\n`],
  ['after id-', `id-${jwt}\n`],
]) {
  test(`detects a JWT ${name}`, () => {
    const result = scan('jwt.txt', content)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes('jwt.txt:1: looks like a JWT'))
  })
}

for (const [name, count] of [
  ['17', 17],
  ['200', 200],
]) {
  test(`detects a JWT glued to ${name} base64url characters`, () => {
    const result = scan('jwt-glued.txt', `${'a'.repeat(count)}${jwt}\n`)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes('jwt-glued.txt:1: looks like a JWT'))
  })
}

test('scans a long glued prefix before a real JWT quickly', () => {
  const start = Date.now()
  const result = scan('jwt-glued-long.txt', `${'a'.repeat(200000)}${jwt}\n`)
  const elapsed = Date.now() - start
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('jwt-glued-long.txt:1: looks like a JWT'))
  assert.ok(elapsed < 5000, `scan took ${elapsed} ms, expected under 5000 ms`)
})

test('scans two long JWT-like runs split by a dot quickly and still reports a later token', () => {
  const start = Date.now()
  const result = scan(
    'jwt-dot-run.txt',
    `${'eyJ'.repeat(40000)}.${'eyJ'.repeat(40000)}\n${githubToken}\n`,
  )
  const elapsed = Date.now() - start
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('jwt-dot-run.txt:2: looks like a GitHub personal token'))
  assert.ok(elapsed < 5000, `scan took ${elapsed} ms, expected under 5000 ms`)
})

test('an ignore marker before the value on the same line does not hide it', () => {
  const result = scan(
    'credentials.txt',
    `# secret-scan:ignore\nx secret-scan:ignore TOKEN=${githubToken}\n`,
  )
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('credentials.txt:2: looks like a GitHub personal token'))
})

test('a marker after the value hides only the matches before it on the line', () => {
  const result = scan(
    'credentials.txt',
    `A=${githubToken} # secret-scan:ignore B=${githubToken.replace('ghp_', 'gho_')}\n`,
  )
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('credentials.txt:1: looks like a GitHub OAuth token'))
  assert.ok(!result.stderr.includes('GitHub personal token'))
})

const secretValue = 'a'.repeat(24)
for (const [name, content] of [
  ['camelCase', `clientSecret: "${secretValue}"`],
  ['PascalCase', `ClientSecret = ${secretValue}`],
  ['kebab-case', `client-secret: ${secretValue}`],
  ['mixed Client_Secret', `Client_Secret=${secretValue}`],
  ['upper kebab', `CLIENT-SECRET=${secretValue}`],
  ['snake_case', `client_secret=${secretValue}`],
  ['UPPER_SNAKE', `CLIENT_SECRET=${secretValue}`],
  ['JSON snake_case key', `{"client_secret": "${secretValue}"}`],
  ['JSON PascalCase key', `{"ClientSecret": "${secretValue}"}`],
  ['single-quoted key', `{'clientSecret': '${secretValue}'}`],
]) {
  test(`rejects a client secret assignment: ${name}`, () => {
    const result = scan('config.txt', `${content}\n`)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes('config.txt:1: looks like a client secret assignment'))
  })
}

test('rejects a hard-coded fallback after a process.env reference', () => {
  const fallback = ['clientSecret: process.env', 'CLIENT_SECRET'].join('.')
  const result = scan('config.js', `${fallback} || '${secretValue}',\n`)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('config.js:1: looks like a client secret assignment'))
})

test('allows a process.env reference marked with the ignore marker', () => {
  const result = scan(
    'config.js',
    'clientSecret: process.env.OAUTH_CLIENT_SECRET # secret-scan:ignore\n',
  )
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

test('detects a JWT whose header is {"alg":"HS256"}', () => {
  const result = scan(
    'jwt-hs256.txt',
    `eyJhbGciOiJIUzI1NiJ9.eyJ${'b'.repeat(20)}.${'c'.repeat(20)}\n`,
  )
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('jwt-hs256.txt:1: looks like a JWT'))
})

test('reports a file with a too-long token-like run and still scans the next file', () => {
  const long = join(directory, 'long.txt')
  const other = join(directory, 'other.txt')
  writeFileSync(long, `eyJ${'a'.repeat(RUN_LENGTH)}.eyJ${'b'.repeat(RUN_LENGTH)}.c\n`)
  writeFileSync(other, `TOKEN=${githubToken}\n`)
  const result = spawnSync(process.execPath, [scanner, long, other], { encoding: 'utf8' })
  assert.ifError(result.error)
  assert.equal(result.status, 1)
  assert.ok(
    result.stderr.includes(`✖ ${long}: has a token-like run too long to scan; check it by hand`),
  )
  assert.ok(result.stderr.includes('other.txt:1: looks like a GitHub personal token'))
  assert.ok(result.stderr.includes('Refusing to commit'))
  assert.ok(!result.stderr.includes('RangeError'))
})

// One sample per pattern, built from parts so this file holds no whole credential.
const samples = [
  ['private key', ['-----BEGIN ', 'RSA PRIVATE KEY', '-----'].join('')],
  ['AWS access key id', 'AKIA' + 'A'.repeat(16)],
  ['GitHub personal token', 'ghp_' + 'a'.repeat(36)],
  ['GitHub OAuth token', 'gho_' + 'a'.repeat(36)],
  ['GitHub App installation token', 'ghs_' + 'a'.repeat(36)],
  ['GitHub user-to-server token', 'ghu_' + 'a'.repeat(36)],
  ['GitHub refresh token', 'ghr_' + 'a'.repeat(36)],
  ['GitHub fine-grained token', 'github_pat_' + 'a'.repeat(60)],
  ['Slack token', 'xoxb-' + '1'.repeat(12)],
  ['Slack webhook URL', 'https://hooks.slack.com/' + 'services/' + 'A'.repeat(24)],
  ['Anthropic API key', 'sk-ant-' + 'a'.repeat(24)],
  ['OpenAI-style API key', 'sk-' + 'a'.repeat(40)],
  ['JWT', jwt],
  ['client secret assignment', `client_secret=${secretValue}`],
  ['Azure storage account key', 'AccountKey=' + 'A'.repeat(64)],
]

for (const [label, sample] of samples) {
  test(`finds a ${label}`, () => {
    const result = scan('sample.txt', `x\nVALUE=${sample}\n`)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes(`sample.txt:2: looks like a ${label}`))
  })
}

test('scans a file whatever its name', () => {
  const result = scan('app/check-secrets.mjs', `const t = '${githubToken}'\n`)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('check-secrets.mjs:1: looks like a GitHub personal token'))
})

test('the scanner source has no credential-shaped text', () => {
  const result = spawnSync(process.execPath, [scanner, scanner], { encoding: 'utf8' })
  assert.ifError(result.error)
  assert.equal(result.status, 0)
})

test('scans a file that has a NUL byte before the token', () => {
  const result = scan('data.bin', Buffer.from(`head\0\nTOKEN=${githubToken}\n`))
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('data.bin:2: looks like a GitHub personal token'))
})

test('scans a token directly after a NUL byte', () => {
  const result = scan('data.bin', Buffer.from(`\0${githubToken}`))
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('data.bin:1: looks like a GitHub personal token'))
})

test('finds a token followed by a NUL byte and more word characters', () => {
  const result = scan('data.bin', Buffer.from(`${githubToken}\0abc`))
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('data.bin:1: looks like a GitHub personal token'))
})

// File modes do not restrict root or Windows.
const modesEnforced = process.platform !== 'win32' && process.getuid?.() !== 0

test('reports a file inside a folder it cannot enter', { skip: !modesEnforced }, () => {
  const locked = join(directory, 'locked')
  mkdirSync(locked)
  const file = join(locked, 'secret.txt')
  writeFileSync(file, `TOKEN=${githubToken}\n`)
  chmodSync(locked, 0o000)
  try {
    const result = spawnSync(process.execPath, [scanner, file], { encoding: 'utf8' })
    assert.ifError(result.error)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes('secret.txt: cannot be read (EACCES); check it by hand'))
    assert.ok(!result.stderr.includes('    at '))
  } finally {
    chmodSync(locked, 0o755)
  }
})

test('reports an unreadable file and still scans the next one', { skip: !modesEnforced }, () => {
  const unreadable = join(directory, 'unreadable.txt')
  const later = join(directory, 'later.txt')
  writeFileSync(unreadable, 'x\n')
  writeFileSync(later, `TOKEN=${githubToken}\n`)
  chmodSync(unreadable, 0o000)
  try {
    const result = spawnSync(process.execPath, [scanner, unreadable, later], { encoding: 'utf8' })
    assert.ifError(result.error)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes('unreadable.txt: could not be scanned (EACCES)'))
    assert.ok(result.stderr.includes('check it by hand'))
    assert.ok(result.stderr.includes('later.txt:1: looks like a GitHub personal token'))
    assert.ok(!result.stderr.includes('    at '))
  } finally {
    chmodSync(unreadable, 0o644)
  }
})

const utf16Text = `A=1\r\nB=2\nTOKEN=${githubToken}\n`
const utf16Files = [
  [
    'UTF-16LE with a BOM',
    Buffer.concat([Buffer.from([0xff, 0xfe]), Buffer.from(utf16Text, 'utf16le')]),
  ],
  ['UTF-16LE without a BOM', Buffer.from(utf16Text, 'utf16le')],
  [
    'UTF-16BE with a BOM',
    Buffer.concat([Buffer.from([0xfe, 0xff]), Buffer.from(utf16Text, 'utf16le').swap16()]),
  ],
  ['UTF-16BE without a BOM', Buffer.from(utf16Text, 'utf16le').swap16()],
]
for (const [name, content] of utf16Files) {
  test(`scans a ${name} .env file and reports the right line`, () => {
    const result = scan('app/.env', content)
    assert.equal(result.status, 1)
    assert.ok(result.stderr.includes('.env:3: looks like a GitHub personal token'))
  })
}

test('honors the ignore marker in a UTF-16LE file', () => {
  const text = `TOKEN=${githubToken} # secret-scan:ignore\n`
  const result = scan('app/.env', Buffer.from(text, 'utf16le'))
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

test('accepts a binary file without a token', () => {
  const bytes = Buffer.alloc(8192)
  for (let i = 0; i < bytes.length; i++) bytes[i] = (i * 31 + 7) % 256
  const result = scan('image.bin', bytes)
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

// Staged mode: the scanner reads each staged entry's content from the Git index of a temporary repository.
const backslashU = '\\' + 'u' // the start of a printed \uXXXX escape

// The environment drops every inherited GIT_ variable and ignores the global and system Git config.
const hermeticEnv = {
  ...Object.fromEntries(Object.entries(process.env).filter(([key]) => !key.startsWith('GIT_'))),
  GIT_CONFIG_GLOBAL: '/dev/null',
  GIT_CONFIG_NOSYSTEM: '1',
}

function gitWithEnv(cwd, extraEnv, ...args) {
  const result = spawnSync(
    'git',
    ['-c', 'user.name=Test', '-c', 'user.email=test@example.test', ...args],
    { cwd, env: { ...hermeticEnv, ...extraEnv }, encoding: 'utf8' },
  )
  assert.ifError(result.error)
  assert.equal(result.status, 0, `git ${args.join(' ')} failed: ${result.stderr}`)
  return result.stdout
}

function git(cwd, ...args) {
  return gitWithEnv(cwd, {}, ...args)
}

function makeRepo() {
  const repo = join(directory, 'repo')
  mkdirSync(repo)
  git(repo, 'init', '--quiet')
  return repo
}

function scanStaged(cwd, extraEnv = {}) {
  const result = spawnSync(process.execPath, [scanner, '--staged'], {
    cwd,
    env: { ...hermeticEnv, ...extraEnv },
    encoding: 'utf8',
  })
  assert.ifError(result.error)
  assert.equal(result.signal, null)
  return result
}

test('staged mode reads the staged copy, not the copy on disk', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'app.txt'), `TOKEN=${githubToken}\n`)
  git(repo, 'add', 'app.txt')
  writeFileSync(join(repo, 'app.txt'), 'TOKEN=placeholder\n')
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('app.txt:1: looks like a GitHub personal token'))
  assert.ok(result.stderr.includes('Refusing to commit'))
})

test('staged mode scans a staged file that is not on disk', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'gone.txt'), `TOKEN=${githubToken}\n`)
  git(repo, 'add', 'gone.txt')
  rmSync(join(repo, 'gone.txt'))
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('gone.txt:1: looks like a GitHub personal token'))
})

test('staged mode ignores a token that is only in an unstaged edit', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'app.txt'), 'TOKEN=placeholder\n')
  git(repo, 'add', 'app.txt')
  writeFileSync(join(repo, 'app.txt'), `TOKEN=${githubToken}\n`)
  const result = scanStaged(repo)
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

test(
  'staged mode scans a staged symlink as its link path',
  { skip: process.platform === 'win32' },
  () => {
    const repo = makeRepo()
    writeFileSync(join(repo, 'target.txt'), `TOKEN=${githubToken}\n`)
    symlinkSync('target.txt', join(repo, 'link.txt'))
    git(repo, 'add', 'link.txt')
    const result = scanStaged(repo)
    assert.equal(result.status, 0)
    assert.equal(result.stderr, '')
  },
)

test('staged mode scans a staged file over 1 MiB with a token at its end', () => {
  const repo = makeRepo()
  const filler = 'x'.repeat(79) + '\n'
  const lines = Math.ceil((1.5 * 1024 * 1024) / filler.length)
  writeFileSync(join(repo, 'big.txt'), `${filler.repeat(lines)}TOKEN=${githubToken}\n`)
  git(repo, 'add', 'big.txt')
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes(`big.txt:${lines + 1}: looks like a GitHub personal token`))
})

test('staged mode passes with nothing staged', () => {
  const repo = makeRepo()
  const result = scanStaged(repo)
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

test('staged mode passes when the only staged change is a deletion', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'old.txt'), `TOKEN=${githubToken} # secret-scan:ignore\n`)
  git(repo, 'add', 'old.txt')
  git(repo, 'commit', '--quiet', '-m', 'add')
  git(repo, 'rm', '--quiet', 'old.txt')
  const result = scanStaged(repo)
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

test('staged mode reports a path with spaces, non-ASCII characters and a newline', () => {
  const repo = makeRepo()
  const name = 'sp ace/ä ö\nline.txt'
  mkdirSync(join(repo, 'sp ace'))
  writeFileSync(join(repo, name), `TOKEN=${githubToken}\n`)
  git(repo, 'add', '--', name)
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes(`✖ sp ace/ä ö${backslashU}000aline.txt:1: looks like`))
})

test('staged mode scans a modified file in a repository that has a commit', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'app.txt'), 'TOKEN=placeholder\n')
  git(repo, 'add', 'app.txt')
  git(repo, 'commit', '--quiet', '-m', 'add')
  writeFileSync(join(repo, 'app.txt'), `TOKEN=placeholder\nTOKEN=${githubToken}\n`)
  git(repo, 'add', 'app.txt')
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('app.txt:2: looks like a GitHub personal token'))
})

test('staged mode scans a file on a branch without commits', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'first.txt'), `TOKEN=${githubToken}\n`)
  git(repo, 'add', 'first.txt')
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('first.txt:1: looks like a GitHub personal token'))
})

test('staged mode skips a staged submodule entry', () => {
  const repo = makeRepo()
  git(repo, 'update-index', '--add', '--cacheinfo', `160000,${'1'.repeat(40)},sub`)
  const result = scanStaged(repo)
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

test('staged mode outside a Git repository fails with a message', () => {
  const result = spawnSync(process.execPath, [scanner, '--staged'], {
    cwd: directory,
    env: { ...hermeticEnv, GIT_CEILING_DIRECTORIES: dirname(directory) },
    encoding: 'utf8',
  })
  assert.ifError(result.error)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('✖ staged files: could not be listed'))
  assert.ok(result.stderr.includes('not a git repository'))
})

test('staged mode honors the ignore marker', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'fixture.txt'), `TOKEN=${githubToken} # secret-scan:ignore\n`)
  git(repo, 'add', 'fixture.txt')
  const result = scanStaged(repo)
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})

test('the pre-commit secrets job runs the scanner in staged mode', () => {
  const config = readFileSync(new URL('../lefthook.yml', import.meta.url), 'utf8')
  const job = config.match(/^ {4}secrets:\n((?: {6}.*\n)+)/m)
  assert.ok(job, 'lefthook.yml has a secrets job')
  const run = job[1].split('\n').find((line) => line.trim().startsWith('run:'))
  assert.equal(run.trim(), 'run: node scripts/check-secrets.mjs --staged')
})

test('staged mode reports a staged blob that cannot be read and still scans the others', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'a-lost.txt'), 'lost\n')
  writeFileSync(join(repo, 'b-token.txt'), `TOKEN=${githubToken}\n`)
  git(repo, 'add', 'a-lost.txt', 'b-token.txt')
  const id = git(repo, 'rev-parse', ':a-lost.txt').trim()
  rmSync(join(repo, '.git', 'objects', id.slice(0, 2), id.slice(2)))
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('✖ a-lost.txt: could not be scanned'))
  assert.ok(result.stderr.includes('check it by hand'))
  assert.ok(result.stderr.includes('b-token.txt:1: looks like a GitHub personal token'))
})

function runScanner(args) {
  const result = spawnSync(process.execPath, [scanner, ...args], {
    cwd: directory,
    env: hermeticEnv,
    encoding: 'utf8',
  })
  assert.ifError(result.error)
  return result
}

test('a misspelled option exits 2 with a usage message', () => {
  const result = runScanner(['--stagd'])
  assert.equal(result.status, 2)
  assert.equal(result.stderr, 'usage: check-secrets.mjs --staged | <path>...\n')
})

test('--staged combined with another argument exits 2 with a usage message', () => {
  const result = runScanner(['--staged', 'x'])
  assert.equal(result.status, 2)
  assert.equal(result.stderr, 'usage: check-secrets.mjs --staged | <path>...\n')
})

test('no arguments exits 2 with a usage message', () => {
  const result = runScanner([])
  assert.equal(result.status, 2)
  assert.equal(result.stderr, 'usage: check-secrets.mjs --staged | <path>...\n')
})

test('staged mode reports a token staged elsewhere when diff.relative is set and run from a subdirectory', () => {
  const repo = makeRepo()
  mkdirSync(join(repo, 'sub'))
  writeFileSync(join(repo, 'top.txt'), `TOKEN=${githubToken}\n`)
  git(repo, 'add', 'top.txt')
  git(repo, 'config', 'diff.relative', 'true')
  const result = scanStaged(join(repo, 'sub'))
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('top.txt:1: looks like a GitHub personal token'))
})

test('staged mode reads the index that GIT_INDEX_FILE names', () => {
  const repo = makeRepo()
  const otherIndex = join(directory, 'other-index')
  writeFileSync(join(repo, 'app.txt'), `TOKEN=${githubToken}\n`)
  gitWithEnv(repo, { GIT_INDEX_FILE: otherIndex }, 'add', 'app.txt')
  assert.equal(scanStaged(repo).status, 0)
  const result = scanStaged(repo, { GIT_INDEX_FILE: otherIndex })
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('app.txt:1: looks like a GitHub personal token'))
})

test('staged mode prints a control character in a file name as an escape', () => {
  const repo = makeRepo()
  const name = 'esc\u001b[31m.txt'
  writeFileSync(join(repo, name), `TOKEN=${githubToken}\n`)
  git(repo, 'add', '--', name)
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes(`✖ esc${backslashU}001b[31m.txt:1: looks like`))
  assert.ok(!result.stderr.includes('\u001b'))
})

test('path mode prints a control character in a file name as an escape', () => {
  const name = 'esc\u001b[31m.txt'
  const file = join(directory, name)
  writeFileSync(file, `TOKEN=${githubToken}\n`)
  const result = spawnSync(process.execPath, [scanner, file], { encoding: 'utf8' })
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes(`esc${backslashU}001b[31m.txt:1: looks like`))
  assert.ok(!result.stderr.includes('\u001b'))
})

// A fake `git` first on PATH answers the three commands the scanner runs with fixed output.
// `diff` and `catFile` are printf format strings (\0 is a NUL byte, \n a newline).
const sampleId = 'a'.repeat(40)
const zeroId = '0'.repeat(40)
const sampleDiff = `:100644 100644 ${zeroId} ${sampleId} M\\0a.txt\\0`

function scanStagedWithFakeGit({ diff, catFile, diffShell = `printf '${diff}'` }) {
  const bin = join(directory, 'fake-bin')
  mkdirSync(bin)
  const script = `#!/bin/sh
[ "$1" = --no-replace-objects ] || exit 3
shift
case "$1" in
  rev-parse) exit 0 ;;
  diff) ${diffShell} ;;
  cat-file) cat > /dev/null; printf '${catFile}' ;;
esac
`
  writeFileSync(join(bin, 'git'), script, { mode: 0o755 })
  const result = spawnSync(process.execPath, [scanner, '--staged'], {
    cwd: directory,
    env: { ...hermeticEnv, PATH: `${bin}${delimiter}${process.env.PATH}` },
    encoding: 'utf8',
  })
  assert.ifError(result.error)
  return result
}

const fakeGit = { skip: process.platform === 'win32' }

test('staged mode scans the output of a fake git that answers correctly', fakeGit, () => {
  const result = scanStagedWithFakeGit({
    diff: sampleDiff,
    catFile: `${sampleId} blob ${'TOKEN='.length + githubToken.length}\\nTOKEN=${githubToken}\\n`,
  })
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('a.txt:1: looks like a GitHub personal token'))
})

for (const [name, catFile] of [
  ['a size larger than the output', `${sampleId} blob 99\\nhello\\n`],
  ['content without its closing newline', `${sampleId} blob 5\\nhelloX`],
  ['a size that is not a number', `${sampleId} blob -1\\n`],
  ['output after the last blob', `${sampleId} blob 5\\nhello\\nextra`],
  ['a different id than requested', `${'b'.repeat(40)} blob 5\\nhello\\n`],
  ['a truncated header', `${sampleId} blob`],
  ['an extra header field', `${sampleId} blob 5 extra\\nhello\\n`],
]) {
  test(`staged mode fails on git cat-file output with ${name}`, fakeGit, () => {
    const result = scanStagedWithFakeGit({ diff: sampleDiff, catFile })
    assert.equal(result.status, 1)
    assert.ok(
      result.stderr.includes(
        '✖ staged files: could not be read (unexpected output from git cat-file)',
      ),
    )
  })
}

for (const [name, diff] of [
  ['a header with short ids', ':100644 100644 abc def M\\0a.txt\\0'],
  ['a status outside ACMT', `:100644 100644 ${zeroId} ${sampleId} R\\0a.txt\\0`],
  ['a header without a path', `:100644 100644 ${zeroId} ${sampleId} M\\0`],
  ['a path without a header', 'a.txt\\0'],
  ['a missing final NUL', `:100644 100644 ${zeroId} ${sampleId} M\\0a.txt`],
  ['an empty path', `:100644 100644 ${zeroId} ${sampleId} M\\0\\0`],
]) {
  test(`staged mode fails on git diff output with ${name}`, fakeGit, () => {
    const result = scanStagedWithFakeGit({ diff, catFile: '' })
    assert.equal(result.status, 1)
    assert.ok(
      result.stderr.includes(
        '✖ staged files: could not be listed (unexpected output from git diff)',
      ),
    )
  })
}

test('staged mode names the signal when git is stopped by one', fakeGit, () => {
  const result = scanStagedWithFakeGit({ diffShell: 'kill -KILL $$', catFile: '' })
  assert.equal(result.status, 1)
  assert.ok(
    result.stderr.includes('✖ staged files: could not be listed (git was stopped by SIGKILL)'),
  )
})

test('staged mode scans a file whose type changed from symlink to regular file', fakeGit, () => {
  const repo = makeRepo()
  symlinkSync('target.txt', join(repo, 'app.txt'))
  git(repo, 'add', 'app.txt')
  git(repo, 'commit', '--quiet', '-m', 'add symlink')
  rmSync(join(repo, 'app.txt'))
  writeFileSync(join(repo, 'app.txt'), `TOKEN=${githubToken}\n`)
  git(repo, 'add', 'app.txt')
  assert.match(git(repo, 'diff', '--cached', '--raw'), / T\tapp\.txt/)
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('app.txt:1: looks like a GitHub personal token'))
})

test('staged mode ignores a replace ref that swaps the staged blob', () => {
  const repo = makeRepo()
  writeFileSync(join(repo, 'app.txt'), `TOKEN=${githubToken}\n`)
  git(repo, 'add', 'app.txt')
  const stagedId = git(repo, 'rev-parse', ':app.txt').trim()
  writeFileSync(join(repo, 'clean.txt'), 'TOKEN=placeholder\n')
  const cleanId = git(repo, 'hash-object', '-w', 'clean.txt').trim()
  git(repo, 'replace', stagedId, cleanId)
  assert.equal(git(repo, 'cat-file', '-p', stagedId), 'TOKEN=placeholder\n')
  const result = scanStaged(repo)
  assert.equal(result.status, 1)
  assert.ok(result.stderr.includes('app.txt:1: looks like a GitHub personal token'))
})

test('path mode prints invisible formatting characters in a file name as escapes', () => {
  const name = 'a\u200bb\u061cc\u2028d\ufeffe.txt'
  const file = join(directory, name)
  writeFileSync(file, `TOKEN=${githubToken}\n`)
  const result = spawnSync(process.execPath, [scanner, file], { encoding: 'utf8' })
  assert.equal(result.status, 1)
  assert.ok(
    result.stderr.includes(
      `a${backslashU}200bb${backslashU}061cc${backslashU}2028d${backslashU}feffe.txt:1: looks like`,
    ),
  )
})

test('staged mode does not call git cat-file when nothing is staged', fakeGit, () => {
  const result = scanStagedWithFakeGit({ diff: '', catFile: 'unexpected call' })
  assert.equal(result.status, 0)
  assert.equal(result.stderr, '')
})
