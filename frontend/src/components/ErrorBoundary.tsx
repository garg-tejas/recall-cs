import { Component } from 'react'
import type { ErrorInfo, ReactNode } from 'react'

interface State {
  failed: boolean
}

export default class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { failed: false }

  static getDerivedStateFromError(): State {
    return { failed: true }
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('Unhandled render error', error, info.componentStack)
  }

  render() {
    if (!this.state.failed) return this.props.children
    return (
      <div role="alert" style={{ padding: '3rem 1.5rem', textAlign: 'center' }}>
        <h1>Something went wrong</h1>
        <p>The page hit an unexpected error. Your progress so far is saved.</p>
        <button type="button" onClick={() => window.location.assign('/')}>
          Back to the app
        </button>
      </div>
    )
  }
}
