/**
 * Auth API endpoints.
 */

import { apiRequest } from './client'
import type { ClerkLoginRequest, TokenResponse, UserOut } from './types'

export async function clerkLogin(data: ClerkLoginRequest): Promise<TokenResponse> {
  return apiRequest<TokenResponse>('/auth/clerk', {
    method: 'POST',
    body: JSON.stringify(data),
  })
}

export async function getMe(): Promise<UserOut> {
  return apiRequest<UserOut>('/auth/me', {
    method: 'GET',
  })
}

export async function logout(): Promise<void> {
  await apiRequest<void>('/auth/logout', {
    method: 'POST',
  })
}
