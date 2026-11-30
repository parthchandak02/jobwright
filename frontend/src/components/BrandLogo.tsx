import { cn } from '@/lib/utils'

type Props = {
  className?: string
  title?: string
}

/** Shared top-bar height for sidebar brand + main header (56px).
 *  Mobile: auto height + wrap so toolbar buttons stack instead of overflowing
 *  the fixed 56px box and painting over the board. */
export const APP_SHELL_HEADER_HEIGHT =
  'flex min-h-14 max-md:h-auto max-md:flex-wrap max-md:py-2 shrink-0 items-center gap-3 px-4 md:h-14'

export const APP_SHELL_HEADER = `${APP_SHELL_HEADER_HEIGHT} app-shell-header`

/**
 * jobwright mark (folded page, chosen 2026-11-30): a page with a turned corner and a check, stroke-only.
 * Uses currentColor so it sits cleanly on the sidebar without a badge box.
 */
export function BrandLogo({ className, title = 'jobwright' }: Props) {
  return (
    <svg
      viewBox="0 0 32 32"
      role="img"
      aria-label={title}
      className={cn('shrink-0 text-current', className)}
      fill="none"
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M9.5 4.5h9L25 11v15a2 2 0 0 1-2 2H9.5a2 2 0 0 1-2-2V6.5a2 2 0 0 1 2-2z" strokeWidth="2.25" />
      <path d="M18.5 4.5V11H25" strokeWidth="2.25" />
      <path d="M11.5 20l3 3 6.5-7" strokeWidth="2.25" />
    </svg>
  )
}
