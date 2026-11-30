import { useState } from 'react'
import { Check, Copy, ExternalLink, Handshake } from 'lucide-react'
import { toast } from 'sonner'
import { DrawerSection } from '@/components/DrawerSection'
import { Button } from '@/components/ui/button'
import { markContactMessaged, type JobCard, type WarmIntro as WarmIntroData } from '@/lib/api'
import { writeClipboardText } from '@/lib/clipboard'
import { errorMessage } from '@/lib/utils'
import { fmtDay } from './format'

type Props = {
  job: JobCard
  intro: WarmIntroData | null | undefined
  messagedAt: string | null | undefined
  onChanged: (job: JobCard) => void
}

/**
 * The best ranked 1st-degree contact at this company, a ready three-line message with Copy,
 * and a "Messaged" tap that records it. Nothing at all without a ranked contact
 * (no connections.csv means no section, never a nag to upload one).
 */
export function WarmIntro({ job, intro, messagedAt, onChanged }: Props) {
  const [busy, setBusy] = useState(false)
  if (!intro) return null

  async function copy() {
    if (await writeClipboardText(intro!.draft)) toast.success('Message copied')
    else toast.error('Copy failed')
  }

  async function mark(undo: boolean) {
    setBusy(true)
    try {
      onChanged(await markContactMessaged(job, undo))
      if (!undo) {
        toast.success(`Marked ${intro!.first_name} as messaged`, {
          action: { label: 'Undo', onClick: () => void mark(true) },
        })
      }
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  const meta = [intro.relation, intro.position].filter(Boolean).join(' · ')
  return (
    <DrawerSection
      title={
        <span className="inline-flex items-center gap-2">
          <Handshake className="size-4 text-muted-foreground" aria-hidden />
          Warm intro
        </span>
      }
    >
      <div className="flex flex-col gap-3">
        <div className="flex min-w-0 items-start justify-between gap-2">
          <div className="min-w-0">
            <p className="text-label break-words text-foreground">{intro.name}</p>
            {meta ? <p className="text-caption break-words text-muted-foreground">{meta}</p> : null}
          </div>
          {intro.url ? (
            <Button asChild size="sm" variant="ghost" className="shrink-0">
              <a href={intro.url} target="_blank" rel="noreferrer">
                <ExternalLink /> LinkedIn
              </a>
            </Button>
          ) : null}
        </div>
        <p className="whitespace-pre-line rounded-md bg-surface-muted p-3 text-body text-foreground">{intro.draft}</p>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" onClick={() => void copy()}>
            <Copy /> Copy message
          </Button>
          {messagedAt ? (
            <>
              <span className="inline-flex items-center gap-1.5 text-caption text-muted-foreground">
                <Check className="size-3.5" aria-hidden /> Messaged {fmtDay(messagedAt)}
              </span>
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => void mark(true)}>
                Undo
              </Button>
            </>
          ) : (
            <Button size="sm" variant="ghost" disabled={busy} onClick={() => void mark(false)}>
              <Check /> Messaged
            </Button>
          )}
        </div>
      </div>
    </DrawerSection>
  )
}
