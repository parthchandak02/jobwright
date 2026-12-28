# jobwright design rules

Read before any dashboard change. The UI skill ([frontend-tasteful](../.cursor/skills/frontend-tasteful/SKILL.md))
has the tokens and primitives; this file has the principles and what we learned. Add a dated line to
Lessons whenever a change teaches something (a correction from Parth always counts), and edit a rule
that stops holding instead of arguing with it further down.

Grounded in Don Norman's *The Design of Everyday Things*, Steve Krug's *Don't Make Me Think* and
progressive disclosure, the same principles Tandem and Wedding Looks follow (adopted here 8 Nov 2026).
jobwright keeps its own look (design v2, "calm & refined", system type); only the principles are shared.

## Who it's for

Job seekers who aren't technical, on a phone between other things and on a laptop when applying. Most
visits are one of three jobs: see what's new and decide (Review), act on one job (open it, prepare,
apply), or fix a setting. Every screen should make its one job obvious.

## Principles

1. **Show it, don't write it.** An icon, colour, position or number beats a sentence. Cards show the
   score as a number in its colour, pay as `$165k-190k`, materials as icons in the table.
2. **One obvious next step per screen.** One solid (primary) button: Review on the board, the stage's
   next step in a job, Interested in Review. Everything else is secondary, ghost or an icon.
3. **Short words.** Labels 1 to 3 words ("Good match?", "Why not?", "Where", "Visa"). Page and section
   titles are enough; no subtitle that restates the title.
4. **Help behind an ⓘ.** Explanations go in `help` (`PageHeader`, `SectionHeader`, `FormField`), which
   renders the ⓘ popover (`FieldHint`). Only what's needed to act stays on screen. What stays visible
   no matter what: anything about what gets sent or submitted for the person (Claude stops before
   Submit, a real WhatsApp message goes out), and confirm dialogs.
