import { describe, expect, it } from 'vitest'
import type { BoardResponse, JobCard } from '@/lib/api'
import { laneCounts, totalCount } from '@/lib/boardCounts'

const card = (url: string, stage: string) => ({ url, job_id: url, funnel_stage: stage }) as unknown as JobCard

const board: BoardResponse = {
  stages: ['backlog', 'prepare', 'closed'],
  columns: { backlog: [card('a', 'backlog'), card('b', 'backlog')], prepare: [card('c', 'prepare')], closed: [] },
  total: 3,
  closed_total: 40,
  backlog_total: 900,
  stage_counts: { backlog: 900, prepare: 1, closed: 40 },
}

describe('header job count', () => {
  it('shows the true total, not the cards loaded', () => {
    const counts = laneCounts(board, board.columns, false)
    expect(totalCount(counts, board.stages)).toBe(941)
    expect(totalCount(counts, ['backlog'])).toBe(900)
  })

  it('counts the matches shown while searching or filtering', () => {
    const counts = laneCounts(board, { backlog: [card('a', 'backlog')], prepare: [], closed: [] }, true)
    expect(totalCount(counts, board.stages)).toBe(1)
  })
})
