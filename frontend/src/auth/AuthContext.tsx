import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react'

import { useAuth as useClerkAuth } from '@clerk/react'

import { clerkLogin, getMe, logout } from '../api/auth'
import { setAuthFailureHandler, setReauthenticateHandler, tokenManager } from '../api/client'
import type { TokenResponse, UserOut } from '../api/types'

type AuthStatus = 'unknown' | 'authenticated' | 'unauthenticated'

export interface AuthContextValue {
  status: AuthStatus
  user: UserOut | null
  accessToken: string | null
  setTokenPair: (tokens: TokenResponse) => void
  clearSession: () => void
  refreshUser: () => Promise<void>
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
  const clerkRef = useRef(clerkAuth)
  clerkRef.current = clerkAuth
  const exchangeAttempted = useRef(false)

  const clearSession = async () => {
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
  }

  const setTokenPair = (tokens: TokenResponse) => {
    setAccessToken(tokens.access_token)
    tokenManager.setTokens(tokens.access_token, tokens.refresh_token)
    writeStoredToken(ACCESS_KEY, tokens.access_token)
    // NOTE: refresh token is kept ONLY in memory (tokenManager) and never
    // persisted to sessionStorage. This limits XSS impact to the short-lived
    // access token only. On page reload the user re-authenticates via Clerk.
  }

  const refreshUser = async () => {
    if (!tokenManager.getAccessToken()) {
      setStatus('unauthenticated')
      setUser(null)
      return
    }
    const me = await getMe()
    setUser(me)
    setStatus('authenticated')
  }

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
  }, [])

  // Validate existing tokens by fetching /me whenever accessToken changes.
  useEffect(() => {
    let cancelled = false
    const run = async () => {
      if (!accessToken) {
        if (!cancelled) {
          setUser(null)
          // Only mark unauthenticated if Clerk has finished loading and user is not signed in.
          if (clerkAuth.isLoaded && !clerkAuth.isSignedIn) {
            setStatus('unauthenticated')
          }
        }
        return
      }
      tokenManager.setAccessToken(accessToken)
      try {
        const me = await getMe()
        if (cancelled) return
        setUser(me)
        setStatus('authenticated')
      } catch {
        if (cancelled) return
        // Stored token is invalid — clear it.
        void clearSession()
      }
    }
    run()
    return () => {
      cancelled = true
    }
  }, [accessToken])

  // Sync Clerk sign-in state with our backend tokens.
  useEffect(() => {
    let cancelled = false

    const run = async () => {
      if (!clerkAuth.isLoaded) return

      if (clerkAuth.isSignedIn) {
        // If we already have backend tokens, nothing to do.
        if (accessToken) return

        // Avoid duplicate exchange attempts.
        if (exchangeAttempted.current) return
        exchangeAttempted.current = true

        try {
          const sessionToken = await clerkAuth.getToken()
          if (!sessionToken) {
            if (!cancelled) setStatus('unauthenticated')
            return
          }
          const tokens = await clerkLogin({ session_token: sessionToken })
          if (cancelled) return
          setTokenPair(tokens)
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
        } else if (status !== 'unauthenticated') {
          setStatus('unauthenticated')
        }
      }
    }

    run()
    return () => {
      cancelled = true
    }
  }, [clerkAuth.isLoaded, clerkAuth.isSignedIn, accessToken])

  const value = useMemo<AuthContextValue>(
    () => ({
      status,
      user,
      accessToken,
      setTokenPair,
      clearSession,
      refreshUser,
    }),
    [status, user, accessToken]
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

/**
 * Returns true only when the auth status has resolved (not 'unknown').
 * Use this to gate data-fetching hooks so they don't fire with stale tokens.
 */
export function useAuthReady(): boolean {
  const { status } = useAuth()
  return status !== 'unknown'
}
