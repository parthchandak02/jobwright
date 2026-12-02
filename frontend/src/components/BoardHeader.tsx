import { useState } from 'react'
import { CalendarCheck, Layers, Plus, Search } from 'lucide-react'
import { Link } from 'react-router-dom'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { APP_SHELL_HEADER } from '@/components/BrandLogo'
import { AutoSearchControls } from '@/components/AutoSearchControls'
import { FieldHint } from '@/components/FieldHint'
import { ScoreBadge } from '@/components/ScoreBadge'
import { ViewModeTabs, type ViewMode } from '@/components/ViewModeTabs'
import { WhatsAppIcon } from '@/components/WhatsAppIcon'
import { cn } from '@/lib/utils'

/** The key for the board's signals: score colours. One meaning per colour, everywhere. */
function BoardKey() {
  const rows: [number, string][] = [
    [8, '7 to 10: strong match'],
    [6, '5 or 6: partial match'],
    [3, 'Under 5: weak match'],
  ]
  return (
    <div className="space-y-2 py-0.5">
      <p className="font-medium text-foreground">Fit score</p>
      <ul className="space-y-1.5">
        {rows.map(([n, text]) => (
          <li key={n} className="flex items-center gap-2">
            <ScoreBadge score={n} label="none" /> {text}
          </li>
        ))}
      </ul>
      <p>Tap a score to correct it. Your corrections teach the scorer.</p>
    </div>
  )
}

function BoardSearch({
  value,
  onChange,
  focusOnMount,
  className,
}: {
  value: string
  onChange: (v: string) => void
  /** Focus the field when it appears (phone: right after the user taps the search button). */
  focusOnMount?: boolean
  className?: string
}) {
  return (
    <div className={cn('relative', className)}>
      <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
      <Input
        type="search"
        value={value}
        // Only set when the user just opened search, so focus follows their action instead of
        // jumping on page load.
        // eslint-disable-next-line jsx-a11y/no-autofocus
        autoFocus={focusOnMount}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Escape') onChange('')
        }}
        placeholder="Search title, company or place"
        className="pl-9 md:h-9"
        aria-label="Search jobs"
      />
    </div>
  )
}

type Props = {
  title: string
  /** Jobs in view; hidden until the board has loaded. */
  count: number | null
  view: ViewMode | null
  onViewChange: (view: ViewMode) => void
  search: string
  onSearchChange: (q: string) => void
  pendingNotify: number
  onOpenWhatsApp: () => void
  onAddJob: () => void
  onRunDone: () => void
  /** Unrated Backlog jobs; shows a "Review N" link to /review when above 0. */
  reviewCount?: number
  /** The newest WhatsApp send, when recent: a toggle that narrows the board to its jobs (?list=today). */
  dailyList?: { label: string; remaining: number; active: boolean; onToggle: () => void } | null
}

