/** @vitest-environment jsdom */
import { createElement } from 'react'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/lib/me', () => ({
  useMe: () => ({
    me: {
      email: 'user1@example.com',
      is_admin: false,
      auth_mode: 'dev',
      active_user: 'user1',
      setup_complete: true,
      profiles: [],
      can_create_profile: false,
    },
    loading: false,
    error: null,
    refresh: async () => null,
  }),
}))

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    getJob: vi.fn(async (j: { job_id: string }) => j),
    getCriteria: vi.fn(async () => {
      throw new Error('offline')
    }),
  }
})

import type { BoardResponse, JobCard, Profile } from '@/lib/api'
import { job } from '@/lib/__tests__/fixtures'
import { ReviewPage } from '@/pages/ReviewPage'

const profile = {
  user_id: 'user1',
  name: 'Alex Rivera',
  apply_enabled: false,
  search_enabled: true,
  stats: {},
  stage_counts: {},
  source: 'fixture',
} as Profile

function boardOf(columns: Record<string, JobCard[]>): BoardResponse {
  const stages = Object.keys(columns)
  const total = stages.reduce((n, stage) => n + columns[stage].length, 0)
  return { stages, columns, total }
}

function renderReview(board: BoardResponse) {
  return render(createElement(MemoryRouter, null, createElement(ReviewPage, { board, profile, onChanged: () => undefined })))
}

beforeEach(() => {
  sessionStorage.clear()
  window.matchMedia = vi.fn().mockReturnValue({
    matches: false,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }) as unknown as typeof window.matchMedia
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe() {}
      disconnect() {}
    },
  )
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('Quick review daily list progress', () => {
  const latest = new Date(Date.now() - 60 * 60 * 1000).toISOString()
  const older = new Date(Date.now() - 3 * 24 * 60 * 60 * 1000).toISOString()

  it('shows the place on the latest daily list', async () => {
    const board = boardOf({
      prepare: [job({ job_id: 'prep', title: 'Director', fit_score: 9, funnel_stage: 'prepare', whatsapp_notified_at: latest })],
      backlog: [
        job({ job_id: 'current', title: 'Program Manager', fit_score: 8, whatsapp_notified_at: latest }),
        job({ job_id: 'next', title: 'Operations Lead', fit_score: 7.5, whatsapp_notified_at: latest }),
        job({ job_id: 'third', title: 'Project Lead', fit_score: 7.2, whatsapp_notified_at: latest }),
        job({ job_id: 'below', title: 'Coordinator', fit_score: 6, whatsapp_notified_at: latest }),
        job({ job_id: 'plain', title: 'Analyst', fit_score: 7, whatsapp_notified_at: null }),
      ],
    })
    renderReview(board)
    expect(await screen.findByRole('heading', { name: 'Program Manager' })).toBeTruthy()
    expect(screen.getByText('Daily list: 2 of 5')).toBeTruthy()
  })

  it('omits the line for a backlog job that is not on the latest send', async () => {
    const board = boardOf({
      backlog: [
        job({ job_id: 'plain', title: 'Analyst', fit_score: 9, whatsapp_notified_at: null }),
        job({ job_id: 'older', title: 'Older role', fit_score: 8, whatsapp_notified_at: older }),
        job({ job_id: 'listed', title: 'Listed role', fit_score: 7, whatsapp_notified_at: latest }),
      ],
    })
    renderReview(board)
    expect(await screen.findByRole('heading', { name: 'Analyst' })).toBeTruthy()
    expect(screen.queryByText(/Daily list:/)).toBeNull()
  })
})
