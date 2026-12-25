import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'

import { useAuth as useClerkAuth } from '@clerk/react'

import { clerkLogin, getMe, logout } from '../api/auth'
import { setAuthFailureHandler, setReauthenticateHandler, tokenManager } from '../api/client'
import type { ApiError } from '../api/client'
import type { UserOut } from '../api/types'

type AuthStatus = 'unknown' | 'authenticated' | 'unauthenticated'

export interface AuthContextValue {
  status: AuthStatus
  user: UserOut | null
  clearSession: () => void
  /** Exchange the Clerk session again after the first attempt failed. */
  retrySignIn: () => void
}

const AuthContext = createContext<AuthContextValue | null>(null)

const ACCESS_KEY = 'csrag.access_token'

function readStoredToken(key: string): string | null {
  try {
    return sessionStorage.getItem(key)
  } catch {
    return null
  }
}

function writeStoredToken(key: string, value: string | null) {
  try {
    if (value === null) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, value)
  } catch {
    // ignore
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [accessToken, setAccessToken] = useState<string | null>(() =>
    readStoredToken(ACCESS_KEY)
  )
  const [user, setUser] = useState<UserOut | null>(null)
  const [status, setStatus] = useState<AuthStatus>('unknown')

  const clerkAuth = useClerkAuth()
  const { isLoaded, isSignedIn } = clerkAuth
  const clerkRef = useRef(clerkAuth)
  useEffect(() => {
    clerkRef.current = clerkAuth
  })
  const exchangeAttempted = useRef(false)
  const [signInAttempt, setSignInAttempt] = useState(0)

  const clearSession = useCallback(async () => {
    // Best-effort: tell backend to revoke refresh token
    try {
      await logout()
    } catch {
      // ignore — local cleanup is the safety net
    }
    setAccessToken(null)
    setUser(null)
    setStatus('unauthenticated')
    tokenManager.clear()
    writeStoredToken(ACCESS_KEY, null)
    // Without this, a signed-in Clerk session would immediately log the user back in.
    if (clerkRef.current.isSignedIn) {
      try {
        await clerkRef.current.signOut()
      } catch {
        // ignore — the local session is already cleared
      }
    }
  }, [])

  const retrySignIn = useCallback(() => {
    exchangeAttempted.current = false
    setStatus('unknown')
    setSignInAttempt((attempt) => attempt + 1)
  }, [])

  // Keep tokenManager in step with the stored access token. The in-memory refresh
  // token must survive this, so only the access token is replaced.
  useEffect(() => {
    if (accessToken) {
      tokenManager.setAccessToken(accessToken)
    } else {
      tokenManager.clear()
    }
  }, [accessToken])

  // On auth failure from API client: clear tokens.
  useEffect(() => {
    setAuthFailureHandler(() => {
      void clearSession()
    })
    // After a reload the refresh token is gone; renew by exchanging the Clerk session.
    setReauthenticateHandler(async () => {
      const clerk = clerkRef.current
      if (!clerk.isSignedIn) return null
      try {
        const sessionToken = await clerk.getToken()
        if (!sessionToken) return null
        const tokens = await clerkLogin({ session_token: sessionToken })
        setAccessToken(tokens.access_token)
        writeStoredToken(ACCESS_KEY, tokens.access_token)
        return tokens
      } catch {
        return null
      }
    })
    return () => setReauthenticateHandler(null)
  }, [clearSession])

  // Validate existing tokens by fetching /me whenever accessToken changes.
  useEffect(() => {
    let cancelled = false
    const run = async () => {
      if (!accessToken) {
        setUser(null)
        return
      }
      try {
        const me = await getMe()
        if (cancelled) return
        setUser(me)
        setStatus('authenticated')
      } catch (err) {
        if (cancelled) return
        if ((err as ApiError).status_code === 401) {
          void clearSession()
        } else {
          // Offline or a server fault says nothing about the token: keep the session and
          // let each page report its own failed requests.
          setStatus('authenticated')
        }
      }
    }
    run()
    return () => {
      cancelled = true
    }
  }, [accessToken, clearSession])

  // Sync Clerk sign-in state with our backend tokens.
  useEffect(() => {
    let cancelled = false

    const run = async () => {
      if (!isLoaded) return

      if (isSignedIn) {
        // If we already have backend tokens, nothing to do.
        if (accessToken) return

        // Avoid duplicate exchange attempts.
        if (exchangeAttempted.current) return
        exchangeAttempted.current = true
        setStatus('unknown')

        try {
          const sessionToken = await clerkRef.current.getToken()
          if (!sessionToken) {
            if (!cancelled) setStatus('unauthenticated')
            return
          }
          const tokens = await clerkLogin({ session_token: sessionToken })
          if (cancelled) return
          // The refresh token is kept only in memory, never in sessionStorage, which limits
          // what XSS can steal. After a reload the Clerk session is exchanged again.
          tokenManager.setTokens(tokens.access_token, tokens.refresh_token)
          writeStoredToken(ACCESS_KEY, tokens.access_token)
          setAccessToken(tokens.access_token)
          // /me will be fetched by the accessToken effect above.
        } catch {
          if (cancelled) return
          setStatus('unauthenticated')
        }
      } else {
        // Clerk says user is signed out — clear our session too.
        exchangeAttempted.current = false
        if (accessToken) {
          void clearSession()
        } else {
          setStatus('unauthenticated')
        }
      }
    }

    run()
    return () => {
      cancelled = true
    }
  }, [isLoaded, isSignedIn, accessToken, signInAttempt, clearSession])

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      user,
      clearSession,
      retrySignIn,
    }),
    [status, user, clearSession, retrySignIn]
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext)
  if (!ctx) {
    throw new Error('useAuth must be used within an AuthProvider')
  }
  return ctx
}
