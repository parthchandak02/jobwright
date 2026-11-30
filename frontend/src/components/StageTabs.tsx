import type { CSSProperties } from 'react'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { STAGE_LABELS, laneTone } from '@/lib/api'
import { cn } from '@/lib/utils'

type Props = {
  stages: string[]
  /** Jobs per stage, shown after the label. */
  counts: Record<string, number>
  /** Current stage, or 'all' (only with `allCount`). */
  value: string
  onChange: (stage: string) => void
  /** Adds an "All" choice first (the list filter); omit on the one-lane board. */
  allCount?: number
  className?: string
}

function StageLabel({ label, count, stage }: { label: string; count: number; stage?: string }) {
  return (
    <span className="flex items-center gap-2 tabular-nums" style={stage ? ({ '--lane': laneTone(stage) } as CSSProperties) : undefined}>
      {stage ? <span aria-hidden className="size-2 shrink-0 rounded-full bg-(--lane)" /> : null}
      <span>{label}</span>
      <span className="text-micro font-medium text-muted-foreground">
        {count}
        <span className="sr-only"> {count === 1 ? 'job' : 'jobs'}</span>
      </span>
    </span>
  )
}

/**
 * Phone stage picker: one dropdown showing the current stage with its lane dot and count (a row
 * of tabs scrolled sideways and hid most stages). On the board it picks the one lane shown; in
 * the list it filters (with "All"). Desktop uses the sidebar instead.
 */
export function StageTabs({ stages, counts, value, onChange, allCount, className }: Props) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger className={cn('min-w-0', className)} aria-label="Stage">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {allCount != null ? (
          <SelectItem value="all">
            <StageLabel label="All" count={allCount} />
          </SelectItem>
        ) : null}
        {stages.map((stage) => (
          <SelectItem key={stage} value={stage}>
            <StageLabel label={STAGE_LABELS[stage] || stage} count={counts[stage] ?? 0} stage={stage} />
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
