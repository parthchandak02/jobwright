import { dailyListFor, latestRecentList } from '@/components/drawer/dailyList'
import type { BoardResponse, JobCard } from '@/lib/api'

type ListedJob = Pick<JobCard, 'job_id' | 'whatsapp_notified_at' | 'funnel_stage' | 'fit_score' | 'title'>

/** Quick review (`/review`): one Backlog job at a time, best match first. Pure helpers. */

export type ReviewAnswer = 'interested' | 'not_for_me' | 'skip'
export type ReviewFilter = 'strong' | 'all'

/** "Strong only" chip: the same 7+ line as the score pill's "Strong". */
export const STRONG_MIN = 7

/**
 * The daily list's floor: only jobs scored this or higher are worth her time, so Review (and its
 * badge) holds just those. Unscored jobs never count.
 */
export const REVIEW_FLOOR = 7

/** Unrated Backlog jobs scored at or above the daily-list floor. */
export function isReviewable(job: Pick<JobCard, 'funnel_stage' | 'user_fit_score' | 'fit_score'>): boolean {
  return (
    (job.funnel_stage || 'backlog') === 'backlog' &&
    job.user_fit_score == null &&
    job.fit_score != null &&
    job.fit_score >= REVIEW_FLOOR
  )
}

/** Best AI score first, then more confident, then newest. */
export function compareForReview(a: JobCard, b: JobCard): number {
  const sa = a.fit_score ?? -1
  const sb = b.fit_score ?? -1
  if (sa !== sb) return sb - sa
  const ca = a.score_confidence ?? 0
  const cb = b.score_confidence ?? 0
  if (ca !== cb) return cb - ca
  return (b.discovered_at || '').localeCompare(a.discovered_at || '')
}

/**
 * "Daily list: 2 of 5" when this job shares the newest WhatsApp send from the last 7 days.
 * Null for every other job, including ones from an older send.
 */
export function dailyListProgressLabel(
  jobs: ListedJob[],
  jobId: string | null | undefined,
  now: Date = new Date(),
): string | null {
  if (!jobId) return null
  const latest = latestRecentList(jobs, now)
  if (!latest) return null
  const open = jobs.find((j) => j.job_id === jobId)
  if (open?.whatsapp_notified_at !== latest) return null
  const list = dailyListFor(jobs, jobId)
  if (!list) return null
  return `Daily list: ${list.position} of ${list.total}`
}

/** Unrated Backlog jobs at or above the floor, in review order. */
export function buildQueue(board: BoardResponse | null): JobCard[] {
  if (!board) return []
  return (board.columns.backlog || []).filter(isReviewable).sort(compareForReview)
}

/** How many floor-or-better Backlog jobs still need a look (the "Review N" badge). */
export function reviewCount(board: BoardResponse | null): number {
  if (!board) return 0
  return (board.columns.backlog || []).reduce((n, j) => n + (isReviewable(j) ? 1 : 0), 0)
}

export function inFilter(job: Pick<JobCard, 'fit_score'>, filter: ReviewFilter): boolean {
  return filter === 'all' || (job.fit_score ?? 0) >= STRONG_MIN
}

/**
 * Keep the session's order stable while the board refreshes: ids already in the
 * session stay where they were; new reviewable jobs are slotted in by score after them.
 */
export function mergeQueue(prevIds: string[], fresh: JobCard[]): string[] {
  const known = new Set(prevIds)
  return [...prevIds, ...fresh.filter((j) => !known.has(j.job_id)).map((j) => j.job_id)]
}

export type ReviewPosition = {
  /** Job to show now, or null when everything in the filter is answered. */
  current: string | null
  /** 1-based number of the current job ("12 of 143"); equals answered + 1. */
  number: number
  answered: number
  total: number
}

export function reviewPosition(
  ids: string[],
  jobs: Record<string, Pick<JobCard, 'fit_score'> | undefined>,
  answers: Record<string, ReviewAnswer | undefined>,
  filter: ReviewFilter,
): ReviewPosition {
  let total = 0
  let answered = 0
  let current: string | null = null
  for (const id of ids) {
    const job = jobs[id]
    if (!job || !inFilter(job, filter)) continue
    total += 1
    if (answers[id]) answered += 1
    else if (current == null) current = id
  }
  return { current, number: Math.min(answered + 1, total), answered, total }
}

