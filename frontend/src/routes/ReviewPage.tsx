import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'

import type { ApiError } from '../api/client'
import {
  answerQuizSession,
  finishQuizSession,
  skipQuizSession,
  startQuizSession,
} from '../api/quiz'
import type {
  QuizCard,
  QuizSessionAnswerRequest,
  QuizSessionAnswerResponse,
  SessionProgress,
} from '../api/types'
import PageHeader from '../components/layout/PageHeader'
import FeedbackPanel from '../components/review/FeedbackPanel'
import Badge from '../components/ui/Badge'
import Button from '../components/ui/Button'
import Card from '../components/ui/Card'
import ProgressBar from '../components/ui/ProgressBar'
import StateMessage from '../components/ui/StateMessage'
import ReviewWorkspace, { ReviewNotes } from '../components/review/ReviewWorkspace'
import { verdictBucket, type VerdictBucket } from '../lib/verdict'
import { clampLimit, type ReviewSessionScopeState, type ReviewSummaryState } from './reviewFlow'
import { usePageTitle } from '../hooks/usePageTitle'
import './review.css'

interface SessionAttemptSnapshot {
  score: number | null
  verdict: VerdictBucket
  shouldRemediate: boolean
  topic: string
}

function toPathTopicLabel(topicKey: string): string {
  const tail = topicKey.split(':').pop() || topicKey
  return tail
    .replace(/[-_]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

export default function ReviewPage() {
  usePageTitle('Review')
  const navigate = useNavigate()
  const location = useLocation()
  const routeState = (location.state as ReviewSessionScopeState | null) ?? null

  const [sessionId, setSessionId] = useState<string | null>(null)
  const [currentCard, setCurrentCard] = useState<QuizCard | null>(null)
  const [progress, setProgress] = useState<SessionProgress | null>(null)
  const [displayedIndex, setDisplayedIndex] = useState(0)
  const [sessionAttempts, setSessionAttempts] = useState<SessionAttemptSnapshot[]>([])

  const [userAnswer, setUserAnswer] = useState('')
  const [attemptStartedAt, setAttemptStartedAt] = useState<number | null>(null)

  const [result, setResult] = useState<QuizSessionAnswerResponse | null>(null)
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const [startAttempt, setStartAttempt] = useState(0)

  const sessionIdRef = useRef<string | null>(null)

  const scopeTopics = routeState?.topics
  const pathTopics = routeState?.pathTopicsOrdered

  const buildSummaryState = useCallback((): ReviewSummaryState => {
    const correctCount = sessionAttempts.filter(
      (attempt) => attempt.verdict === 'correct',
    ).length
    const partialCount = sessionAttempts.filter(
      (attempt) => attempt.verdict === 'partially_correct',
    ).length
    const incorrectCount = sessionAttempts.filter(
      (attempt) => attempt.verdict === 'incorrect',
    ).length
    const remediationCount = sessionAttempts.filter((attempt) => attempt.shouldRemediate).length
    const scoredAttempts = sessionAttempts
      .map((attempt) => attempt.score)
      .filter((score): score is number => typeof score === 'number')

    return {
      answeredCount: sessionAttempts.length,
      totalCards: progress?.total ?? sessionAttempts.length,
      averageScore:
        scoredAttempts.length > 0
          ? scoredAttempts.reduce((sum, score) => sum + score, 0) / scoredAttempts.length
          : null,
      correctCount,
      partialCount,
      incorrectCount,
      remediationCount,
      topics: Array.from(new Set(sessionAttempts.map((attempt) => attempt.topic).filter(Boolean))),
    }
  }, [progress?.total, sessionAttempts])

  const closeSession = useCallback(async () => {
    const activeSessionId = sessionIdRef.current
    sessionIdRef.current = null
    if (activeSessionId) await finishQuizSession(activeSessionId).catch(() => undefined)
  }, [])

  const finishAndNavigateBack = () => {
    void closeSession().then(() => navigate('/dashboard'))
  }

  const finishAndNavigateSummary = () => {
    const state = buildSummaryState()
    void closeSession().then(() => navigate('/review/summary', { state }))
  }

  useEffect(() => {
    let cancelled = false
    const run = async () => {
      setIsLoading(true)
      setError(null)
      setResult(null)
      setUserAnswer('')
      setSessionAttempts([])
      try {
        const data = await startQuizSession({
          limit: typeof routeState?.limit === 'number' ? clampLimit(routeState.limit) : 10,
          topics: scopeTopics,
          subject: routeState?.subject,
          path_topics_ordered: pathTopics,
        })
        if (cancelled) {
          // The user left while the session was starting.
          void finishQuizSession(data.session_id).catch(() => undefined)
          return
        }
        sessionIdRef.current = data.session_id
        setSessionId(data.session_id)
        setProgress(data.progress)
        setDisplayedIndex(0)
        setCurrentCard(data.current_card ?? null)
        setAttemptStartedAt(performance.now())
      } catch (err) {
        if (cancelled) return
        const apiErr = err as ApiError
        setError(apiErr.detail || 'Failed to start review session')
      } finally {
        if (!cancelled) setIsLoading(false)
      }
    }
    void run()
    return () => {
      cancelled = true
      void closeSession()
    }
  }, [closeSession, pathTopics, routeState?.limit, routeState?.subject, scopeTopics, startAttempt])

  const recordAnswer = async (
    response: Pick<QuizSessionAnswerRequest, 'user_answer' | 'action'>,
    failureText: string,
  ) => {
    if (!currentCard || !sessionId || isSubmitting || result) return
    setIsSubmitting(true)
    setError(null)
    try {
      const now = performance.now()
      const res = await answerQuizSession(sessionId, {
        ...response,
        card_id: currentCard.card_id,
        response_time_ms: Math.round(now - (attemptStartedAt ?? now)),
      })
      setResult(res)
      setProgress(res.progress)
      setSessionAttempts((previous) => [
        ...previous,
        {
          score: res.model_score ?? null,
          verdict: verdictBucket(res.verdict),
          shouldRemediate: res.should_remediate,
          topic: currentCard.topic,
        },
      ])
    } catch (err) {
      const apiErr = err as ApiError
      setError(apiErr.detail || failureText)
    } finally {
      setIsSubmitting(false)
    }
  }

  const onSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    void recordAnswer({ user_answer: userAnswer.trim() }, 'Failed to submit answer')
  }

  const onDontKnow = () => {
    void recordAnswer({ user_answer: '', action: 'dont_know' }, 'Failed to record answer')
  }

  const onSkip = async () => {
    if (!sessionId || isSubmitting || result) return
    setIsSubmitting(true)
    setError(null)
    try {
      const res = await skipQuizSession(sessionId)
      setProgress(res.progress)
      if (res.next_card) {
        setCurrentCard(res.next_card)
        setDisplayedIndex((previous) => previous + 1)
        setUserAnswer('')
        setResult(null)
        setAttemptStartedAt(performance.now())
      } else {
        setCurrentCard(null)
        setResult(null)
        if (sessionAttempts.length > 0) finishAndNavigateSummary()
      }
    } catch (err) {
      const apiErr = err as ApiError
      setError(apiErr.detail || 'Failed to skip card')
    } finally {
      setIsSubmitting(false)
    }
  }

  const goToNextCard = () => {
    if (!result?.next_card) {
      setCurrentCard(null)
      return
    }
    setCurrentCard(result.next_card)
    setDisplayedIndex((previous) => previous + 1)
    setUserAnswer('')
    setResult(null)
    setAttemptStartedAt(performance.now())
  }

  const startFailed = !isLoading && !!error && !sessionId
  const noCards = !isLoading && !error && !currentCard && !result
  const totalCards = progress?.total ?? 0
  const [emptyStateTitle, emptyStateBody] =
    totalCards > 0
      ? ['No cards left in this session', 'You skipped every card. They stay in your queue for the next session.']
      : scopeTopics?.length || routeState?.subject
        ? [
            'No cards available for this selection',
            'Your current topic filter returned no cards. Try widening the scope or starting from all topics.',
          ]
        : [
            'No cards available right now',
            'There are no cards available right now. Return to the dashboard and try a different session scope.',
          ]

  const progressPercent = useMemo(() => {
    if (!progress || progress.total === 0) return 0
    if (progress.completed && !currentCard) return 100
    const stepsIntoRun = displayedIndex + (result ? 1 : 0)
    return Math.round((stepsIntoRun / progress.total) * 100)
  }, [currentCard, displayedIndex, progress, result])

  const queueRemaining = useMemo(() => {
    if (!currentCard || !progress) return 0
    return Math.max(progress.total - displayedIndex - 1, 0)
  }, [currentCard, displayedIndex, progress])

  const pathIndex = pathTopics?.indexOf(currentCard?.topic_key ?? '') ?? -1
  const pathPosition =
    pathTopics && pathIndex >= 0
      ? { index: pathIndex, total: pathTopics.length, label: toPathTopicLabel(pathTopics[pathIndex]) }
      : null

  return (
    <div className="review reading-sheet layout-stack layout-stack--lg">
      <PageHeader
        eyebrow="Session"
        title="One question at a time."
        subtitle={
          currentCard
            ? `Card ${displayedIndex + 1} of ${totalCards}`
            : 'No active card'
        }
        backHref="/dashboard"
        backLabel="Back to dashboard"
      />

      {startFailed ? null : <section className="review-progress">
        <Card
          className="review-progress__card"
          kicker="Session progress"
          title={
            currentCard ? `${progressPercent}% through this run` : 'Ready for the next run'
          }
          subtitle={
            currentCard
              ? `${queueRemaining} cards remaining after this step`
              : 'Select new scope from dashboard when ready.'
          }
          actions={
            currentCard ? (
              <Badge tone={result ? 'success' : 'info'}>
                {result ? 'Answered' : 'In progress'}
              </Badge>
            ) : (
              <Badge tone="neutral">Idle</Badge>
            )
          }
        >
          <ProgressBar
            value={progressPercent}
            className="review-progress__bar"
            ariaLabel="Session progress"
          />
        </Card>
      </section>}

      {isLoading ? (
        <StateMessage title="Loading review cards" tone="info">
          Preparing your next question set.
        </StateMessage>
      ) : null}

      {error ? (
        <StateMessage title="Review session error" tone="danger">
          {error}
        </StateMessage>
      ) : null}

      {startFailed ? (
        <div className="review-empty__actions">
          <Button type="button" onClick={() => setStartAttempt((value) => value + 1)}>
            Try again
          </Button>
          <Button type="button" variant="secondary" onClick={() => navigate('/dashboard')}>
            Back to dashboard
          </Button>
        </div>
      ) : null}

      {noCards ? (
        <Card className="review-empty" tone="inset" padding="lg">
          <StateMessage title={emptyStateTitle} tone="warning">
            {emptyStateBody}
          </StateMessage>
          <div className="review-empty__actions">
            <Button type="button" onClick={finishAndNavigateBack}>
              Back to dashboard
            </Button>
          </div>
        </Card>
      ) : null}

      <div className="review-desk">
      {!isLoading && currentCard ? (
        <ReviewWorkspace
          key={`${currentCard.card_id}-${displayedIndex}`}
          card={currentCard}
          answer={userAnswer}
          onAnswer={setUserAnswer}
          submitted={!!result}
          busy={isSubmitting}
          canSubmit={!!sessionId}
          onSubmit={onSubmit}
          onDontKnow={onDontKnow}
          onSkip={onSkip}
          pathPosition={pathPosition}
        />
      ) : null}

      {result ? (
        <FeedbackPanel
          result={result}
          hasMoreAfterCurrent={Boolean(result.next_card)}
          onNextCard={goToNextCard}
          onFinishSession={finishAndNavigateSummary}
          onBackToDashboard={finishAndNavigateBack}
        />
      ) : !isLoading && currentCard ? <ReviewNotes /> : null}
      </div>
    </div>
  )
}
