import { describe, expect, it } from 'vitest'
import type { BoardResponse, JobCard } from '@/lib/api'
import { placeCard } from '@/lib/useBoard'

const card = (url: string, stage: string) => ({ url, job_id: url, funnel_stage: stage }) as unknown as JobCard

describe('backlog total', () => {
  it('keeps the true Backlog count when only some cards are on the board', () => {
    const board: BoardResponse = {
      stages: ['backlog', 'prepare', 'closed'],
      columns: { backlog: [card('a', 'backlog')], prepare: [], closed: [] },
      total: 1,
      closed_total: 0,
      backlog_total: 500,
    }
    const moved = placeCard(board, { ...card('a', 'prepare') }, 'prepare')
    expect(moved.backlog_total).toBe(499)
    expect(moved.stage_counts?.backlog).toBe(499)
    expect(moved.stage_counts?.prepare).toBe(1)
  })
})