/** The next unanswered ids after `current` (to prefetch descriptions). */
export function upcoming(
  ids: string[],
  jobs: Record<string, Pick<JobCard, 'fit_score'> | undefined>,
  answers: Record<string, ReviewAnswer | undefined>,
  filter: ReviewFilter,
  count = 2,
): string[] {
  const out: string[] = []
  for (const id of ids) {
    const job = jobs[id]
    if (!job || answers[id] || !inFilter(job, filter)) continue
    out.push(id)
    if (out.length > count) break
  }
  return out.slice(1)
}

export type SessionCounts = Record<ReviewAnswer, number>

export function sessionCounts(answers: Record<string, ReviewAnswer | undefined>): SessionCounts {
  const counts: SessionCounts = { interested: 0, not_for_me: 0, skip: 0 }
  for (const a of Object.values(answers)) if (a) counts[a] += 1
  return counts
}

/** Forget skips so the skipped jobs come round again. */
export function clearSkips(answers: Record<string, ReviewAnswer | undefined>): Record<string, ReviewAnswer> {
  const next: Record<string, ReviewAnswer> = {}
  for (const [id, a] of Object.entries(answers)) if (a && a !== 'skip') next[id] = a
  return next
}

export type ReviewSummaryJob = Pick<JobCard, 'job_id' | 'url' | 'title' | 'company' | 'fit_score'>

export type ReviewPrepareItem = {
  job: ReviewSummaryJob
  /** Live stage on the board when known (for example, 'applied' after returning from the drawer). */
  stage: string | null
  /** True while the job is still waiting to be applied to in Prepare. */
  ready: boolean
}

/** Jobs marked Interested in this session, in review order, paired with their current board stage. */
export function sessionInterestedJobs(
  history: { id: string; answer: ReviewAnswer; job: ReviewSummaryJob }[],
  answers: Record<string, ReviewAnswer | undefined>,
  board: BoardResponse | null,
): ReviewPrepareItem[] {
  const byId = new Map<string, JobCard>()
  if (board) {
    for (const col of Object.values(board.columns)) {
      for (const card of col) byId.set(card.job_id, card)
    }
  }
  const seenIds = new Set<string>()
  const out: ReviewPrepareItem[] = []
  for (const step of history) {
    if (step.answer !== 'interested' || answers[step.id] !== 'interested' || seenIds.has(step.id)) continue
    seenIds.add(step.id)
    const live = byId.get(step.id)
    const stage = live?.funnel_stage ?? null
    const ready = stage == null || stage === 'prepare' || stage === 'backlog'
    out.push({ job: live ?? step.job, stage, ready })
  }
  return out
}

export type ReviewKey = ReviewAnswer | 'undo' | 'posting' | 'open' | { reason: number }

/** Keyboard map. Returns null for keys the page should ignore (typing, other shortcuts). */
export function keyAction(e: Pick<KeyboardEvent, 'key' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>): ReviewKey | null {
  if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'z') return 'undo'
  if (e.metaKey || e.ctrlKey || e.altKey) return null
  switch (e.key) {
    case 'ArrowRight':
    case 'i':
    case 'I':
      return 'interested'
    case 'ArrowLeft':
    case 'n':
    case 'N':
      return 'not_for_me'
    case 'ArrowDown':
    case 's':
    case 'S':
      return 'skip'
    case 'u':
    case 'U':
      return 'undo'
    case 'o':
    case 'O':
      return 'posting'
    case 'f':
    case 'F':
      return 'open'
  }
  if (/^[1-9]$/.test(e.key)) return { reason: Number(e.key) - 1 }
  return null
}

/** Horizontal swipe result: commit when dragged past `threshold` px, else snap back. */
export function swipeAnswer(dx: number, threshold: number): ReviewAnswer | null {
  if (dx >= threshold) return 'interested'
  if (dx <= -threshold) return 'not_for_me'
  return null
}
