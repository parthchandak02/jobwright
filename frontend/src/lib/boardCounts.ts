import type { BoardResponse, JobCard } from '@/lib/api'

/**
 * Jobs per lane. The board loads only some cards (Backlog is capped, Closed is not sent), so
 * without a search or filter each lane uses the server's true total; with one, the matches shown.
 */
export function laneCounts(
  board: BoardResponse,
  shownColumns: Record<string, JobCard[]>,
  narrowed: boolean,
  fallback?: Record<string, number>,
): Record<string, number> {
  const counts: Record<string, number> = {}
  for (const s of board.stages) {
    const shown = (shownColumns[s] || []).length
    counts[s] = narrowed ? shown : (board.stage_counts?.[s] ?? fallback?.[s] ?? shown)
  }
  return counts
}

/** Sum of the given lanes' counts (the header count and the "All N" choice). */
export function totalCount(counts: Record<string, number>, stages: string[]): number {
  return stages.reduce((n, s) => n + (counts[s] ?? 0), 0)
}
