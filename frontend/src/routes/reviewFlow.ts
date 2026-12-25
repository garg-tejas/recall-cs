export function clampLimit(value: number): number {
  return Math.max(1, Math.min(100, Math.round(value)))
}

export interface ReviewSessionScopeState {
  topics?: string[] | null
  subject?: string | null
  limit?: number | null
  pathTopicsOrdered?: string[] | null
}

export interface ReviewSummaryState {
  answeredCount: number
  totalCards: number
  averageScore: number | null
  correctCount: number
  partialCount: number
  incorrectCount: number
  remediationCount: number
  topics: string[]
}