5. **One meaning per signal, everywhere.** Green / amber / grey = strong / partial / weak fit, and
   nothing else on a card is coloured except a real problem (red) or a follow-up. Stage colour is a
   dot, never a fill or stripe. A new colour or icon needs a key (the board's ⓘ is the score key).
6. **Feedback for every action.** Toast with Undo for moves and ratings, `SaveStatus` for autosave,
   progress in the button while a search runs. Never a silent button.
7. **Signifiers.** Tappable things look tappable; 44px targets on phones; nothing important only on
   hover or only by swipe (Review's swipe has buttons too).
8. **Nothing covers content.** No floating buttons over lists; toasts sit above the tab bar; phone
   headers carry the title, so nothing repeats it below.
9. **Honest data.** Never show a guess as fact: scores say how sure they are, empty facts are left
   out rather than filled with "Not mentioned", pay we can't read is shown as written.
10. **Progressive disclosure.** Long text folds (the match reason shows 3 lines, then More); rarely
    used controls go one level down (the stage is a menu, not six chips).

## Before shipping a screen change

- Screenshot phone (390) and wide (1440), light and dark, before and after (`readme_images.py`
  fixtures drive the dashboard with fake data). Look at them; don't trust a passing build.
- Ask: what can be removed? Could a sentence be an icon or go behind an ⓘ? Is there exactly one
  primary button? Does every colour mean the one thing it means everywhere else?
- `cd frontend && pnpm build && pnpm lint && pnpm test`.

## Lessons (newest first)

- 2026-12-28: Quick review's caught-up screen lists the jobs marked Interested in that session ("Moved to Prepare") and makes "Open to apply" the one primary action when any are still in Prepare, opening `/jobs/{id}?from=review` so Back returns to `/review` with applied or closed jobs updated inline.
- 2026-12-21: On a phone, Today's list opens a lane that still has jobs from that send. A saved lane with none of those jobs (often an empty Backlog after she moved them to Prepare) is skipped, so she is not staring at a blank board. If the saved lane still has list jobs, it stays.
- 2026-12-01: Apply with Claude inside the job drawer offers a secondary "Open posting" link next to "Open Claude" (reusing `listingHref` so `application_url` beats `url`, hidden when absent) so someone using Claude in Chrome can open both tabs from the same section without scrolling back to the top action bar.
- 2026-12-01: Quick review shows a quiet line, "Daily list: 2 of 5", under the queue count only when the job on screen is on the newest WhatsApp list from the last 7 days. Other backlog jobs leave the line out. The "1 of 40" count stays the whole review queue.
- 2026-12-01: The Today's list filter button in the board header keeps a short progress badge (`3 left` / `done`) visible on both phone and desktop even when the `Today's list` label hides on narrow screens, so Richa can see daily progress at a glance without opening a drawer.
- 2026-11-30: Logo is the folded page (Parth chose it from 7 options): a page with a turned top-right corner and a check, 2.25 stroke on a 32 grid, white on #3664be for app icons. One drawing everywhere: `BrandLogo.tsx`, `favicon.svg`, `favicon.ico`, the PNG icons (generated, not hand-edited). Look at icons at 512 px before shipping; a corner flaw invisible at 32 px showed on the home-screen size.
- 2026-11-30: A count in the header is the true number of jobs (the sum of each lane's total from the server), not the cards the page loaded. Backlog sends at most 300 cards, so counting loaded cards showed 300 for a lane of 900; a search or filter still counts the matches shown.
- 2026-11-29: Fewer pages. The Match quality and "Rate a few jobs" (calibration) pages, the board's "Rate 10 jobs" banner and the nav and tab bar entries are gone; Quick review is where ratings happen. Admin keeps only what running invited people needs: each person's login emails, WhatsApp chat, send time and search pause, add and remove, Access sync, system health, admins and alerts. Cutoff, list size, review first, weekly summary and follow-up days live in the person's own Settings (an admin opens it with Open profile); no AI cost panel, no run or test buttons.
- 2026-11-29: The `in_progress` lane reads "Interviewing" everywhere a person sees it (the stored key stays). An Applied job 7+ days old asks "Heard back from <Company>?" right under the match card with big buttons (Interview is the one primary; They said no, Nothing yet, and No response from day 21), and hides the follow-up callout while it shows, so there is one question at a time. "Warm intro" shows only when there is a real contact at the same employer (the loose company match from the connect stage is not good enough to put a name in front of her) and never nags without a connections file: name, relation, LinkedIn, a 3-line message with Copy, and a quiet "Messaged" tap with Undo.
- 2026-11-29: Four quick wins for non-technical users. Review and its badge count only unrated jobs scored 7 or more (the daily-list floor); unscored jobs never count, so a real board no longer reads "Review 9,919", and the Strong only / All switch is gone. The WhatsApp link (`?list=today`) always shows the newest list; one older than a week is titled "List from Nov 12" instead of falling back to every job, and `?view=list` opens the card list on desktop too (cards in columns). In the job panel Open posting is the one primary button from the start (Prepare is secondary; "Did you apply?" still takes over), and the phone action bar colours only that one. On phones the Settings sections and the board's stage strip are one dropdown showing the current choice; desktop keeps tabs and the sidebar. No dashes in UI text ("scored 5 or 6", "Title A to Z").
- 2026-11-26: "Next on the list" shows after any finish on a daily list job, not only the post-tab prompt: the I applied button says "Applied. Next: ..." and Not for me says "Skipped. Next: ..."; Undo or opening another job hides it.
- 2026-11-25: Open questions her Claude asked about a job show in that job's drawer, right under the match card, with the same controls as Settings (two or three choices as buttons, more as a list, none as a text box); a saved answer disappears with a toast and the drawer reloads so Your answers shows it.
- 2026-11-22: When any required common answer in education, eligibility, experience or pay_start is missing, "Your answers" still renders (folded by default) and shows one quiet "Not saved yet: ..." line with an Add in Settings link; contact, diversity and other keys stay omitted.
- 2026-11-22: Tailored resume and cover letter offer one solid "Download PDF" (made on demand, named for her) with a secondary "Word" beside it; when the PDF cannot be made, say "PDF not available, download Word instead" inline and in a toast, and keep Word.
- 2026-11-22: Saved application answers in the job drawer stay folded under "Your answers" only for jobs before Applied, show only education, eligibility, experience and pay_start under API section titles, leave out contact and diversity, and are read-only with a Change in Settings link.
- 2026-11-20: After Open posting on a Backlog / Prepare job, coming back to the tab after 30s or more
  asks "Did you apply?" inline in the job panel (Yes, I applied / Not yet / Not for me), once per
  visit. While it shows, Yes is the one primary button and Open posting drops to secondary.
- 2026-11-20: Contact details in the job drawer stay folded under "Your details" only for jobs before Applied, render only an explicit safe allowlist (never passwords or unknown keys), and use compact per-row icon Copy buttons (with Check + toast) instead of repeated Copy pills.
- 2026-11-20: When Open posting only reaches LinkedIn (apply is blocked there), the job panel shows a
  neutral callout with one paste field + Save for the employer's apply link; it goes away once saved.
  No colour: it is a next step, not a problem. The API refuses LinkedIn links for this field.
- 2026-11-17: Opening today's daily-list job (WhatsApp notified today) with no materials starts
  Prepare by itself once per day. Other opens keep the Prepare button. Derive auto-start only after
  the loaded job id matches the drawer key and materials have settled, or a board switch can tailor
  the wrong card.
- 2026-11-16: Job materials toolbar needs one-tap Copy text for tailored resume/cover. Strip Markdown
  to plain text before the clipboard (ATS paste fields); fall back to a hidden textarea + execCommand
  when Clipboard API is missing. Mirror the Claude tab Copied + toast pattern; disable when empty.
- 2026-11-15: Cook polish pass: sticky lane and board chrome use a shared hairline + `shadow-e1` (and light blur on md+), selected cards get a primary wash, weak scores tint with `--tone-neutral`, empty lanes soften, docked job panel and `board-beside-panel` add depth without new colours.
- 2026-11-12: ⌘F / Ctrl+F opens a global search (jobs incl. closed, pages, settings tabs) instead of the
  browser's find; pressing it again hands over to the browser. Single-letter matches are not highlighted
  (they marked half of every row).
- 2026-11-09: Lane headers must stay visible while a lane scrolls (Parth). A sticky header only sticks to
  its nearest scroll container, and the board row's own `overflow-x-auto` swallowed it. On desktop the
  page (`main`) now scrolls both ways and the headers are `sticky` with a background.
- 2026-11-08: Parth said the site still read as a wall of text. Measure it: count visible words per
  screen on a phone before and after (About you went 468 → 138, Claude 305 → 215). Application
  details became short names ("Need visa sponsorship"; the full form wording sits behind ⓘ only
  when there's a hint), Yes / No questions became one row each with the answer on the right, an
  amber dot replaced nine "Needed" badges (the section title counts them), where an answer came
  from is an icon, and empty optional fields wait behind "More (5)". A cleanup isn't done until the
  live site shows it: say clearly when changes are only on a branch.
- 2026-11-08: Applied Tandem's principles across the dashboard. Board header: Review is the one
  primary button; Auto Search, WhatsApp and Add job became icons with tooltips. Cards lost the
  repeated per-card link icon (the job panel has Open posting), the "Strong" word (colour + key
  carry it) and "Resume + letter" outside Prepare (it only matters before applying). The job panel's
  six stage chips became one Stage menu inside Details, and empty rows ("Sponsorship: Not
  mentioned") are left out. Page and section explanations moved behind ⓘ; removing a description
  must not leave an empty gap on phones (`PageHeader` drops its top padding then).
- 2026-11-08: Card style B (Parth's pick): no stage stripe on cards; the lane header carries the
  stage, and the score is the only colour on a card.
- 2026-11-08: Repeated per-row buttons are a smell (from Wedding Looks): a list of prompts gets icon
  Copy buttons, not a column of "Copy" pills.
- 2026-11-22: A job opened from a recent daily list (same WhatsApp send, last 7 days) shows "2 of 5
  on today's list" under its title, and Next (J, or the arrow in the phone header) steps to the next
  open job on that list. After "Yes, I applied" one primary "Next on the list" button keeps her
  moving; a quiet line says when the whole list is done. No job ever moves on its own.
