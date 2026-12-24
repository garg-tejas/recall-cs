interface VercelConfig {
  headers: { headers: { key: string; value: string }[] }[]
}

export function connectSources(config: VercelConfig): string[] {
  const policy = config.headers
    .flatMap((rule) => rule.headers)
    .find((header) => header.key === 'Content-Security-Policy')?.value
  const directive = policy?.split(';').find((part) => part.trim().startsWith('connect-src '))
  return directive ? directive.trim().split(/\s+/).slice(1) : []
}

/** Throw unless the policy lets the page call the API origin it was built with. */
export function assertApiAllowed(config: VercelConfig, apiUrl: string | undefined): void {
  if (!apiUrl) throw new Error('VITE_API_URL must be set for a Vercel build')
  const { origin } = new URL(apiUrl)
  if (!connectSources(config).includes(origin)) {
    throw new Error(`Add ${origin} to connect-src in vercel.json; browsers would block the API`)
  }
}
