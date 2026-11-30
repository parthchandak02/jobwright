import type { CheckinAnswer } from '@/lib/api'

const DAY_MS = 86_400_000

/**
 * Whether the job panel asks "Heard back from <Company>?": only for Applied jobs with no
 * outcome, when the check-in is due (applied 7+ days ago, not answered in the last 7) or
 * the person came from the WhatsApp check-in link (`?checkin=1`) and has not answered today.
 */
export function shouldShowCheckin(input: {
  funnelStage: string | null | undefined
  outcome: string | null | undefined
  checkinOpen: boolean | undefined
  fromLink: boolean
  answeredAt?: string | null
  now?: number
}): boolean {
  if (input.funnelStage !== 'applied' || input.outcome) return false
  if (input.checkinOpen) return true
  const answered = input.answeredAt ? new Date(input.answeredAt).getTime() : NaN
  const answeredToday = !Number.isNaN(answered) && (input.now ?? Date.now()) - answered < DAY_MS
  return input.fromLink && !answeredToday
}

export type CheckinChoice = { answer: CheckinAnswer; label: string; variant: 'primary' | 'secondary' | 'ghost' }

/** The buttons, in order: "No response" only from 21 days after applying. */
export function checkinChoices(offerNoResponse: boolean | undefined): CheckinChoice[] {
  const choices: CheckinChoice[] = [
    { answer: 'interview', label: 'Interview', variant: 'primary' },
    { answer: 'rejected', label: 'They said no', variant: 'secondary' },
    { answer: 'nothing_yet', label: 'Nothing yet', variant: 'ghost' },
  ]
  if (offerNoResponse) choices.push({ answer: 'no_response', label: 'No response', variant: 'ghost' })
  return choices
}

export const CHECKIN_TOAST: Record<CheckinAnswer, string> = {
  interview: 'Great news! Moved to Interviewing.',
  rejected: 'Sorry to hear it. Moved to Closed.',
  nothing_yet: "Got it. We'll ask again in a week.",
  no_response: 'Moved to Closed (no response).',
}
