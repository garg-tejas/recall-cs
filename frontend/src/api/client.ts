/**
 * API client with Bearer token authentication and automatic refresh on 401.
 */

const API_BASE_URL = import.meta.env?.VITE_API_URL || 'http://localhost:8000'

export interface ApiError {
  detail: string
  status_code?: number
}

const UNREACHABLE = 'Could not reach the Recall.cs server. Check your connection and try again in a minute.'

/** Tokens live in memory; the auth context persists the access token. */
class TokenStorage {
  private accessToken: string | null = null
  private refreshToken: string | null = null

  setTokens(accessToken: string, refreshToken: string) {
    this.accessToken = accessToken
    this.refreshToken = refreshToken
  }

  /** Replace the access token without touching the refresh token. */
  setAccessToken(accessToken: string) {
    this.accessToken = accessToken
  }

  getAccessToken(): string | null {
    return this.accessToken
  }

  getRefreshToken(): string | null {
    return this.refreshToken
  }

  clear() {
    this.accessToken = null
    this.refreshToken = null
  }
}

export const tokenManager = new TokenStorage()

/**
 * Callback to trigger redirect to login when auth fails.
 */
let onAuthFailure: (() => void) | null = null

export function setAuthFailureHandler(handler: () => void) {
  onAuthFailure = handler
}

/**
 * Obtains fresh tokens without a refresh token (the identity provider session is
 * exchanged again). Used after a reload, when only the access token survives.
 */
type Reauthenticate = () => Promise<{ access_token: string; refresh_token: string } | null>
let reauthenticate: Reauthenticate | null = null

export function setReauthenticateHandler(handler: Reauthenticate | null) {
  reauthenticate = handler
}

/** Shared by concurrent 401s so the token is renewed once. */
let renewal: Promise<string | null> | null = null

function renewAccessToken(): Promise<string | null> {
  renewal ??= refreshAccessToken()
    .then(async (token) => {
      if (token || !reauthenticate) return token
      const tokens = await reauthenticate()
      if (!tokens) return null
      tokenManager.setTokens(tokens.access_token, tokens.refresh_token)
      return tokens.access_token
    })
    .finally(() => {
      renewal = null
    })
  return renewal
}

/**
 * Attempts to refresh the access token using the refresh token.
 * Returns the new access token on success, null on failure.
 */
async function refreshAccessToken(): Promise<string | null> {
  const refreshToken = tokenManager.getRefreshToken()
  if (!refreshToken) {
    return null
  }

  try {
    const response = await fetch(`${API_BASE_URL}/auth/refresh`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ refresh_token: refreshToken }),
    })

    if (!response.ok) {
      return null
    }

    const data = await response.json()
    if (data.access_token && data.refresh_token) {
      tokenManager.setTokens(data.access_token, data.refresh_token)
      return data.access_token
    }

    return null
  } catch {
    return null
  }
}

/** FastAPI's `detail` is a string, or a list of validation errors. */
export function describeDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((item) => (item && typeof item.msg === 'string' ? item.msg : null))
      .filter((msg): msg is string => msg !== null)
      .join('; ')
  }
  return ''
}

/**
 * fetch with the Bearer token. On 401 the token is renewed (refresh token, else
 * re-exchange) and the request retried once; if renewal fails the user is signed out.
 */
export async function authorizedFetch(
  endpoint: string,
  options: RequestInit = {}
): Promise<Response> {
  const accessToken = tokenManager.getAccessToken()
  const send = (token: string | null) =>
    fetch(`${API_BASE_URL}${endpoint}`, {
      ...options,
      headers: {
        'Content-Type': 'application/json',
        ...(options.headers as Record<string, string>),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
    }).catch((cause: unknown) => {
      // The browser only says "Failed to fetch". An abort is the caller's own doing.
      if ((cause as Error)?.name === 'AbortError') throw cause
      throw Object.assign(new Error(UNREACHABLE), { detail: UNREACHABLE })
    })

  const response = await send(accessToken)
  if (response.status !== 401 || !(accessToken || tokenManager.getRefreshToken())) {
    return response
  }

  const renewed = await renewAccessToken()
  if (!renewed) {
    tokenManager.clear()
    onAuthFailure?.()
    const failure: ApiError = { detail: 'Authentication failed', status_code: 401 }
    throw Object.assign(new Error(failure.detail), failure)
  }
  return send(renewed)
}

/**
 * Makes an authenticated JSON API request.
 */
export async function apiRequest<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const response = await authorizedFetch(endpoint, options)

  if (!response.ok) {
    let errorDetail: string
    try {
      const errorData = await response.json()
      errorDetail = describeDetail(errorData.detail) || `HTTP ${response.status}`
    } catch {
      errorDetail = `HTTP ${response.status}: ${response.statusText}`
    }
    const error: ApiError = {
      detail: errorDetail,
      status_code: response.status,
    }
    throw error
  }

  // Handle empty responses
  const contentType = response.headers.get('content-type')
  if (contentType && contentType.includes('application/json')) {
    return response.json()
  }

  return {} as T
}
