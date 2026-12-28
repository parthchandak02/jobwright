import { ApplyPlanCallout } from '@/components/drawer/ApplyPlanCallout'
import { ApplyWithClaude } from '@/components/drawer/ApplyWithClaude'
import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { AlertCircle, ArrowLeft, ArrowRight, BellRing, CheckCircle2, CircleHelp, ExternalLink, ListChecks, Loader2, MessageCircleQuestion, Sparkles, XCircle } from 'lucide-react'
import { useSearchParams } from 'react-router-dom'
import { toast } from 'sonner'
import { ConnectionsPanel } from '@/components/ConnectionsPanel'
import { DismissDialog, type DismissResult } from '@/components/DismissDialog'
import { DrawerSection } from '@/components/DrawerSection'
import { followUpLabel } from '@/components/JobMetaBadges'
import { isLinkedInHref, listingHref } from '@/components/JobSummary'
import { LinkedInLogo } from '@/components/LinkedInLogo'
import { JobCoverMaterials, JobResumeMaterials } from '@/components/MaterialsPanel'
import { StagePicker } from '@/components/StagePicker'
import { Callout } from '@/components/drawer/Callout'
import { ContactDetails } from '@/components/drawer/ContactDetails'
import { shouldShowContactDetails } from '@/components/drawer/contactDetails'
import { SavedAnswers } from '@/components/drawer/SavedAnswers'
import { shouldShowSavedAnswers } from '@/components/drawer/savedAnswers'
import { EmployerLinkCallout } from '@/components/drawer/EmployerLinkCallout'
import { DesktopActions, PhoneActionBar, type DrawerAction } from '@/components/drawer/DrawerActions'
import { JobDescriptionPane } from '@/components/drawer/JobDescriptionPane'
import { JobDetails } from '@/components/drawer/JobDetails'
import { JobSidePanel } from '@/components/drawer/JobSidePanel'
import { JobHistory } from '@/components/drawer/JobHistory'
import { JobNotes } from '@/components/drawer/JobNotes'
import { JobQuestions } from '@/components/drawer/JobQuestions'
import { MatchCard } from '@/components/drawer/MatchCard'
import { CHECKIN_TOAST, checkinChoices, shouldShowCheckin } from '@/components/drawer/checkin'
import { WarmIntro } from '@/components/drawer/WarmIntro'
import { useJobDrawerData } from '@/components/drawer/useJobDrawerData'
import { useJobNotes } from '@/components/drawer/useJobNotes'
import { useAppliedPrompt } from '@/components/drawer/useAppliedPrompt'
import { dailyListFor, isRecentList, listDayLabel } from '@/components/drawer/dailyList'
import { shouldAutoStartPrepare } from '@/components/drawer/prepareAutoStart'
import { usePrepareMaterials } from '@/components/drawer/usePrepareMaterials'
import { Button } from '@/components/ui/button'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet'
import { checkinJob, followUpJob, moveJob, STAGE_LABELS, type CheckinAnswer, type JobCard, type JobOutcomeFields } from '@/lib/api'
import { DOCK_QUERY } from '@/lib/jobPanel'
import { useMediaQuery } from '@/lib/useMediaQuery'
import { cn, errorMessage } from '@/lib/utils'

type Props = {
  jobKey: string | null
  onClose: () => void
  /** Something on the job's board card changed (stage, score, materials): refetch the board. */
  onChanged: () => void
  /** Desktop panel: show another job (previous / next) without closing. */
  onOpenJob?: (jobId: string) => void
  /** The job's board card, if loaded: the panel header shows it while the job loads. */
  preview?: JobCard | null
  /** Every job on the board: finds the daily WhatsApp list the open job came on. */
  boardJobs?: JobCard[]
}

/** Sheet drawer only (below the docked-panel width): two columns from this width up. */
const WIDE_QUERY = '(min-width: 1440px)'

/**
 * One job: decision summary, actions, stage, details, then description and materials.
 * On a phone or tablet sheet, materials come before the description so she can download
 * and apply without scrolling past the posting. Wide two-column layout is unchanged.
 * Desktop (DOCK_QUERY) renders it in a panel docked beside the board (`JobSidePanel`);
 * tablets and phones keep the sheet / full-screen drawer with the phone action bar.
 */
