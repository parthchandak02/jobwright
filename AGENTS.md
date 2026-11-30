# Agent guide (jobwright)

Entry point for **Cursor, Claude Code, Hermes, and cron wrappers**. Read this first; load linked docs only for your task (progressive disclosure).

**Humans:** [README.md](README.md). **Hermes skill install:** [docs/agents/install-hermes-skill.md](docs/agents/install-hermes-skill.md).

---

## What this is

**Product model:** jobwright is a daily career advisor for **any number of invited users**. Each user supplies a base resume, profile, search criteria and match criteria. The pipeline discovers jobs, scores fit with an LLM (scoring v2), tailors resume + cover letter per strong match (from base materials only), exports DOCX, and ranks LinkedIn connections per job. The web dashboard is the primary surface: every job is a card with tailored materials, connections, a match explanation, one-tap rating, and a gated apply button. Once per day the pipeline sends ONE WhatsApp message listing newly ready jobs, each with a deep link into the dashboard. The user reviews and applies from the dashboard; optional browser apply is gated and never runs from cron. LinkedIn jobs appear as cards; only auto-apply is blocked (`apply_blocked` in `sites.yaml`).

**Multi-user model (v0.6, [ADR-005](docs/adr/ADR-005-multi-user-auth-and-request-context.md)):** profiles live in `users/users.yaml` + `users/<id>/`. Each profile lists the Cloudflare Access login `emails` that may open it; a top-level `admins` list (plus `JOBWRIGHT_ADMIN_EMAILS`) may open, switch to, create and edit any profile; `ops_target` is where operator alerts go. A login with no profile lands on `/welcome`: six steps (About you → Resume upload with an LLM draft of profile, searches and match criteria → Your search → How we judge fit → Daily list (admins pick the chat; everyone else sees the connected chat read-only) + send time → Cover letters), then a review; "Find my first jobs" starts the first search and opens an optional **Rate a few jobs** step (`/welcome/rate`). Required steps are resume, profile and searches; a chat is not required. WhatsApp chats are admin-managed: only admins can list chats (`GET /api/whatsapp/chats`, 403 otherwise) or change a profile's `whatsapp_target` (`PUT /api/profile`, admin `PATCH`); everyone else sees their connected chat read-only (`whatsapp_chat_name` on `GET /api/profile`) and `POST /api/whatsapp/test` only reaches their own chat. A brief cron is only created once setup is done (resume + profile present): by the Daily list save, an admin edit, or the hourly watchdog, which installs it for any set-up profile with a chat but no cron (e.g. someone who left before the Daily list step). When the brief cron is created, `welcome.py` sends a one-time welcome to that chat and a heads-up to `ops_target` (marker `users/<id>/logs/welcome_sent.json`; skipped under `JOBWRIGHT_HERMES_DRY_RUN`). The API binds the active profile per request (`config.user_context`, a ContextVar), so concurrent users never share paths. The Cloudflare Access allow policy `jobwright users` is kept equal to every profile email plus admins (`jobwright access sync`, Admin page card, and automatically after email/admin/profile changes when `CLOUDFLARE_API_TOKEN` is set; other policies are never touched).

**Auth:** `JOBWRIGHT_AUTH_MODE=cloudflare` (production pm2) verifies the `Cf-Access-Jwt-Assertion` header (or `CF_Authorization` cookie) against the team JWKS at `https://$JOBWRIGHT_CF_TEAM_DOMAIN/cdn-cgi/access/certs`, audience `JOBWRIGHT_CF_AUD`. `dev` (local, `restart.sh --tmux`) trusts the caller as `JOBWRIGHT_DEV_EMAIL`; without it only a loopback client (127.0.0.1 / ::1, no non-loopback `X-Forwarded-For`) is an anonymous admin. It refuses requests carrying Cloudflare edge headers. Default: `cloudflare` when `JOBWRIGHT_CF_TEAM_DOMAIN` is set, else `dev`.

