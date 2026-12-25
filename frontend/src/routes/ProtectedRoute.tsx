import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuth as useClerkAuth } from '@clerk/react'

import { useAuth } from '../auth/AuthContext'

export default function ProtectedRoute() {
  const { status } = useAuth()
  const clerkAuth = useClerkAuth()
  const location = useLocation()

  if (!clerkAuth.isLoaded || status === 'unknown') {
    return <div>Loading...</div>
  }

  if (!clerkAuth.isSignedIn || status !== 'authenticated') {
    return <Navigate to="/login" replace state={{ from: location }} />
  }

  return <Outlet />
}
