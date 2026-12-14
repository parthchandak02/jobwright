/** @vitest-environment jsdom */
import { createElement } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/components/AutoSearchControls', () => ({ AutoSearchControls: () => null }))

import { BoardHeader } from './BoardHeader'

afterEach(() => {
  cleanup()
})

function renderHeader(dailyList: { label: string; remaining: number; active: boolean; onToggle: () => void } | null) {
  return render(
    createElement(
      MemoryRouter,
      null,
      createElement(BoardHeader, {
        title: 'All jobs',
        count: 10,
        view: 'board',
        onViewChange: () => {},
        search: '',
        onSearchChange: () => {},
        pendingNotify: 0,
        onOpenWhatsApp: () => {},
        onAddJob: () => {},
        onRunDone: () => {},
        dailyList,
      }),
    ),
  )
}

describe('BoardHeader dailyList badge', () => {
  it('shows remaining count on desktop and mobile while keeping only the label hidden on mobile', () => {
    const onToggle = vi.fn()
    renderHeader({ label: "Today's list", remaining: 3, active: false, onToggle })

    const button = screen.getByRole('button', { name: "Show only Today's list from WhatsApp, 3 left" })
    expect(button.getAttribute('aria-pressed')).toBe('false')

    const label = screen.getByText("Today's list")
    expect(label.className).toContain('max-md:hidden')
    expect(label.className).toContain('board-head-label')

    const badge = screen.getByText('3 left')
    expect(badge.className).not.toContain('max-md:hidden')
    expect(badge.className).not.toContain('board-head-label')

    fireEvent.click(button)
    expect(onToggle).toHaveBeenCalledTimes(1)
  })

  it('shows done when no open jobs remain on the active daily list', () => {
    renderHeader({ label: "Today's list", remaining: 0, active: true, onToggle: () => {} })

    const button = screen.getByRole('button', { name: "Show only Today's list from WhatsApp, done" })
    expect(button.getAttribute('aria-pressed')).toBe('true')
    expect(screen.getByText('done')).toBeTruthy()
  })
})
