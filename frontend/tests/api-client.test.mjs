import assert from 'node:assert/strict'
import test, { beforeEach } from 'node:test'
import {
  apiRequest,
  describeDetail,
  setAuthFailureHandler,
  setReauthenticateHandler,
  tokenManager,
} from '../src/api/client.ts'

const json = (status, body) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

let calls
function mockFetch(handler) {
  calls = []
  globalThis.fetch = async (url, init) => {
    const call = { url: String(url), auth: init.headers.Authorization, body: init.body }
    calls.push(call)
    return handler(call)
  }
}

beforeEach(() => {
  tokenManager.clear()
  setReauthenticateHandler(null)
  setAuthFailureHandler(() => {})
})

test('an expired access token is renewed with the refresh token and the call retried', async () => {
  tokenManager.setTokens('old', 'refresh-1')
  mockFetch((call) => {
    if (call.url.endsWith('/auth/refresh')) return json(200, { access_token: 'new', refresh_token: 'refresh-2' })
    return call.auth === 'Bearer new' ? json(200, { ok: true }) : json(401, { detail: 'expired' })
  })
  assert.deepEqual(await apiRequest('/api/x'), { ok: true })
  assert.equal(tokenManager.getRefreshToken(), 'refresh-2')
})

test('with no refresh token (after a reload) the session is re-exchanged instead', async () => {
  tokenManager.setAccessToken('old')
  setReauthenticateHandler(async () => ({ access_token: 'new', refresh_token: 'refresh-9' }))
  mockFetch((call) => (call.auth === 'Bearer new' ? json(200, { ok: true }) : json(401, {})))
  assert.deepEqual(await apiRequest('/api/x'), { ok: true })
  assert.equal(tokenManager.getRefreshToken(), 'refresh-9')
  assert.equal(calls.length, 2)
})

test('concurrent 401s renew the token once', async () => {
  tokenManager.setAccessToken('old')
  let renewals = 0
  setReauthenticateHandler(async () => {
    renewals += 1
    return { access_token: 'new', refresh_token: 'r' }
  })
  mockFetch((call) => (call.auth === 'Bearer new' ? json(200, {}) : json(401, {})))
  await Promise.all([apiRequest('/api/a'), apiRequest('/api/b'), apiRequest('/api/c')])
  assert.equal(renewals, 1)
})

test('when renewal fails the user is signed out', async () => {
  tokenManager.setAccessToken('old')
  let signedOut = false
  setAuthFailureHandler(() => {
    signedOut = true
  })
  setReauthenticateHandler(async () => null)
  mockFetch(() => json(401, {}))
  await assert.rejects(apiRequest('/api/x'), { message: 'Authentication failed', status_code: 401 })
  assert.equal(signedOut, true)
  assert.equal(tokenManager.getAccessToken(), null)
})

test('validation errors become readable text, not an object', async () => {
  tokenManager.setAccessToken('t')
  mockFetch(() => json(422, { detail: [{ msg: 'String should have at most 4000 characters' }] }))
  await assert.rejects(apiRequest('/api/x'), (error) => {
    assert.equal(error.detail, 'String should have at most 4000 characters')
    return true
  })
  assert.equal(describeDetail({ unexpected: true }), '')
})
