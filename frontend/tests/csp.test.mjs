import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { assertApiAllowed, connectSources } from '../csp.ts'

const config = JSON.parse(readFileSync(new URL('../vercel.json', import.meta.url), 'utf8'))

test('the deployed policy lists an API origin besides Clerk and the site itself', () => {
  const api = connectSources(config).filter((s) => s.startsWith('https://') && !/clerk|\*/.test(s))
  assert.equal(api.length, 1)
  assert.doesNotThrow(() => assertApiAllowed(config, `${api[0]}/`))
})

test('a build pointed at an origin the policy blocks is rejected', () => {
  assert.throws(() => assertApiAllowed(config, 'https://api.elsewhere.example'), /connect-src/)
  assert.throws(() => assertApiAllowed(config, undefined), /VITE_API_URL/)
})
