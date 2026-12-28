/** @vitest-environment jsdom */
import { createElement } from 'react'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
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
    rateJob: vi.fn(async () => ({})),
    moveJob: vi.fn(async (j: unknown) => ({ from_stage: 'backlog', job: j })),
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

function LocationProbe() {
  const loc = useLocation()
  return createElement('div', { 'data-testid': 'location' }, `${loc.pathname}${loc.search}`)
}

function renderReview(board: BoardResponse) {
  return render(
    createElement(
      MemoryRouter,
      { initialEntries: ['/review'] },
      createElement(
        Routes,
        null,
        createElement(Route, { path: '/review', element: createElement(ReviewPage, { board, profile, onChanged: () => undefined }) }),
        createElement(Route, { path: '/jobs/:jobId', element: createElement(LocationProbe) }),
        createElement(Route, { path: '/', element: createElement(LocationProbe) }),
      ),
    ),
  )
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

describe('Quick review caught-up Prepare jobs', () => {
  it('offers Interested jobs to open with from=review when caught up', async () => {
    const board = boardOf({
      backlog: [
        job({ job_id: 'j1', title: 'Product Lead', company: 'Northwind', fit_score: 9 }),
        job({ job_id: 'j2', title: 'Ops Manager', company: 'Acme', fit_score: 8 }),
        job({ job_id: 'j3', title: 'Program Analyst', company: 'Globex', fit_score: 7 }),
      ],
    })
    renderReview(board)

    expect(await screen.findByRole('heading', { name: 'Product Lead' })).toBeTruthy()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Interested' }))
    })
    expect(await screen.findByRole('heading', { name: 'Ops Manager' })).toBeTruthy()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Not for me' }))
    })
    expect(await screen.findByRole('heading', { name: 'Program Analyst' })).toBeTruthy()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Interested' }))
    })

    expect(await screen.findByRole('heading', { name: 'You’re all caught up' })).toBeTruthy()
    expect(screen.getByText('Moved to Prepare')).toBeTruthy()
    expect(screen.getByRole('link', { name: /Product Lead/i }).getAttribute('href')).toBe('/jobs/j1?from=review')
    expect(screen.getByRole('link', { name: /Program Analyst/i }).getAttribute('href')).toBe('/jobs/j3?from=review')
    expect(screen.queryByRole('link', { name: /Ops Manager/i })).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Open to apply' }))
    expect(screen.getByTestId('location').textContent).toBe('/jobs/j1?from=review')
  })

  it('tracks jobs already moved to Applied and targets the next Prepare job', async () => {
    const j1 = job({ job_id: 'j1', title: 'Product Lead', company: 'Northwind', fit_score: 9, funnel_stage: 'applied' })
    const j2 = job({ job_id: 'j2', title: 'Program Analyst', company: 'Globex', fit_score: 8, funnel_stage: 'prepare' })
    sessionStorage.setItem(
      'jobwright-review:user1',
      JSON.stringify({
        ids: ['j1', 'j2'],
        answers: { j1: 'interested', j2: 'interested' },
        history: [
          { id: 'j1', answer: 'interested', job: { job_id: 'j1', url: j1.url, title: j1.title, company: j1.company, fit_score: 9 } },
          { id: 'j2', answer: 'interested', job: { job_id: 'j2', url: j2.url, title: j2.title, company: j2.company, fit_score: 8 } },
        ],
        seen: {},
      }),
    )
    const board = boardOf({ backlog: [], prepare: [j2], applied: [j1] })
    renderReview(board)

    expect(await screen.findByRole('heading', { name: 'You’re all caught up' })).toBeTruthy()
    expect(screen.getByText('Applied')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Open to apply' }))
    expect(screen.getByTestId('location').textContent).toBe('/jobs/j2?from=review')
  })

  it('does not show Prepare actions when no jobs were marked Interested', async () => {
    const board = boardOf({
      backlog: [job({ job_id: 'j1', title: 'Ops Manager', fit_score: 8 })],
    })
    renderReview(board)

    expect(await screen.findByRole('heading', { name: 'Ops Manager' })).toBeTruthy()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Skip' }))
    })

    expect(await screen.findByRole('heading', { name: 'You’re all caught up' })).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Open to apply' })).toBeNull()
    expect(screen.queryByText('Moved to Prepare')).toBeNull()
  })
})
