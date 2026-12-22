/** Phone board shows one lane. `?stage=` wins; otherwise the last lane chosen, then the first with jobs. */
export function pickPhoneLane(
  stages: string[],
  filterStage: string,
  saved: string | null,
  columns: Record<string, readonly unknown[] | undefined>,
  listOnly: boolean,
): string {
  if (filterStage !== 'all') return filterStage
  const firstWithJobs = stages.find((s) => (columns[s] || []).length > 0) || stages[0] || 'backlog'
  if (saved && stages.includes(saved)) {
    // Today's list hides jobs that were not on that send, so a saved empty lane would look blank.
    if (!listOnly || (columns[saved] || []).length > 0) return saved
  }
  return firstWithJobs
}