export function JobDrawer({ jobKey, onClose, onChanged, onOpenJob, preview, boardJobs }: Props) {
  const open = !!jobKey
  const docked = useMediaQuery(DOCK_QUERY)
  const wideScreen = useMediaQuery(WIDE_QUERY)
  const { job, setJob, materials, base, connections, personal, answers, ready, reload } = useJobDrawerData(jobKey)
  const notes = useJobNotes(job)
  const [busy, setBusy] = useState(false)
  const [dismissOpen, setDismissOpen] = useState(false)
  const appliedPrompt = useAppliedPrompt(job?.job_id, job?.funnel_stage)
  const [searchParams] = useSearchParams()
  const outcomeFields = (job ?? {}) as JobOutcomeFields
  const askCheckin = shouldShowCheckin({
    funnelStage: job?.funnel_stage,
    outcome: job?.outcome,
    checkinOpen: outcomeFields.checkin_open,
    fromLink: searchParams.get('checkin') === '1',
    answeredAt: outcomeFields.checkin_answered_at,
  })
  /** The job she just marked applied or Not for me (and the lane it went to): shows "Next on the list". */
  const [stepNext, setStepNext] = useState<{ jobId: string; stage: 'applied' | 'closed' } | null>(null)
  useEffect(() => setStepNext(null), [jobKey])
  const dailyList = useMemo(() => {
    const list = dailyListFor(boardJobs ?? [], job?.job_id ?? jobKey)
    return list && isRecentList(list.sentAt) ? list : null
  }, [boardJobs, job?.job_id, jobKey])
  const listLabel = dailyList ? `${dailyList.position} of ${dailyList.total} on ${listDayLabel(dailyList.sentAt)}` : null

  const materialsChanged = () => {
    onChanged()
    reload()
  }
  const hasMaterials = Boolean(job?.has_resume || job?.has_cover || materials?.resume_md || materials?.cover_md)
  const beforeApplying = shouldShowContactDetails(job?.funnel_stage)
  const prepare = usePrepareMaterials(jobKey, materialsChanged, {
    autoStart: shouldAutoStartPrepare({
      jobId: job?.job_id,
      jobKey,
      materialsReady: ready,
      funnelStage: job?.funnel_stage,
      hasResume: Boolean(job?.has_resume),
      hasCover: Boolean(job?.has_cover),
      hasResumeMd: Boolean(materials?.resume_md),
      hasCoverMd: Boolean(materials?.cover_md),
      whatsappNotifiedAt: job?.whatsapp_notified_at,
      prepareAutoStartedAt: job?.prepare_auto_started_at,
    }),
  })

  async function doMove(toStage: string, opts?: { outcome?: string; reasons?: string[]; close_reason?: string }) {
    if (!job) return
    const fromStage = job.funnel_stage
    setBusy(true)
    try {
      const res = await moveJob(job, toStage, opts)
      setJob(res.job)
      onChanged()
      toast.success(`Moved to ${STAGE_LABELS[toStage] || toStage}`, {
        action:
          fromStage !== toStage
            ? {
                label: 'Undo',
                onClick: () => {
                  setStepNext(null)
                  void moveJob(res.job, fromStage)
                    .then((r) => {
                      setJob(r.job)
                      onChanged()
                    })
                    .catch((e) => toast.error(errorMessage(e)))
                },
              }
            : undefined,
      })
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  async function doCheckin(answer: CheckinAnswer) {
    if (!job) return
    setBusy(true)
    try {
      setJob(await checkinJob(job, answer))
      onChanged()
      toast.success(CHECKIN_TOAST[answer])
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  async function doFollowUp(action: 'followed_up' | 'no_response') {
    if (!job) return
    setBusy(true)
    try {
      setJob(await followUpJob(job, action))
      onChanged()
      toast.success(action === 'followed_up' ? "Nice. We'll remind you again later." : 'Moved to Closed (no response).')
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setBusy(false)
    }
  }

  function requestMove(toStage: string) {
    if (toStage === 'closed') setDismissOpen(true)
    else void doMove(toStage)
  }

  function onDismiss(result: DismissResult) {
    setDismissOpen(false)
    if (job && beforeApplying) setStepNext({ jobId: job.job_id, stage: 'closed' })
    void doMove('closed', { outcome: result.outcome, reasons: result.reasons, close_reason: result.note || undefined })
  }

  const href = job ? listingHref(job) : null
  const closed = job?.funnel_stage === 'closed'
  const showMaterials = !!job && (hasMaterials || job.funnel_stage !== 'backlog' || prepare.running)
  const description = job?.full_description?.trim() || ''

  const actions: DrawerAction[] = []
  if (job) {
    // One obvious next step: Open posting is the primary button before applying (while
    // "Did you apply?" shows, its Yes takes over). Prepare is secondary; it is the lead only when
    // there is no posting link to open.
    if (href) {
      actions.push({
        key: 'open',
        label: 'Open posting',
        short: 'Posting',
        icon: ExternalLink,
        variant: beforeApplying && !appliedPrompt.asking ? 'primary' : 'secondary',
        href,
        onClick: appliedPrompt.onOpenPosting,
      })
    }
    if (beforeApplying && !hasMaterials) {
      actions.push({
        key: 'prepare',
        label: prepare.running ? 'Preparing resume + letter…' : 'Prepare resume + letter',
        short: prepare.running ? 'Preparing…' : 'Prepare',
        icon: Sparkles,
        variant: href ? 'secondary' : 'ai',
        busy: prepare.running || prepare.starting,
        disabled: prepare.starting || prepare.running,
        onClick: () => void prepare.start(),
      })
    }
    if (beforeApplying) {
      actions.push({
        key: 'applied',
        label: 'I applied',
        short: 'I applied',
        icon: CheckCircle2,
        variant: 'secondary',
        disabled: busy,
        onClick: () => {
          setStepNext({ jobId: job.job_id, stage: 'applied' })
          void doMove('applied')
        },
      })
    }
    if (!closed) {
      actions.push({
        key: 'dismiss',
        label: beforeApplying ? 'Not for me' : 'Close job',
        short: beforeApplying ? 'Not for me' : 'Close',
        icon: XCircle,
        variant: 'ghost',
        disabled: busy,
        onClick: () => setDismissOpen(true),
      })
    }
  }

  const placeOf = (j: JobCard) => [j.company || 'Unknown company', j.location].filter(Boolean).join(' · ')
  const place = job ? placeOf(job) : ''
  const hasRightColumn = !!job && (!!description || showMaterials)

  const renderBody = (wide: boolean): ReactNode => {
    const twoColumns = wide && hasRightColumn
    let body: ReactNode = null
    if (!job) {
      body = (
        <div className="job-drawer-scroll">
          <div className="mx-auto min-w-0 max-w-[46rem] px-4 pb-10 md:px-6">
            <div className="flex items-center gap-2 py-8 text-body text-muted-foreground">
              <Loader2 className="size-4 animate-spin" /> Loading job…
            </div>
          </div>
        </div>
      )
    } else {
      const summary = (
        <DrawerSection first className="flex flex-col gap-4">
          <MatchCard
            job={job}
            onRated={(updated) => {
              setJob({ ...job, ...updated })
              onChanged()
            }}
          />
          {askCheckin ? (
            <Callout
              icon={MessageCircleQuestion}
              tone="--stage-in-progress"
              actions={checkinChoices(outcomeFields.checkin_offer_no_response).map((c) => (
                <Button key={c.answer} variant={c.variant} disabled={busy} onClick={() => void doCheckin(c.answer)}>
                  {c.label}
                </Button>
              ))}
            >
              Heard back from {job.company || 'them'}?
            </Callout>
          ) : null}
          {job.followup_due && !askCheckin ? (
            <Callout
              icon={BellRing}
              tone="--stage-in-progress"
              actions={
                <>
                  <Button size="sm" variant="secondary" disabled={busy} onClick={() => void doFollowUp('followed_up')}>
                    I followed up
                  </Button>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => void doFollowUp('no_response')}>
                    No response
                  </Button>
                </>
              }
            >
              {followUpLabel(job.applied_days_ago)}. No reply yet, so a short note can help.
            </Callout>
          ) : null}
          {appliedPrompt.asking ? (
            <Callout
              icon={CircleHelp}
              actions={
                <>
                  <Button
                    size="sm"
                    disabled={busy}
                    onClick={() => {
                      appliedPrompt.hide()
                      setStepNext({ jobId: job.job_id, stage: 'applied' })
                      void doMove('applied')
                    }}
                  >
                    Yes, I applied
                  </Button>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={appliedPrompt.hide}>
                    Not yet
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy}
                    onClick={() => {
                      appliedPrompt.hide()
                      setDismissOpen(true)
                    }}
                  >
                    Not for me
                  </Button>
                </>
              }
            >
              Did you apply?
            </Callout>
          ) : null}
          {dailyList && stepNext?.jobId === job.job_id && job.funnel_stage === stepNext.stage ? (
            dailyList.next ? (
              <Callout
                icon={ListChecks}
                actions={
                  onOpenJob ? (
                    <Button size="sm" onClick={() => onOpenJob(dailyList.next!.job_id)}>
                      Next on the list
                      <ArrowRight />
                    </Button>
                  ) : null
                }
              >
                {stepNext.stage === 'applied' ? 'Applied' : 'Skipped'}. Next: {dailyList.next.title || 'Untitled role'}
                {dailyList.next.company ? ` at ${dailyList.next.company}` : ''}.
              </Callout>
            ) : (
              <Callout icon={ListChecks}>That's the whole list done. Nice work.</Callout>
            )
          ) : null}
          {job.job_id ? <ApplyPlanCallout jobId={job.job_id} /> : null}
          {job.job_id ? (
            <JobQuestions
              jobId={job.job_id}
              onAnswered={() => {
                onChanged()
                reload()
              }}
            />
          ) : null}
          {beforeApplying && isLinkedInHref(href) ? (
            <EmployerLinkCallout
              job={job}
              onSaved={(updated) => {
                setJob({ ...job, ...updated })
                onChanged()
              }}
            />
          ) : null}
          {prepare.error && beforeApplying && !hasMaterials ? (
            <Callout icon={AlertCircle} tone="--destructive">
              {prepare.error}
            </Callout>
          ) : null}
          <DesktopActions actions={actions} />
        </DrawerSection>
      )
      const details = (
        <JobDetails
          job={job}
          stage={<StagePicker stage={job.funnel_stage} disabled={busy} onMove={requestMove} />}
        />
      )
      const applyWithClaude = beforeApplying ? <ApplyWithClaude job={job} /> : null
      const warmIntro = closed ? null : (
        <WarmIntro
          job={job}
          intro={connections?.warm_intro}
          messagedAt={outcomeFields.contact_messaged_at}
          onChanged={(updated) => {
            setJob({ ...job, ...updated })
            onChanged()
          }}
        />
      )
      const contactDetails = beforeApplying ? <ContactDetails jobKey={job.job_id} personal={personal} /> : null
      const savedAnswers = shouldShowSavedAnswers(job.funnel_stage) ? (
        <SavedAnswers jobKey={job.job_id} data={answers} />
      ) : null
      const descriptionSection = (first?: boolean) =>
        description ? (
          <DrawerSection first={first} title="Job description">
            <JobDescriptionPane text={description} foldable={!docked} />
          </DrawerSection>
        ) : null
      const materialsSections = (first?: boolean) =>
        showMaterials ? (
          <>
            <DrawerSection first={first} title="Resume">
              <JobResumeMaterials materials={materials} settings={base} jobKey={job.job_id} onTailored={materialsChanged} />
            </DrawerSection>
            <DrawerSection title="Cover letter">
              <JobCoverMaterials materials={materials} settings={base} jobKey={job.job_id} onTailored={materialsChanged} />
            </DrawerSection>
          </>
        ) : null
      const people = (
        <DrawerSection
          title={
            <span className="inline-flex items-center gap-2">
              <LinkedInLogo className="size-4 text-linkedin" />
              Who you know there
            </span>
          }
        >
          <ConnectionsPanel jobKey={job.job_id} connections={connections} onChanged={reload} />
        </DrawerSection>
      )
      const extras = (
        <>
          <JobNotes notes={notes} />
          <JobHistory job={job} />
        </>
      )

      body = twoColumns ? (
        <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          <div className="job-drawer-scroll border-r border-border">
            <div className="min-w-0 px-6 pb-10">
              {summary}
              {details}
              {applyWithClaude}
              {warmIntro}
              {contactDetails}
              {savedAnswers}
              {people}
              {extras}
            </div>
          </div>
          <div className="job-drawer-scroll">
            <div className="min-w-0 px-6 pb-10">
              {descriptionSection(true)}
              {materialsSections(!description)}
            </div>
          </div>
        </div>
      ) : (
        <div className="job-drawer-scroll">
          <div className="mx-auto min-w-0 max-w-[46rem] px-4 pb-10 md:px-6">
            {summary}
            {details}
            {applyWithClaude}
            {warmIntro}
            {contactDetails}
            {savedAnswers}
            {docked ? (
              <>
                {descriptionSection()}
                {materialsSections()}
              </>
            ) : (
              <>
                {materialsSections()}
                {descriptionSection()}
              </>
            )}
            {people}
            {extras}
          </div>
        </div>
      )
    }
    return body
  }

  const dismissDialog = (
    <DismissDialog
      open={dismissOpen}
      jobTitle={job?.title}
      fromStage={job?.funnel_stage}
      onCancel={() => setDismissOpen(false)}
      onConfirm={onDismiss}
    />
  )

  if (docked) {
    if (!jobKey) return null
    // While a newly picked job loads, its board card names it so the header never blanks.
    const shown = job ?? (preview?.job_id === jobKey ? preview : null)
    return (
      <JobSidePanel
        jobKey={jobKey}
        title={shown?.title || 'Loading…'}
        subtitle={shown ? placeOf(shown) : undefined}
        onClose={onClose}
        onOpenJob={onOpenJob}
        listLabel={listLabel}
        listNav={dailyList ? { prevId: dailyList.prev?.job_id ?? null, nextId: dailyList.next?.job_id ?? null } : null}
        dialogs={dismissDialog}
      >
        {renderBody}
      </JobSidePanel>
    )
  }

  const twoColumns = wideScreen && hasRightColumn

  return (
    <Sheet open={open} onOpenChange={(v) => !v && onClose()}>
      <SheetContent
        showClose={false}
        className={cn(
          'flex h-dvh min-h-0 flex-col gap-0 overflow-hidden bg-background p-0 sm:w-3/5 sm:max-w-[52rem] md:min-w-[36rem]',
          twoColumns && 'sm:w-[88vw] sm:max-w-[112rem]',
        )}
      >
        <SheetHeader className="sr-only">
          <SheetTitle>{job?.title || 'Job details'}</SheetTitle>
          <SheetDescription>{job?.company || 'Job details'}</SheetDescription>
        </SheetHeader>

        <header className="flex shrink-0 items-start gap-2 border-b border-border bg-background px-2 py-2 md:px-3 md:py-3">
          <Button type="button" size="icon" variant="ghost" onClick={onClose} aria-label="Back to board" className="shrink-0">
            <ArrowLeft />
          </Button>
          <div className="min-w-0 flex-1 py-1 md:py-0.5">
            <h2 className="line-clamp-2 text-heading text-foreground">{job?.title || 'Loading…'}</h2>
            {job ? <p className="mt-0.5 truncate text-caption text-muted-foreground">{place}</p> : null}
            {listLabel ? <p className="mt-0.5 text-caption tabular-nums text-muted-foreground">{listLabel}</p> : null}
          </div>
          {dailyList?.next && onOpenJob ? (
            <Button
              type="button"
              size="icon"
              variant="ghost"
              aria-label="Next on the list"
              title="Next on the list"
              onClick={() => onOpenJob(dailyList.next!.job_id)}
              className="shrink-0"
            >
              <ArrowRight />
            </Button>
          ) : null}
        </header>

        {renderBody(wideScreen)}

        {job ? <PhoneActionBar actions={actions} /> : null}
      </SheetContent>
      {dismissDialog}
    </Sheet>
  )
}
