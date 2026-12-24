import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import { readFileSync } from 'node:fs'
import { assertApiAllowed } from './csp.ts'

// https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')

  // vercel.json is static, so it cannot read VITE_API_URL. Fail the Vercel build rather
  // than ship a page whose own policy blocks every API call.
  if (env.VERCEL) {
    assertApiAllowed(JSON.parse(readFileSync('vercel.json', 'utf8')), env.VITE_API_URL)
  }

  return {
    plugins: [react()],
    server: {
      port: 5173,
      proxy: {
        '/api': {
          target: 'http://localhost:8000',
          changeOrigin: true,
        },
        '/auth': {
          target: 'http://localhost:8000',
          changeOrigin: true,
        },
      },
    },
  }
})
