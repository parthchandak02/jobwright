import { describe, expect, it } from 'vitest'

import { checkinChoices, shouldShowCheckin } from './checkin'

describe('shouldShowCheckin', () => {
  const base = { funnelStage: 'applied', outcome: null, checkinOpen: false, fromLink: false }

  it('asks when the check-in is due or the WhatsApp link was tapped', () => {
    expect(shouldShowCheckin({ ...base, checkinOpen: true })).toBe(true)
    expect(shouldShowCheckin({ ...base, fromLink: true })).toBe(true)
    expect(shouldShowCheckin(base)).toBe(false)
  })

  it('stops asking from the link once answered today', () => {
    const now = Date.parse('2026-11-29T12:00:00Z')
    const link = { ...base, fromLink: true, now }
    expect(shouldShowCheckin({ ...link, answeredAt: '2026-11-29T11:00:00Z' })).toBe(false)
    expect(shouldShowCheckin({ ...link, answeredAt: '2026-11-20T11:00:00Z' })).toBe(true)
  })

  it('never asks outside Applied or once there is an outcome', () => {
    for (const stage of ['backlog', 'prepare', 'in_progress', 'offer', 'closed', null]) {
      expect(shouldShowCheckin({ ...base, funnelStage: stage, checkinOpen: true, fromLink: true })).toBe(false)
    }
    expect(shouldShowCheckin({ ...base, outcome: 'rejected', fromLink: true })).toBe(false)
  })
})

describe('checkinChoices', () => {
  it('offers three answers, and No response only from day 21', () => {
    expect(checkinChoices(false).map((c) => c.label)).toEqual(['Interview', 'They said no', 'Nothing yet'])
    expect(checkinChoices(true).map((c) => c.answer)).toEqual(['interview', 'rejected', 'nothing_yet', 'no_response'])
    expect(checkinChoices(true).filter((c) => c.variant === 'primary')).toHaveLength(1)
  })
})
