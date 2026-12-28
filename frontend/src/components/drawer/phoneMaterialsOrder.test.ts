/** @vitest-environment jsdom */
import { createElement } from 'react'
import { act, cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const apiFetch = vi.fn()

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    apiFetch: (...args: unknown[]) => apiFetch(...args),
    getBaseMaterials: vi.fn(async () => ({ resume_markdown: '', has_resume_pdf: false, resume_pdf_mtime: null, cover_letter_examples: [] })),
    getPersonalDetails: vi.fn(async () => ({})),
    getApplicationAnswers: vi.fn(async () => ({ version: 1, answers: {}, custom: {}, fields: [], missing: [] })),
    getConnector: vi.fn(async () => ({ clients: [] })),
    listRuns: vi.fn(async () => []),
  }
})

import { JobDrawer } from '@/components/JobDrawer'
import type { JobCard } from '@/lib/api'
import { PANEL_WIDTH_KEY } from '@/lib/jobPanel'

const FAKE_JOB = {
  job_id: 'abc123def456', whatsapp_notified_at: null, url: 'https://jobs.example.com/1', title: 'Senior Product Designer',
  company: 'Northwind Labs', site: 'indeed', location: 'San Francisco, CA', salary: '$165,000 - $190,000',
  work_model: 'hybrid', sponsorship_status: 'not_found', fit_score: 9, keywords: 'design', reasoning: 'Strong fit.',
  funnel_stage: 'prepare', outcome: null, source: 'discover', applied_manually: false, applied_at: null,
  first_response_at: null, follow_up_at: null, notes: null, board_updated_by: 'agent', board_updated_at: null,
  has_resume: true, has_cover: true, application_url: 'https://jobs.example.com/1',
  discovered_at: '2026-09-28T06:12:00', apply_status: null,
  full_description: '## About the role\n\nNorthwind Labs is hiring a Senior Product Designer to lead the analytics workspace.',
} as JobCard

const flush = () => act(async () => { for (let i = 0; i < 8; i++) await Promise.resolve() })

function mockViewport(docked: boolean) {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: docked ? query.includes('min-width') : false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia
}

function headingFollows(first: HTMLElement, second: HTMLElement) {
  return Boolean(first.compareDocumentPosition(second) & Node.DOCUMENT_POSITION_FOLLOWING)
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ pending: [] }), { status: 200 })))
  if (!globalThis.CSS?.escape) vi.stubGlobal('CSS', { escape: (s: string) => s })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 })
  localStorage.setItem(PANEL_WIDTH_KEY, '850')
  apiFetch.mockImplementation(async (path: string) => {
    if (path === '/jobs/abc123def456') return FAKE_JOB
    if (path.endsWith('/materials')) {
      return { resume_md: 'Tailored resume for Northwind Labs.', resume_docx: 'resume.docx', cover_md: 'Dear Northwind Labs team,', cover_docx: 'cover.docx' }
    }
    if (path.endsWith('/connections')) return { csv_contacts: [], web_contacts: [], manual_contacts: [] }
    if (path.endsWith('/history')) return { history: [] }
    if (path.startsWith('/apply/picks')) return { picks: [] }
    return {}
  })
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
  localStorage.removeItem(PANEL_WIDTH_KEY)
})

describe('JobDrawer phone materials order', () => {
  it('puts resume and cover letter before the job description on a phone-width drawer', async () => {
    mockViewport(false)
    render(createElement(MemoryRouter, null, createElement(JobDrawer, { jobKey: 'abc123def456', onClose: () => {}, onChanged: () => {} })))
    await flush()

    const resume = screen.getByRole('heading', { name: 'Resume' })
    const cover = screen.getByRole('heading', { name: 'Cover letter' })
    const description = screen.getByRole('heading', { name: 'Job description' })
    expect(headingFollows(resume, cover)).toBe(true)
    expect(headingFollows(cover, description)).toBe(true)
  })

  it('keeps the job description before materials in the wide two-column panel', async () => {
    mockViewport(true)
    render(createElement(MemoryRouter, null, createElement(JobDrawer, { jobKey: 'abc123def456', onClose: () => {}, onChanged: () => {} })))
    await flush()

    const resume = screen.getByRole('heading', { name: 'Resume' })
    const description = screen.getByRole('heading', { name: 'Job description' })
    expect(headingFollows(description, resume)).toBe(true)
  })
})