**Pipeline:** discover → enrich → score → portfolio → tailor → cover → **docx** → **connect**, then `jobwright notify`. CLI also has a **pdf** stage (`run pdf` / `run all`); the daily brief and Auto Search skip it. `jobwright run` with no stages runs the default brief list (honors `human_gate`); explicit stage lists run verbatim. **Search pause** (`search_enabled: false` per user, "Keep looking for new jobs" in Settings → Daily list, board banner with Resume, Admin toggle, `jobwright users set <id> --pause-search|--search`): the default run does nothing, notify sends only due follow-ups (once per new set, `logs/followup_notice.json`), brief-report says paused and the watchdog skips the profile; explicit stages and dashboard Send now still work. Runs hold a per-user `flock` (`<user dir>/.pipeline.lock`) so cron, dashboard and CLI never overlap, and write `logs/last_run.json`. Discovery computes a cross-board `dedupe_key` (company | title | place); pruned or duplicate jobs are **tombstoned** (`job_tombstones`) so they never come back. After `score`, duplicate open cards already on the board (same key, or same company + title with a near-identical description, i.e. multi-location postings) are closed with outcome `duplicate` (`duplicate_of` = keeper job_id; rows and labels kept; applied/offer or hand-added cards are only reported); `jobwright dedupe` previews, `--apply` writes. **Backlog expiry** (start of `score`, `discovery/expiry.py`): Backlog jobs discovered 21+ days ago that the person never touched (no rating or label, no notes, never moved by a human, not hand-added, never applied, no apply pick or connector claim, not shown in a list within 21 days) close with outcome `expired` (actor `system`, `close_reason`, stage_history written, no tombstone, so moving a card back to Backlog restores it; not a training label); the score stage detail has `expired: {closed, days}`; `jobwright --user <id> expire` previews, `--apply` writes. **Scoring cap:** one run scores at most `JOBWRIGHT_SCORE_MAX_PER_RUN` (default 1000) unscored rows, newest discovered first; the rest wait (score detail `deferred`, brief-report "deferred N"). **File modes:** every per-user file the brief reads (`profile.json`, `searches.yaml`, the resume, `users.yaml`) is written through `config.write_text_atomic` (temp file + rename, mode 0660; the directory stays private via `secure_dir`). Never chmod such a file 0600: on the VPS that zeroes the ACL mask and the brief (user `hermes`) cannot read what the API (user `apps`) wrote. An unreadable or invalid `profile.json` raises `config.ProfileUnreadableError` (path + OS error); only a missing file falls back to defaults. **Human gate** (`human_gate` per user): default stages stop before materials (`discover enrich score portfolio connect`); notify sends a review-first list: the best `brief_top_n` (default 5, one default in `users.py`; 0 = all) fresh, unnotified jobs scoring 7+ (`notify.NOTIFY_FLOOR`; the per-profile `notify_threshold` no longer gates the list), by score then applied-similarity; with nothing to list, a healthy scheduled run sends one short quiet-day line ("No strong new matches today. I looked at N new posts; best was a 6. Next list tomorrow.") at most once a day (`logs/quiet_day_sent.json`, under the notify lock, never after a list went out today, never when the brief's pipeline failed, honours `JOBWRIGHT_HERMES_DRY_RUN`); materials are generated on demand (dashboard Auto Tailor, or `jobwright run tailor cover docx`).

**Scoring v2 ([ADR-006](docs/adr/ADR-006-scoring-v2-labels-and-evals.md)):** one structured-output call per job (`scoring/matcher.py`) returns dealbreakers / concerns / location_ok / seniority / fit / confidence / reasoning, judged against the user's **match criteria** (`profile.json` `match_criteria`; derived from `job_preferences` when absent) and the 12 most similar **labeled past decisions** (TF-IDF, at least 4 positives). Gates are applied in code: hard dealbreaker or bad location caps at 3, salary below floor at 4, unknown location at 6. Default model `accounts/fireworks/models/glm-5p3-flash` with `reasoning_effort=low` (`JOBWRIGHT_REASONING_T1`), `JOBWRIGHT_SCORE_WORKERS` concurrent calls (default 16; a shared limiter halves the calls in flight on a 429 and slowly recovers). Scoring calls retry 429/5xx up to `JOBWRIGHT_LLM_STRUCTURED_ATTEMPTS` (6) with jittered backoff honoring Retry-After (max 60s); only 2xx responses reach the usage ledger; 401/402/403 stop the stage. The score stage detail reports `retries` / `rate_limited` / `workers_min`, and brief-report prints "N rate-limit retries". Optional Jev prefilter (`jev_hybrid` in the user config; `on` = reject-only, never accepts). Escalation to a stronger model is opt-in (`LLM_ESCALATION_MODEL`, off). Every machine score goes to `score_history`, token use to `llm_usage` (ledger keyed by active profile and tagged by `llm_purpose`; flushed after every pipeline stage, at CLI exit, after evals and by API handlers that call the LLM in-process). `JOBWRIGHT_SCORER=v1` restores the legacy single-number scorer (the only path that still reads `SCORE_BATCH_SIZE`). Social-impact title caps/pruning are opt-in per user (`searches.yaml` `scoring: {mission_guard: true}`).

**Labels and evals:** human ratings are append-only in `score_labels` (with a job snapshot, so they survive pruning); `jobs.user_fit_score` mirrors the latest. Dashboard ratings (thumbs + reason chips) and "Not for me" dismissals with reasons both append labels and become retrieved examples on the next scoring run. `jobwright eval` replays the scorer on the labeled set and reports precision/recall at 6/7/8 versus stored production scores (report JSON in the user's `logs/`); run it before changing prompts, models or criteria logic.

**Hermes broker (`hermes_broker.py`):** when the Kanban API runs as a different OS user than Hermes (production: apps vs hermes), set `JOBWRIGHT_HERMES_BROKER=/run/jobwright-hermes.sock` so WhatsApp send, chat listing, bridge status, and Hermes cron/channel helpers decorated with `@brokered` forward over a unix socket to `python -m jobwright.hermes_broker serve` (systemd socket activation as user `hermes`). Without that env var (local CLI, brief cron, `restart.sh --tmux`) the same functions run in-process. Ops stay allowlisted (`OPS`) with argument validators; `JOBWRIGHT_HERMES_DRY_RUN` still no-ops sends and cron writes. How to test: `pytest tests/test_hermes_broker.py -q`. Detail: [src/jobwright/AGENTS.md](src/jobwright/AGENTS.md), [dashboard-hosting.md](docs/agents/dashboard-hosting.md#hermes-broker-production).

**Ops ([ADR-007](docs/adr/ADR-007-ops-alerts-backups-internal-disk.md)):** `run_daily_brief.sh` writes `brief_started at=<utc>`, runs `jobwright preflight --fix` (installs the Playwright Chromium the package needs; on failure the script exits 2 after the report), the pipeline (status `pipeline_rc=N`, or `pipeline_locked` when `jobwright run` exits 75 because another run holds the lock), `notify` (writes `notify_sent N` / `notify_sent 0 (quiet-day note)` / `notify_skipped <reason>` / `notify_failed <ExceptionType: message>` for any exception / `notify_uncertain <timeout>`), and always ends with `jobwright ops brief-report`, which writes `logs/ops_health.json` for the dashboard banner and alerts `ops_target` **on change, not every day** (`logs/ops_alert_state.json`: last status, first_failed_at, last_alerted_at, consecutive days, warning signature): OK to WARN/FAIL, WARN to FAIL, FAIL to WARN, and back to OK as a short "recovered" note; while still FAIL only on day 3, day 7, then weekly ("Still broken, day N:"); the same WARN as last time is not re-sent; a same-day rerun alerts only on a level change; an undelivered alert is retried next report (state saved only after delivery); `--force` always sends. Every alert is headed by the first real error line. The report prints "Last list or note sent: N days ago" (newest `whatsapp_notified_at` / shown `brief_items` / quiet-day note) and fails when nothing went out for 2+ days while the search is on; it omits "N fresh jobs scored 7+" when score failed or scored 0. Preflight blocks when `profile.json`, `searches.yaml` or the resume exist but cannot be read by the current user (`inputs_readable`, names the path). The report fails on a nonzero `pipeline_rc`, a timeout, or a `logs/last_run.json` that is not this run's (started before the brief, or a dashboard run: "no fresh run summary"), warns on a locked run (names the lock holder), 0 scored jobs, and per-source discovery problems (`discover.detail.sources`: `{new, errors, rate_limited, status}` per JobSpy / LinkedIn / Workday / impact board / smart extract; 0 new with errors, rate-limited, or `partial`), and lists one `sources:` line. Preflight + pipeline have a hard deadline `JOBWRIGHT_BRIEF_TIMEOUT` (default 3h; the step's process group is killed, status `timeout ...`), notify has `JOBWRIGHT_NOTIFY_TIMEOUT` (300s); enrich has a soft budget `JOBWRIGHT_STAGE_BUDGET_ENRICH` (45 min; `stage_budget.py`, any stage via `JOBWRIGHT_STAGE_BUDGET_<STAGE>`). Notify claims rows atomically (`UPDATE ... RETURNING`) under a per-profile non-blocking `.notify.lock`, so nothing is sent twice; a hermes timeout keeps the claim (`logs/notify_uncertain.json`, never resent automatically; `jobwright --user <id> ops release-uncertain` after checking the chat). When `hermes send` cannot deliver an alert, `JOBWRIGHT_OPS_FALLBACK` channels are used (`macos` = Notification Center, default on macOS; an ntfy topic URL; `off`). Hermes crons (all `--no-agent`, `--deliver local`): `jobwright-brief-<user>`, `jobwright-ops-watchdog` (hourly at :30: first installs missing brief crons for set-up profiles, then alerts on a brief not started 30 min after its time (or still running from before, from `BRIEF_PID`), timed out, or unfinished 120 min after it started; honours the schedule's day-of-week; profiles still in setup are skipped, but a set-up check that fails (e.g. PermissionError on `profile.json`) alerts "cannot read profile for <id>: <error>" (key `profile_unreadable`); one alert per problem per day, `logs/watchdog_alerts.json`; then re-runs notify for a profile whose brief ended `notify_failed` (or never notified) once hermes + the bridge are healthy, at most `JOBWRIGHT_NOTIFY_RETRIES`=3 per day, `logs/notify_retries.json` + `notify_retry N/M` status lines), `jobwright-backup` (02:30, `jobwright ops backup` to `JOBWRIGHT_BACKUP_DIR`: integrity-checked DB copies, no setgid bits in snapshots (Hermes' sandbox refuses them; restore re-adds them under a setgid parent), skips `*.bak` / `*-wal` / `smoke*.db` clutter, no pruning after a snapshot with errors, any crash such as an unmounted SSD alerts; also deletes `BRIEF_STATUS_*` / `BRIEF_PID_*` / `logs/brief_*.log` older than 30 days; restore with `jobwright ops restore --snapshot latest --user <id> [--to DIR] [--force]`), `jobwright-weekly-summary` (Sunday 18:00, `jobwright summary` for every profile; per-user opt-out `weekly_summary` in `users.yaml`), `jobwright-weekly-eval` (Sunday 17:00, `jobwright ops weekly-eval`: accuracy check for profiles with 20+ ratings). Cron scripts log to `logs/cron_<name>.log`. Recommended deployment: a checkout on the internal disk (e.g. `/Users/parthchandak/apps/jobwright`) with pm2 running uvicorn without `--reload`; the external SSD only holds backups.

**Claude connector ([ADR-009](docs/adr/ADR-009-users-own-claude-applies.md), [claude-connector.md](docs/agents/claude-connector.md)):** people use jobwright, including applying, from their own Claude (claude.ai / Desktop / mobile, Claude in Chrome in their own browser), so jobwright spends no model tokens on it. Remote MCP server at `/mcp` inside the FastAPI app (`connector/`; `mcp` 2.x SDK as the `connector` extra; streamable HTTP, stateless, JSON responses; `JOBWRIGHT_CONNECTOR=off` disables). OAuth 2.1 (`connector/oauth.py`): discovery metadata, dynamic registration (Claude callbacks or loopback only), S256 PKCE, consent page `/oauth/authorize` behind Cloudflare Access using the dashboard identity (login email → profiles listing it; picker; admins get no wider access), scopes `jobs:read` / `jobs:write` / `apply`, hashed tokens in `<users root>/connector.sqlite`, refresh rotation with reuse detection, `/oauth/revoke`, access ends when the email leaves the profile; Settings → **Claude** starts with an **Auto-apply** card (switch = `apply_via` connector/off; "Send without asking me" = `apply_enabled`, each person's own choice since 2026-11-09, confirm dialog; `PUT /api/connector/settings`), a one-time "New: your Claude can apply for you" popup on the board for profiles without it (localStorage per profile), and `record_submission(needs_human)` posts one WhatsApp hand-off (`hitl.notify_handoff`, skipped when `ask_person` just posted) and flags the card "Needs you" (`needs_you` on board rows). Then a guided setup (connect, answers, Claude in Chrome, daily scheduled task with the pick / skip / apply times from `daily_pick`, "Things to ask") and lists and disconnects clients (`/api/connector`; `hermes_cron.apply_pick_schedule` reads `jobwright_apply_pick_<user>.sh` + Hermes `cron/jobs.json`). Reached from "Use with Claude" in the nav and a dismissable board card until a Claude is connected. Tools run inside `config.user_context` for the token's profile only. Applying: `start_application` runs the apply gates and claims the job (2 h; `submissions` outcome `claimed`, `jobs.apply_status = in_progress`, a pick becomes `claimed`), `record_submission` stores fields / confirmation / screenshot and moves to Applied only with verified confirmation evidence (else `unverified`). Attestations only from the answer bank (`save_profile_facts` / `set_answers` need `person_confirmed`). The packet carries `next_steps`, an `answer_policy` (saved answers only / from the resume truthfully / open writing) and resume + cover letter files (PDF first, named "<Name> - Resume.pdf") each with a `browser_upload` JavaScript snippet that Claude in Chrome runs in the application page (`/mcp/files/<token>` sends `Access-Control-Allow-Origin: *`, 15 min, 5 uses); a base resume with only Markdown gets `resume/base_rendered.pdf`. `ask_person` records questions only the person can answer (`pending_inputs`, migration 6 `meta_json` / `asked_by`; one WhatsApp message) and the person answers in Settings → Applications ("Questions from your Claude"), saved as a custom answer plus the standard key when it maps; `set_application_url` saves the employer's own link for LinkedIn-only jobs (never LinkedIn) and can correct a wrong title / company; for a LinkedIn-only job the packet first tries `enrichment.apply_url.resolve_one` on the spot. Files attach through a popup relay (`/mcp/files/<token>/relay`, postMessage) when a site's CSP blocks fetch. Saved answers carry `structured` values (salary number/min/max, start date ISO, experience numbers); `match_option` knows equivalent EEO wordings; `privacy_consent` (attestation) and `years_experience` / `years_leadership` / `years_managing` / `largest_team` are standard keys. `save_profile_facts` records facts (standard key first, else a deduped "other question"; job-specific answers refused; `source` resume / told_claude; attestations only with `person_confirmed`). Each answer stores its `source` (resume / told_claude / settings…) and `previous` for Undo (`POST /api/answers/undo`); contact answers are stored only in `profile.json` `personal`. `apply_via` per profile (`connector` default | `server` | `off`): the server runner refuses live runs unless `server`. Public at the edge (Access **Bypass**, owner sets it): `/mcp*`, `/.well-known/oauth-*`, `/oauth/register`, `/oauth/token`, `/oauth/revoke`; `/oauth/authorize` stays behind Access.

**Kanban dashboard:** FastAPI + React at `jobwright.parthchandak.info` (local `:8002`). Lanes `backlog → prepare → applied → in_progress → offer → closed`; agent auto-advances to prepare; human owns Applied+. Pages: board (`?list=today` = "Today's list": only jobs from the newest WhatsApp send within 7 days, a header toggle while one exists; the WhatsApp message links `/?view=list&list=today`), `/jobs/:jobId` (deep link; phone/tablet drawer, desktop 1280px+ resizable side panel beside the board or table), `/profile` ("Settings": Search, Match rules, Documents, Daily list, About you, Applications, Claude), `/review` (Quick review: unrated Backlog jobs one at a time, best score first; Interested = rate 8 + move to Prepare, Not for me = rate 2 + close `not_interested` with optional reason chips, Skip, Undo; keys and swipe; no own endpoint, reads `/api/board`), `/quality` (Match quality: plain-language accuracy, one-tap "Use N+" cutoff; eval/rescore and AI usage admin-only), `/admin` (admins only), `/welcome`. **Global search:** ⌘F / Ctrl+F anywhere opens a search dialog (`GlobalSearch.tsx`) over pages, settings tabs and every job, closed ones included (`GET /api/search?q=`: every word must appear in title, company, location, notes, close reason or description; ranked title > company > rest, open before closed; description-only hits carry a snippet); pressing it again closes it so the browser's own find opens. Phones (< 768px) get a bottom tab bar (Jobs, Review, Quality, Admin for admins, Settings) and a one-lane board with a stage strip. **Version and updates:** `GET /api/version` (no login, no secrets: `build_id` / short sha / `built_at` of the built frontend from `frontend/dist/version.json`, written by the Vite build, plus `deployed_at` = API start and "What's new" = recent user-facing commit subjects from git at startup; without git, `JOBWRIGHT_BUILD_SHA` / `JOBWRIGHT_BUILD_AT`). `index.html` and other unhashed files are served `no-cache`, `assets/*` `immutable`. Open tabs poll it and offer a Refresh toast after `dashboard_deploy.sh`; Settings shows "Version abc1234 · updated …". UI follows design v2 ("calm & refined"); build from the primitives in [.cursor/skills/frontend-tasteful](.cursor/skills/frontend-tasteful/SKILL.md) (WP1–WP6 shipped). See [dashboard-hosting.md](docs/agents/dashboard-hosting.md) and [ADR-004](docs/adr/ADR-004-kanban-funnel-stage.md).

**Human-readable overview:** [README.md#the-daily-brief-how-it-works-with-hermes](README.md#the-daily-brief-how-it-works-with-hermes).

Version: `pyproject.toml` / `jobwright --version`.

---

## Always do

- Put `--user` **before** subcommands: `jobwright --user <id> status`
- Resolve WhatsApp sender before profile commands: `scripts/resolve_user_from_whatsapp.sh`
- Export `JOBWRIGHT_HERMES_DRY_RUN=1` in any sandbox, worktree or test run that could touch Hermes (cron create/edit and `hermes send` become log lines). `restart.sh --tmux` sets it by default.
- Run `jobwright --user <id> eval` before and after any scoring prompt/model/criteria change; report the precision/recall delta
- Run quality gate before commit: `pytest tests/ -v` and `ruff check src/`
- New dependency versions must be at least 7 days old (`exclude-newer = "7 days"` in `pyproject.toml` `[tool.uv]`); for a security fix that needs a newer release, add that package to `exclude-newer-package` with a later date and pin the exact version
- Sync [AGENTS.md](AGENTS.md) before commit/push if you changed CLI, stages, paths, scripts, or safety gates (see [.cursor/rules/agents-doc-sync.mdc](.cursor/rules/agents-doc-sync.mdc))
- Hermes ops: set `JOBWRIGHT_REPO` to your clone; install thin skill via `./scripts/install_skills.sh` ([docs/agents/install-hermes-skill.md](docs/agents/install-hermes-skill.md))

## Ask first

- Live apply (`jobwright apply --live`, `apply due`, `apply auto` in `apply_mode: auto`)
- `jobwright users set <id> --apply` (enables automatic / live apply for that profile)
- Installing any cron that runs `apply pick` / `apply due` (none is installed by code; [auto-apply.md](docs/agents/auto-apply.md))
- Deleting user data (`users remove --delete-data`, Admin page delete)
- Changing `admins`, a profile's `emails`, or `ops_target`
- `jobwright access sync --yes` (rewrites who can log in through Cloudflare Access)
- Any Cloudflare Access / tunnel change, including the connector's Bypass app (owner applies it by hand; docs only)
- `jobwright users set <id> --apply-via server` (hands a profile to the server-side runner)
- `jobwright rescore` on a real profile (replaces current scores; history is kept)
- Multi-file refactors outside the task scope
- Committing or pushing (only when user asks)

## Never do

- Commit personal data (names, emails, phones, WhatsApp ids, resumes) — the repo is public; see Public repository below.
- Auto-apply from cron unless the owner asked for that schedule (see [auto-apply.md](docs/agents/auto-apply.md))
- LinkedIn job apply (blocked in code by the apply URL host)
- Solve CAPTCHAs, use a CAPTCHA service, read anyone's email, or put a password in a prompt
- Answer an attestation (work authorization, sponsorship, criminal / background, EEO, age, certify, salary, start date, relocation, worked here before) from anything but the person's saved answers
- Send test WhatsApp messages to a real user's group (e.g. richa's). Test sends go only to a chat the owner picks, or run with `JOBWRIGHT_HERMES_DRY_RUN=1`
- Finish setup (`PUT /api/profile`, admin `PATCH`) for a real profile outside dry run just to try it: the welcome message is real and one-time (delete `users/<id>/logs/welcome_sent.json` only if the owner asks for a resend)
- Run `jobwright_smoke.sh` or a brief for a real profile from a sandbox without `JOBWRIGHT_HERMES_DRY_RUN=1` (it sends the real WhatsApp list)
- Run prod uvicorn with `--reload`, or point prod pm2 at a working tree agents edit
- Use `gpt-oss*` models (banned by the owner)
- Commit `.env`, `users/`, `~/.jobwright/`, or secrets

---

## Public repository: personal data

`github.com/parthchandak02/jobwright` is public. Everything committed is world-readable, including history.

- **Never commit** real people's names, emails, phone numbers, LinkedIn URLs, resumes or letters, schools/employers tied to a person, WhatsApp chat ids (`…@g.us`, `…@lid`, `…@s.whatsapp.net`), Cloudflare account/app ids, or anything from `users/` or `.env`. The registry (`users/users.yaml`) and profiles stay local.
- **Use placeholders** in docs, tests and fixtures: `user1@example.com`, `Example Person`, `Alex Rivera`, fake chat ids `120363999999999901@g.us`, `14155550100@s.whatsapp.net`, fake jobs at `example.com`. README images come only from `scripts/readme_images.py` fake fixtures.
- **Guards:** `scripts/check_private_data.py` blocks real-looking emails and WhatsApp ids plus every value in the local registry. It runs as the pre-commit and pre-push hook (install once per clone: `bash scripts/install_git_hooks.sh`; keeps git-secrets), in CI (`.github/workflows/privacy.yml`), and in `tests/test_privacy_guard.py`. Never bypass with `--no-verify`; reword instead.
- **If something leaks:** stop pushing, rewrite history with `git filter-repo --replace-text` on a fresh mirror (back up with `git bundle` first), force-push all branches, reset local checkouts, and ask GitHub Support to purge pull-request refs and cached views.

## Commands

```bash
# Setup
pip install -e ".[dev,web]"        # or run everything via: uv run --extra dev --extra web ...
.venv/bin/playwright install chromium   # enrich + apply; `jobwright preflight --fix` does this

# Health
jobwright doctor
jobwright --user <id> preflight [--fix] [--json]   # exit 1 on a blocking failure
pytest tests/ -v
ruff check src/
bash scripts/validate_pipeline.sh
(cd frontend && pnpm build && pnpm lint && pnpm test)   # ESLint flat config + Vitest; CI: .github/workflows/ci.yml

# Daily Brief pipeline (multi-profile)
jobwright --user <id> run -w 4 --min-score 7          # default brief stages (honors human_gate)
DISCOVER_MODE=full jobwright --user <id> run discover enrich score portfolio tailor cover docx connect -w 4
jobwright --user <id> notify [--dry-run]              # ONE WhatsApp list; --dry-run previews only
jobwright --user <id> briefstats --days 14            # per-brief precision proxy
jobwright --user <id> dedupe [--apply]                # duplicate open cards (preview by default)
jobwright --user <id> expire [--apply]                # close untouched Backlog jobs older than 21 days (preview by default)
jobwright [--user <id>] summary [--dry-run] [--days 7] [--force]   # weekly WhatsApp recap (all profiles without --user)

# Scoring v2: criteria, labels, evals
jobwright --user <id> criteria show
jobwright --user <id> criteria suggest [--save]      # draft from resume + ratings
jobwright --user <id> labels list --limit 30
jobwright --user <id> labels export /tmp/labels.jsonl
jobwright --user <id> eval [--limit 60] [--examples 12] [--escalation-model <m>]
jobwright --user <id> rescore --scope active|labeled|all|since:<days> [--dry-run]

# Ops
jobwright --user <id> ops brief-report [--status-file F] [--force]
jobwright ops watchdog [--grace 120] [--no-retry-notify]
jobwright ops set-target 'whatsapp:<jid>'            # '' clears
jobwright ops backup [--dest DIR] [--keep 14] [--cleanup-days 30]
jobwright ops restore --snapshot <name|latest> --user <id> [--to DIR] [--force] [--dest DIR]   # separate dir by default; --force moves a live dir aside
jobwright --user <id> ops release-uncertain       # after a timed-out send that never arrived: unmark those jobs
jobwright ops install-crons [--backup-dest DIR]   # upsert every jobwright Hermes cron (briefs, watchdog, backup, weekly summary); skips briefs for profiles that haven't finished setup (resume + profile)
jobwright access status                           # Cloudflare Access allowlist diff vs users.yaml
jobwright access sync [--yes]                     # dry-run unless --yes; writes only policy "jobwright users"
jobwright hermes channels [--apply] [--prune] [--config PATH]   # per-profile WhatsApp group prompts in ~/.hermes/config.yaml; then hermes gateway restart
# Weekly stale backlog recheck (not a Hermes cron; closes dead postings so the daily list stays useful):
#   python scripts/stale_check.py --dry-run [--limit N] [--max-age-days 14]
#   python scripts/stale_check.py                 # write: soft-close permanent failures
# Today the script pins users/richa (ignores JOBWRIGHT_USER). See docs/agents/repo-map.md.
# Manual noise prune (dry-run by default; --apply tombstones; --reset --apply wipes the DB; ask first):
#   JOBWRIGHT_USER=<id> bash scripts/cleanup_user_jobs.sh
#   JOBWRIGHT_USER=<id> bash scripts/cleanup_user_jobs.sh --apply
# Details: docs/agents/repo-map.md; tests: pytest tests/test_cleanup_user_jobs_script.py -q

# Per-job materials (dashboard Auto/Custom Tailor)
jobwright --user <id> tailor-job --url "https://example.com/jobs/123"
jobwright --user <id> tailor-job --url "https://..." --resume-only --resume-instructions-file /tmp/r.txt
jobwright --user <id> tailor-job --url "https://..." --cover-only --cover-instructions-file /tmp/c.txt

# Apply: dry-run unless --live (and live needs apply_enabled). Full guide: docs/agents/auto-apply.md
jobwright --user <id> apply --limit 1                       # dry run: fills, never submits or creates accounts
jobwright --user <id> apply --live --url "https://..."
jobwright --user <id> apply auto [--dry-run]                # daily: pick (+ apply now in apply_mode auto)
jobwright --user <id> apply pick | veto <pick_id|all> [--number] | due
jobwright --user <id> apply provide <ref> [value] | pending | submissions | resume
jobwright --user <id> answers show | set <key> <value> | missing

# Kanban dashboard
cp ecosystem.config.example.js ecosystem.config.js   # once
./scripts/restart.sh --tmux                          # dev: api --reload (auth dev, Hermes dry-run) + Vite :5120
./scripts/restart.sh                                 # pm2 api :8002 + Vite :5120
# ./scripts/restart.sh --backend-only | --frontend-only | --prod-ui
# Prod on this host: ./scripts/dashboard_deploy.sh  (docs/agents/dashboard-hosting.md)

# Agent JSON
./bin/job-apply-pp-cli status --agent --user <id>

# Users (CLI; emails/admins are edited in the dashboard Admin page or users.yaml)
jobwright users list
jobwright users add <id> --name "Name" --whatsapp "whatsapp:..." --template nontech-bay-area
jobwright users set <id> --human-gate --brief-top-n 10   # --pause-search / --search toggles search_enabled
jobwright users set <id> --apply-via connector|server|off  # who applies (default connector: the person's own Claude)

# Hermes install (from clone)
./scripts/install_skills.sh
./scripts/install_hermes_scripts.sh
# Crons: docs/agents/hermes-setup.md (the dashboard creates/edits jobwright-brief-<user> on save)
```

`--stream` was removed from `jobwright run`. The dashboard spawns runs with `python -m jobwright` so the run registry records real exit codes.

Env (full list with comments: `.env.example`): `JOBWRIGHT_ANTHROPIC_API_KEY` + `LLM_MODEL=claude-haiku-5-5` (Claude via the official `anthropic` SDK, [ADR-010](docs/adr/ADR-010-llm-provider-claude-haiku.md); never `ANTHROPIC_API_KEY`, which turns on the apply agent), `FIREWORKS_API_KEY`, `LLM_MODEL` (default `accounts/fireworks/models/glm-5p3-flash`), `JOBWRIGHT_LLM_MODEL` (brief scripts: overrides `LLM_MODEL`), `GEMINI_API_KEY` (failover on empty content; `GEMINI_FALLBACK_MODEL` default `gemini-3.7-flash`, `GEMINI_THINKING_LEVEL` default `low`), `JOBWRIGHT_SCORE_WORKERS` (default 16), `JOBWRIGHT_REASONING_T1` (default `low`), `LLM_ESCALATION_MODEL` (off), `JOBWRIGHT_SCORER` (`v2` default, `v1` rollback), `JOBWRIGHT_LLM_PRICES` (cost estimates), `JOBWRIGHT_BRIEF_MAX_AGE_DAYS` (default 7), `JOBWRIGHT_RANK_LIKE_APPLIED` (`1` default: `notify` orders cutoff-clearing candidates by TF-IDF similarity to past applications via `scoring/applied_similarity.py`; `0` keeps score order), `JOBWRIGHT_AUTH_MODE`, `JOBWRIGHT_CF_TEAM_DOMAIN`, `JOBWRIGHT_CF_AUD`, `JOBWRIGHT_ADMIN_EMAILS`, `CLOUDFLARE_API_TOKEN` + `CLOUDFLARE_ACCOUNT_ID` (Access allowlist sync), `JOBWRIGHT_CF_HOSTNAME`, `JOBWRIGHT_DEV_EMAIL` (dev-mode identity), `JOBWRIGHT_PUBLIC_BASE_URL` (deep-link base and connector issuer, default `https://jobwright.parthchandak.info`), `JOBWRIGHT_CONNECTOR` (`off` disables `/mcp`), `JOBWRIGHT_CONNECTOR_DB`, `JOBWRIGHT_CONNECTOR_REDIRECTS`, `JOBWRIGHT_CONNECTOR_HOSTS`, `JOBWRIGHT_BACKUP_DIR` (default `~/jobwright-backups`), `JOBWRIGHT_OPS_TARGET`, `JOBWRIGHT_OPS_HEARTBEAT`, `JOBWRIGHT_HERMES_DRY_RUN`, `DISCOVER_MODE=fast|full`, `JOBWRIGHT_HOURS_OLD`, `JOBWRIGHT_DISCOVER_BOARDS` (JobSpy defaults: indeed + linkedin; zip_recruiter only when listed in `boards`), `JOBWRIGHT_SITE_BLOCK_THRESHOLD` (3 blocked responses in a row skip a board for the run) + `JOBWRIGHT_SITE_COOLDOWN_DAYS` (3: a board blocked all run is skipped that long, then probed once; `logs/site_cooldown.json`; brief-report shows `<board>: blocked, skipped`), `JOBWRIGHT_LLM_STRUCTURED_ATTEMPTS` (6), `JOBWRIGHT_DISCOVER_WORKERS` (default 4), `JOBWRIGHT_LINKEDIN` (`guest` default: paced jobs-guest client in `discovery/linkedin.py`; `jobspy` rollback), `JOBWRIGHT_LINKEDIN_INTERVAL` (default 0.5s: fastest spacing between LinkedIn requests; widens on 429; the client never keeps LinkedIn cookies), `JOBWRIGHT_CONNECT_LIMIT` (default 15), `EXA_API_KEY`, `ANTHROPIC_API_KEY` + `AGENT_PROVIDER=anthropic` (apply; `JOBWRIGHT_APPLY_MODEL`, `JOBWRIGHT_APPLY_EFFORT`, `JOBWRIGHT_APPLY_MAX_STEPS`, `JOBWRIGHT_APPLY_TIMEOUT_S`, `JOBWRIGHT_APPLY_WAIT_MINUTES`, `JOBWRIGHT_APPLY_HEADLESS`, `JOBWRIGHT_APPLY_EXTRA_HOSTS`, `JOBWRIGHT_APPLY_FILLERS`, `JOBWRIGHT_APPLY_FALLBACKS`, `JOBWRIGHT_APPLY_KILL`, `JOBWRIGHT_HERMES_MEDIA`; legacy `CURSOR_API_KEY` providers are dry-run only), `JOBWRIGHT_WEB_RUN_ID` (set by dashboard spawns), `JOBWRIGHT_LOG_LEVEL`, `JOBWRIGHT_DASHBOARD_USER` (fallback active profile when a login may open several), `BRIEF_SMOKE=1` (narrow E2E; `jobwright_smoke.sh` waits for `done RC=` and reports notify). A profile may add `users/<id>/.env` (e.g. `TYPESAFE_API_KEY`); only that profile's CLI runs see it.

---

## End-to-end flow (dashboard + one daily notice)

**User inputs (once per profile, usually via `/welcome`):** `resume/base.pdf`, `profile.json` (incl. `match_criteria`), `searches.yaml`, `cover-letter/examples/`, optional `connections.csv`, WhatsApp chat + brief time.

**Daily brief cron** (`jobwright-brief-<user>`, default 6:00, `--deliver local`): `jobwright_brief.sh` launches `run_daily_brief.sh` detached (an already-running brief is left alone): preflight → default stages → `notify` → `ops brief-report`. Before slicing `brief_top_n`, `notify.py` calls `scoring/applied_similarity.py` (`rank_like_applied`) to order cutoff-clearing candidates by TF-IDF similarity to past applications once 5+ applications exist (`JOBWRIGHT_RANK_LIKE_APPLIED=0` disables; run via `jobwright --user <id> notify --dry-run`; tests: `pytest tests/test_rank_like_applied.py -q`). Notify sends ONE WhatsApp message (native `*bold*` / `_italic_` via `whatsapp.bold`/`italic`, one emoji per field; `hermes send` does not convert markdown) to the user's `whatsapp_target` listing new jobs (discovered within `JOBWRIGHT_BRIEF_MAX_AGE_DAYS`), numbered, each with title @ company (match score), location, a `/jobs/<job_id>` deep link and the posted date (`jobs.date_posted` from JobSpy/LinkedIn/Workday; "Found: <date>" when the board gives none), stamps `whatsapp_notified_at`, and with nothing new sends at most one quiet-day line a day (see Human gate above). Up to 3 due follow-ups (Applied with no stage change for `followup_days`, default 10, and no recorded reply in `first_response_at`) are appended at the end. Problems alert `ops_target`, not the user's chat.

**Dashboard:** `GET /api/me` returns the login, admin flag and openable profiles; `POST /api/session` switches profile (only to allowed ones). **Auto Search** runs the prep pipeline (`POST /api/run`, SSE `GET /api/stream/{run_id}`, **Stop** `POST /api/runs/{run_id}/stop`; runs persist in `users/<id>/logs/web_runs.json`). **WhatsApp** header dialog: pending count and **Send now** (`POST /api/notify`). Settings → Daily list: admins get the chat picker (`GET /api/whatsapp/chats`, admin-only, every chat Hermes can post to); others see the connected chat read-only. Test send (`POST /api/whatsapp/test`: admins may pass a `target`, others always hit their own chat), brief time; autosave (`PUT /api/profile`) re-syncs `jobwright-brief-<user>` only when the schedule or chat changes, or the per-user wrapper is missing (`hermes_cron.brief_cron_installed`). Board card order within a lane is saved (`POST /api/board/reorder` with the lane's ordered job ids; `POST /api/jobs/{url}/move` takes an optional `position`; column `board_position`, cleared on any lane change, never written by the agent, does not set `board_updated_by`). Table selection (desktop checkboxes with Shift ranges and Cmd/Ctrl-A, phone "Select" mode or long-press) moves or closes many jobs at once: `POST /api/jobs/bulk` `{job_ids, action: move|close, stage?, outcome?, reasons?, note?, restore?}` (at most 500, one transaction, same rules as the single move incl. "Not for me" labels and the human flag; per-id `results` (with the `label_id` a close recorded) + fresh `jobs`; Undo moves each job back per lane with `restore: {job_id: {label_id?, close_reason?, applied_at?, applied_manually?}}`, clearing only that label while it is still the latest). Job drawer: match explanation, rating (`PATCH /api/jobs/{url}` → label), stage picker, follow-up reminder with "Followed up" / "No response" (`POST /api/jobs/{url}/followup`), dismiss with reasons, materials with Auto/Custom Tailor (`POST /api/jobs/{url}/tailor/resume|cover`). Status banner (`GET /api/status`): last run, ops health, WhatsApp bridge. Quality (`/api/quality`; `POST /api/quality/eval` and `/api/quality/rescore` are admin-only), criteria (`GET`/`PUT /api/criteria`, `PATCH /api/criteria {notify_threshold}` cutoff-only so derived rules stay derived, `POST /api/criteria/suggest`), admin (`/api/admin/overview`, `/api/admin/users` (+ `PATCH`/`DELETE /api/admin/users/{id}`, `POST /api/admin/users/{id}/test-message`, `POST /api/admin/users/{id}/run`), `/api/admin/costs`, `/api/admin/settings`, `/api/admin/access[/sync]`, `/api/admin/hermes-channels[/apply]`, `/api/admin/watchdog`, `/api/admin/ops-test`), onboarding (`/api/onboarding/status|profile|draft|confirm`; `GET /api/onboarding/calibration`: up to 10 scored, unrated jobs mixing borderline/high/low scores for the optional `/welcome/rate` step and the board's `CalibrationBanner`).

**Apply ([ADR-008](docs/adr/ADR-008-safe-automatic-apply.md), [auto-apply.md](docs/agents/auto-apply.md)):** dry-run by default (no submit, no account, every non-GET request aborted). Live needs `apply_enabled=true`, honours `JOBWRIGHT_APPLY_KILL`, `apply_daily_cap` (2), `apply_min_score` (8), `apply_employer_cap` (1 / 30 days), dedupe and auto-pause after 2 failures. Own Playwright profile per person (`apply-browser/profile`), domain allowlist, Claude agent `claude-sonnet-5-5` with our own tools (`apply/tools.py`) after the deterministic Greenhouse/Lever/Ashby fillers. Attestations only from the answer bank (`profile.json` `application_answers`, Settings → Applications); missing → skip + WhatsApp question. CAPTCHA / email code / missing answer → `pending_inputs` + WhatsApp, resolved with `apply provide` or the dashboard (`/apply/pending/<id>`). Applied only on a verified confirmation; evidence in `submissions` + `apply-runs/<run_id>/` (`/apply/submissions/<id>`). Daily picks with a veto window (`apply_mode: veto`, `apply_veto_minutes` 180, `apply_picks`): `apply pick` posts, "skip 2" / "skip all" → `apply veto`, `apply due` applies and posts "Applied today" with screenshots. No cron is installed by code.

**User's job:** review curated roles, rate them (this trains the scorer), use tailored DOCX, act on network suggestions, apply manually or via gated agent apply.

Detail: [docs/agents/hermes-operator-guide.md](docs/agents/hermes-operator-guide.md), [docs/agents/whatsapp-routing.md](docs/agents/whatsapp-routing.md).

---

## Task → read next

| Task | Doc |
|------|-----|
| Hermes skill setup | [docs/agents/install-hermes-skill.md](docs/agents/install-hermes-skill.md) |
| Hermes / WhatsApp ops | [docs/agents/hermes-operator-guide.md](docs/agents/hermes-operator-guide.md) |
| Dashboard → Hermes unix broker | [src/jobwright/AGENTS.md](src/jobwright/AGENTS.md) (`hermes_broker.py`), [dashboard-hosting.md#hermes-broker-production](docs/agents/dashboard-hosting.md#hermes-broker-production) |
| WhatsApp group / skills checklist | [docs/agents/whatsapp-group-jobwright.md](docs/agents/whatsapp-group-jobwright.md) |
| WhatsApp phrases | [docs/agents/whatsapp-routing.md](docs/agents/whatsapp-routing.md) |
| Cron / scripts | [docs/agents/hermes-setup.md](docs/agents/hermes-setup.md) |
| Paths / scripts map | [docs/agents/repo-map.md](docs/agents/repo-map.md) |
| Kanban dashboard hosting, auth, app surfaces | [docs/agents/dashboard-hosting.md](docs/agents/dashboard-hosting.md) |
| Multi-user auth / request context | [ADR-005](docs/adr/ADR-005-multi-user-auth-and-request-context.md) |
| Scoring v2, labels, evals | [ADR-006](docs/adr/ADR-006-scoring-v2-labels-and-evals.md) |
| Alerts, backups, internal disk | [ADR-007](docs/adr/ADR-007-ops-alerts-backups-internal-disk.md) |
| Automatic applications (answers, HITL, evidence, veto window) | [auto-apply.md](docs/agents/auto-apply.md), [ADR-008](docs/adr/ADR-008-safe-automatic-apply.md) |
| Dashboard UI (build / polish / primitives) | [.cursor/skills/frontend-tasteful/SKILL.md](.cursor/skills/frontend-tasteful/SKILL.md) |
| Cursor stage 6 | [docs/agents/cursor-setup.md](docs/agents/cursor-setup.md) |
| Human WhatsApp UX | [docs/agents/whatsapp-user-guide.md](docs/agents/whatsapp-user-guide.md) |
| Package code | [src/jobwright/AGENTS.md](src/jobwright/AGENTS.md) |
| Glossary / ADRs | [docs/GLOSSARY.md](docs/GLOSSARY.md), [docs/adr/](docs/adr/) |
| Contributing | [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) |
| Commit / push / deploy workflow | [.cursor/skills/deploy/SKILL.md](.cursor/skills/deploy/SKILL.md) |
| Cursor agent workflow (todos, skills, finish end-to-end) | [.cursor/rules/agent-orchestration.mdc](.cursor/rules/agent-orchestration.mdc) |
| Codebase exploration (graphify by symbol, then grep/read) | [.cursor/rules/graphify.mdc](.cursor/rules/graphify.mdc) |
| Pipeline / Hermes ops (skill entry) | [.cursor/skills/pipeline-operator/SKILL.md](.cursor/skills/pipeline-operator/SKILL.md) |
| Stale backlog recheck (dead postings) | [docs/agents/repo-map.md](docs/agents/repo-map.md#scripts-hermes--cron) (`scripts/stale_check.py`); tests: `pytest tests/test_stale_check.py -q` |
| Noise prune (manual board cleanup) | [docs/agents/repo-map.md](docs/agents/repo-map.md#scripts-hermes--cron) (`scripts/cleanup_user_jobs.sh`); tests: `pytest tests/test_cleanup_user_jobs_script.py -q` |
| Daily-list applied-similarity ranking | [src/jobwright/AGENTS.md](src/jobwright/AGENTS.md) (`scoring/applied_similarity.py`); tests: `pytest tests/test_rank_like_applied.py -q` |
| Tailored materials format and preview | [src/jobwright/AGENTS.md](src/jobwright/AGENTS.md) (`scoring/materials_format.py`); tests: `pytest tests/test_materials_format.py -q` |
| Per-job manual LinkedIn connections | [src/jobwright/AGENTS.md](src/jobwright/AGENTS.md) (`network/manual_connections.py`); tests: `pytest tests/test_manual_connections.py -q` |

Full agent doc index: [docs/agents/README.md](docs/agents/README.md). Cursor skills: `.cursor/skills/` (22 skills; commit/push/deploy is `.cursor/skills/deploy`, not a separate commit skill).

---

## Hermes vs repo

| What | Where |
|------|-------|
| Code, tests, scripts | This git clone (`JOBWRIGHT_REPO`) |
| Agent docs | `AGENTS.md`, `docs/agents/` (in clone) |
| Hermes skill | `~/.hermes/skills/autonomous-ai-agents/pp-job-apply/` (thin loader + `JOBWRIGHT_REPO` file) |
| Hermes cron scripts | `~/.hermes/scripts/jobwright_*.sh`; generated `wrap_jobwright-brief-<user>.sh`, `jobwright_ops_watchdog.sh`, `jobwright_backup.sh` |
| Repo path references | `~/.hermes/scripts/_jobwright_repo.sh`, the skill `JOBWRIGHT_REPO` file, `~/.hermes/config.yaml` (per-profile group prompts; regenerate with `jobwright hermes channels --apply`), generated wrappers; update all of them when the checkout moves |

Cloning this repo does **not** register Hermes skills automatically. Run `./scripts/install_skills.sh` from your clone path.

---

**Last verified:** `0.6.0` (2026-11-22). Per-job manual LinkedIn connections and CSV search (`network/manual_connections.py`) documented for agents (purpose, entrypoints, API routes, tests). Tailored materials format and preview helpers (`scoring/materials_format.py`) documented for agents (purpose, entrypoints, tests). Daily-list applied-similarity reranker (`scoring/applied_similarity.py` / `JOBWRIGHT_RANK_LIKE_APPLIED`) documented for agents (purpose, entrypoints, tests). Manual noise prune (`scripts/cleanup_user_jobs.sh`) documented for agents (purpose, flags, dry-run default, tests). Weekly stale backlog recheck (`scripts/stale_check.py`) documented for agents (purpose, flags, richa pin, tests). Hermes broker (`hermes_broker.py` / `JOBWRIGHT_HERMES_BROKER`) documented for agents. `.env` is `source`d by bash in the brief launcher: quote any value with spaces or JSON (e.g. `JOBWRIGHT_LLM_PRICES='{...}'`), or every brief dies before it starts. LinkedIn discovery uses a cookie-less guest client (`discovery/linkedin.py`; filters before description fetch, 7-day `logs/linkedin_rejects.json`; `JOBWRIGHT_LINKEDIN=jobspy` rollback). Remote searches carry `remote_scope` (`us` default / `any`) in `searches.yaml` `locations`; it drives the discovery remote filter and a LOCATION line in the scoring prompt (`discovery/location.py` `remote_scope`). Multi-user: Cloudflare Access JWT → `users.yaml` `emails` / `admins` / `ops_target`, per-request `config.user_context` (`src/jobwright/web/auth.py`, `web/session.py`, `config.py`). Scoring v2 (`scoring/matcher.py`, `pipeline_v2.py`, `criteria.py`, `examples.py`, `evaluate.py`, `criteria_miner.py`; tables `score_labels`, `score_history`, `llm_usage`; default `glm-5p3-flash` + `reasoning_effort=low`). Tombstones + cross-board dedupe (`job_tombstones`, `discovery/dedupe.py`). Ops (`ops.py`, `preflight.py`, `hermes_cron.py`: brief/watchdog/backup crons, `--deliver local`). Onboarding + admin-managed WhatsApp chats (`onboarding.py`, `whatsapp.py` incl. `chat_name` with a 10-minute group-name cache, `welcome.py`, `web/routers/{onboarding,whatsapp,admin,quality}.py`). Design v2 WP1-WP5 (2026-09-27): `frontend/src/components/{ui,welcome,profile,admin}/`. Apply dry-run unless `--live`. Quality gate: `uv run --extra dev --extra web pytest tests/ -q`; scoped `ruff check` on changed `src/` files. Dashboard Access session: 30d (`720h`). Hermes loader template is `3.1.0`; re-run `./scripts/install_skills.sh` after pull.

## Review guidelines

- Logs never carry personal data: no material file names, profile paths or raw exception text (they can hold the person's name). Log the kind of thing and `type(exc).__name__`; CodeQL `py/clear-text-logging-sensitive-data` fails the PR otherwise.

## graphify

Local product map (gitignored `graphify-out/`). Cursor rule: [.cursor/rules/graphify.mdc](.cursor/rules/graphify.mdc). Exclude list: `.graphifyignore`.

After clone: `graphify update .`. Optional cluster names: `graphify label . --backend gemini` (Gemini batch 1/2 may fail with `Unterminated string`; do not invent names).

Query **symbols** (`get_connection`, `run_pipeline`, `JobDrawer`), not slogans. `path` for A→B, `explain` for one node. Skip for known-file one-line edits. After code or ignore changes: `graphify update .`. Never commit `graphify-out/`.