/** Sticky board header: title + count, view tabs, search, Auto Search, WhatsApp and Add job. */
export function BoardHeader({
  title,
  count,
  view,
  onViewChange,
  search,
  onSearchChange,
  pendingNotify,
  onOpenWhatsApp,
  onAddJob,
  onRunDone,
  reviewCount = 0,
  dailyList = null,
}: Props) {
  // Phone: search opens over the header. Starts open when a shared link carries a search.
  const [searchOpen, setSearchOpen] = useState(() => Boolean(search))

  return (
    <header
      className={cn(
        'board-head sticky top-0 z-20 border-b border-border shadow-e1',
        APP_SHELL_HEADER,
        'max-md:h-14 max-md:flex-nowrap max-md:gap-1 max-md:px-2 max-md:py-0',
      )}
    >
      {searchOpen ? (
        <div className="flex min-w-0 flex-1 items-center gap-1 md:hidden">
          <BoardSearch value={search} onChange={onSearchChange} focusOnMount={!search} className="flex-1" />
          <Button
            type="button"
            variant="ghost"
            onClick={() => {
              onSearchChange('')
              setSearchOpen(false)
            }}
          >
            Cancel
          </Button>
        </div>
      ) : null}
      <div className={cn('flex min-w-0 flex-1 items-center gap-1 md:gap-4', searchOpen && 'max-md:hidden')}>
        <h1 className="board-head-title min-w-0 truncate text-heading text-foreground max-md:pl-2">
          {title}
          {count != null ? <span className="ml-2 font-normal text-muted-foreground tabular-nums">{count}</span> : null}
        </h1>
        <FieldHint text={<BoardKey />} label="What the colours mean" className="-ml-1 max-md:-ml-0.5" />
        <div className="max-md:hidden">
          <ViewModeTabs value={view} onChange={onViewChange} />
        </div>
        <BoardSearch value={search} onChange={onSearchChange} className="board-head-search w-64 max-md:hidden" />

        <div className="ml-auto flex shrink-0 items-center gap-0.5 md:gap-2">
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            className="md:hidden"
            onClick={() => setSearchOpen(true)}
            aria-label="Open search"
          >
            <Search />
          </Button>

          {dailyList ? (
            (() => {
              const statusText = dailyList.remaining > 0 ? `${dailyList.remaining} left` : 'done'
              return (
                <Button
                  type="button"
                  size="sm"
                  variant={dailyList.active ? 'ai' : 'ghost'}
                  className="touch-target max-md:h-9 max-md:gap-1 max-md:px-2 max-md:has-[>svg]:px-2"
                  onClick={dailyList.onToggle}
                  aria-pressed={dailyList.active}
                  aria-label={`Show only ${dailyList.label} from WhatsApp, ${statusText}`}
                  title={dailyList.active ? 'Showing the latest WhatsApp list. Tap to show all jobs.' : 'Show only the latest WhatsApp list'}
                >
                  <CalendarCheck />
                  <span className="board-head-label max-md:hidden">{dailyList.label}</span>
                  <span
                    className={cn(
                      'rounded-full px-1.5 py-0.5 text-micro leading-none font-medium tabular-nums',
                      dailyList.remaining === 0
                        ? 'tone-tint border [--tone:var(--success)]'
                        : dailyList.active
                          ? 'bg-primary/15 text-accent-foreground'
                          : 'bg-surface-muted text-foreground',
                    )}
                  >
                    {statusText}
                  </span>
                </Button>
              )
            })()
          ) : null}

          {/* Phones reach Review from the tab bar (it carries the count), so only desktop shows it here. */}
          {reviewCount > 0 ? (
            <Button asChild size="sm" variant="primary" className="max-md:hidden" title="Go through new jobs one at a time">
              <Link to="/review" aria-label={`Review ${reviewCount} new jobs`}>
                <Layers /> <span className="board-head-label">Review</span>
                <span className="rounded-full bg-primary-foreground/20 px-1.5 text-micro tabular-nums">{reviewCount}</span>
              </Link>
            </Button>
          ) : null}
          <AutoSearchControls onRunDone={onRunDone} iconOnly />

          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            className="relative md:hidden"
            onClick={onOpenWhatsApp}
            aria-label={`Daily WhatsApp list${pendingNotify ? `, ${pendingNotify} waiting` : ''}`}
          >
            <WhatsAppIcon className="text-whatsapp" />
            {pendingNotify > 0 ? (
              <span className="absolute top-0 right-0 min-w-4 rounded-full bg-primary px-1 text-center text-micro leading-4 text-primary-foreground tabular-nums">
                {pendingNotify}
              </span>
            ) : null}
          </Button>
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            className="relative max-md:hidden"
            onClick={onOpenWhatsApp}
            title="Daily WhatsApp list"
            aria-label={`Daily WhatsApp list${pendingNotify ? `, ${pendingNotify} waiting` : ''}`}
          >
            <WhatsAppIcon className="text-whatsapp" />
            {pendingNotify > 0 ? (
              <span className="absolute -top-1 -right-1 min-w-4 rounded-full bg-primary px-1 text-center text-micro leading-4 text-primary-foreground tabular-nums">
                {pendingNotify}
              </span>
            ) : null}
          </Button>

          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            className="md:hidden"
            onClick={onAddJob}
            aria-label="Add a job"
          >
            <Plus />
          </Button>
          <Button
            size="icon-sm"
            variant="ghost"
            className="max-md:hidden"
            onClick={onAddJob}
            title="Add a job by its link"
            aria-label="Add a job"
          >
            <Plus />
          </Button>
        </div>
      </div>
    </header>
  )
}
