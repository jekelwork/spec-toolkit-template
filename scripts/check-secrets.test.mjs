import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { chmodSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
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
