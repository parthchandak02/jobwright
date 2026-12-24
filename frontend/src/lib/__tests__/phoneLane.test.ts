import { describe, expect, it } from 'vitest'

import { pickPhoneLane } from '@/lib/phoneLane'

const STAGES = ['backlog', 'prepare', 'applied', 'in_progress', 'offer', 'closed']

describe('pickPhoneLane', () => {
  it('opens a lane that still has Today\'s list jobs when the saved lane is empty', () => {
    const columns = {
      backlog: [],
      prepare: [{ job_id: 'a' }],
      applied: [],
      in_progress: [],
      offer: [],
      closed: [],
    }
    expect(pickPhoneLane(STAGES, 'all', 'backlog', columns, true)).toBe('prepare')
  })

  it('keeps the saved lane when it still has Today\'s list jobs', () => {
    const columns = {
      backlog: [{ job_id: 'b' }],
      prepare: [{ job_id: 'a' }],
      applied: [],
      in_progress: [],
      offer: [],
      closed: [],
    }
    expect(pickPhoneLane(STAGES, 'all', 'backlog', columns, true)).toBe('backlog')
  })
})
