/** @vitest-environment jsdom */
import { createElement } from 'react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { BoardResponse, Profile } from '@/lib/api'
import { job } from '@/lib/__tests__/fixtures'

const nowIso = new Date().toISOString()

const TODAY_1 = job({
  job_id: 'today-1',
  title: 'Today Lead',
  company: 'Today Co',
  fit_score: 9,
  funnel_stage: 'backlog',
  whatsapp_notified_at: nowIso,
})

const TODAY_2 = job({
  job_id: 'today-2',
  title: 'Today Ops',
  company: 'Second Co',
  fit_score: 8,
  funnel_stage: 'prepare',
  whatsapp_notified_at: nowIso,
})

const BOARD_OTHER = job({
  job_id: 'other-1',
  title: 'Other Role',
  company: 'Other Co',
  fit_score: 7,
  funnel_stage: 'backlog',
  whatsapp_notified_at: null,
})

const BOARD: BoardResponse = {
  stages: ['backlog', 'prepare', 'applied', 'in_progress', 'offer', 'closed'],
  columns: {
    backlog: [TODAY_1, BOARD_OTHER],
    prepare: [TODAY_2],
    applied: [],
    in_progress: [],
    offer: [],
    closed: [],
  },
  total: 3,
  stage_counts: { backlog: 2, prepare: 1, applied: 0, in_progress: 0, offer: 0, closed: 0 },
}

const PROFILE = {
  user_id: 'user1',
  name: 'Alex Rivera',
  apply_enabled: false,
  search_enabled: true,
  stats: {},
  stage_counts: BOARD.stage_counts,
  source: 'fixture',
} as Profile

vi.mock('@/lib/useBoard', () => ({
  useBoard: () => ({
    board: BOARD,
    setBoard: vi.fn(),
    profile: PROFILE,
    pendingNotify: 0,
    loading: false,
    refresh: vi.fn(async () => {}),
    refreshCard: vi.fn(async () => {}),
    moveCard: vi.fn(async () => {}),
    applyCards: vi.fn(),
    saveLaneOrder: vi.fn(async () => {}),
  }),
}))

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

vi.mock('@/components/AppSidebar', () => ({ AppSidebar: () => null }))
vi.mock('@/components/AutoSearchControls', () => ({ AutoSearchControls: () => null }))
vi.mock('@/components/ClaudeSetupBanner', () => ({ ClaudeSetupBanner: () => null }))
vi.mock('@/components/DailyBriefDialog', () => ({ DailyBriefDialog: () => null }))
vi.mock('@/components/DismissDialog', () => ({ DismissDialog: () => null }))
vi.mock('@/components/GlobalSearch', () => ({ GlobalSearch: () => null }))
vi.mock('@/components/ManualAddModal', () => ({ ManualAddModal: () => null }))
vi.mock('@/components/PhoneTabBar', () => ({ PhoneTabBar: () => null }))
vi.mock('@/components/SearchPausedBanner', () => ({ SearchPausedBanner: () => null }))
vi.mock('@/components/StatusBanner', () => ({ StatusBanner: () => null }))
vi.mock('@/components/WhatsNewAutoApply', () => ({ WhatsNewAutoApply: () => null }))

vi.mock('@/components/JobDrawer', () => ({
  JobDrawer: ({
    jobKey,
    onClose,
    onOpenJob,
  }: {
    jobKey: string | null
    onClose: () => void
    onOpenJob?: (id: string) => void
  }) =>
    jobKey
      ? createElement(
          'div',
          { 'data-testid': 'job-drawer' },
          createElement('span', null, `open:${jobKey}`),
          createElement('button', { type: 'button', onClick: onClose }, 'Back to board'),
          onOpenJob
            ? createElement('button', { type: 'button', onClick: () => onOpenJob('today-2') }, 'Next on the list')
            : null,
        )
      : null,
}))

import App from './App'

function LocationProbe() {
  const loc = useLocation()
  return createElement('div', { 'data-testid': 'location' }, `${loc.pathname}${loc.search}`)
}

function renderApp(initialEntry: string) {
  return render(
    createElement(
      MemoryRouter,
      { initialEntries: [initialEntry] },
      createElement(
        Routes,
        null,
        createElement(Route, { path: '/', element: createElement(App) }),
        createElement(Route, { path: '/jobs/:jobId', element: createElement(App) }),
      ),
      createElement(LocationProbe),
    ),
  )
}

beforeEach(() => {
  localStorage.clear()
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: query === '(max-width: 767px)',
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  })) as unknown as typeof window.matchMedia
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('WhatsApp job link navigation', () => {
  it("returns to today's list instead of the full board when closing a WhatsApp job link", () => {
    localStorage.setItem('jobwright-view', 'board')
    renderApp('/jobs/today-1?view=list&list=today')

    expect(screen.getByText('open:today-1')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Back to board' }))

    expect(screen.queryByTestId('job-drawer')).toBeNull()
    expect(screen.getByTestId('location').textContent).toBe('/?view=list&list=today')
    expect(screen.getByText('Today Lead')).toBeTruthy()
    expect(screen.getByText('Today Ops')).toBeTruthy()
    expect(screen.queryByText('Other Role')).toBeNull()
    expect(
      screen.getByRole('button', { name: /Show only Today's list from WhatsApp/i }).getAttribute('aria-pressed'),
    ).toBe('true')
  })

  it("keeps today's list when stepping to the next job and then closing", () => {
    renderApp('/jobs/today-1?view=list&list=today')

    fireEvent.click(screen.getByRole('button', { name: 'Next on the list' }))
    expect(screen.getByText('open:today-2')).toBeTruthy()
    expect(screen.getByTestId('location').textContent).toBe('/jobs/today-2?view=list&list=today')

    fireEvent.click(screen.getByRole('button', { name: 'Back to board' }))
    expect(screen.getByTestId('location').textContent).toBe('/?view=list&list=today')
    expect(screen.queryByText('Other Role')).toBeNull()
  })

  it("returns to today's list when closing a WhatsApp check-in link", () => {
    renderApp('/jobs/today-1?checkin=1&list=today')

    fireEvent.click(screen.getByRole('button', { name: 'Back to board' }))

    expect(screen.getByTestId('location').textContent).toBe('/?checkin=1&list=today')
    expect(screen.getByText('Today Lead')).toBeTruthy()
    expect(screen.queryByText('Other Role')).toBeNull()
    expect(
      screen.getByRole('button', { name: /Show only Today's list from WhatsApp/i }).getAttribute('aria-pressed'),
    ).toBe('true')
  })

  it("returns to today's list when closing a WhatsApp follow-up link", () => {
    renderApp('/jobs/today-1?list=today')

    fireEvent.click(screen.getByRole('button', { name: 'Back to board' }))

    expect(screen.getByTestId('location').textContent).toBe('/?list=today')
    expect(screen.getByText('Today Lead')).toBeTruthy()
    expect(screen.queryByText('Other Role')).toBeNull()
    expect(
      screen.getByRole('button', { name: /Show only Today's list from WhatsApp/i }).getAttribute('aria-pressed'),
    ).toBe('true')
  })

  it('returns to the full board when closing a job link with no query', () => {
    renderApp('/jobs/today-1')

    fireEvent.click(screen.getByRole('button', { name: 'Back to board' }))

    expect(screen.getByTestId('location').textContent).toBe('/')
    expect(screen.getByText('Today Lead')).toBeTruthy()
    expect(screen.getByText('Other Role')).toBeTruthy()
    expect(
      screen.getByRole('button', { name: /Show only Today's list from WhatsApp/i }).getAttribute('aria-pressed'),
    ).toBe('false')
  })
})
