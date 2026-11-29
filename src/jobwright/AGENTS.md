# jobwright package (`src/jobwright/`)

Nested agent notes for the Python package. Root context: [../../AGENTS.md](../../AGENTS.md).

## Layout

| Module | Role |
|--------|------|
| `cli/` | Typer entry (`jobwright.cli:app`; `__init__` registers commands in `--help` order, `_common` has the app, consoles and `_bootstrap`; one module per area: `stages` init/run, `apply_cmds` apply (+ auto/pick/veto/due/provide/pending/submissions/resume) and answers, `materials` tailor-job/network/targets, `health` status/dashboard/doctor/preflight, `brief` notify/summary/briefstats/dedupe, `scoring` eval/rescore/criteria/labels, `users`, `ops`, `access`, `hermes`). `--user` before subcommands. Stages: discover, enrich, score, portfolio, tailor, cover, pdf, docx, connect. Also `tailor-job`, `notify`, `briefstats`, `dedupe` (`--apply`), `summary`, `eval`, `rescore`, `criteria show\|suggest`, `labels list\|export`, `preflight`, `ops brief-report\|watchdog\|set-target\|backup\|install-crons`, `hermes channels`, `access status\|sync`, `users`. `apply` is dry-run unless `--live` |
| `__main__.py` | `python -m jobwright` (dashboard spawns); records the exit code in the run registry |
| `pipeline.py` | `STAGE_ORDER`, stage runners, `default_brief_stages()` (honors `human_gate`), `search_paused()` (default run with `search_enabled: false` runs nothing), per-user `pipeline_lock()` (flock), `logs/last_run.json`; prunes backlog junk after `score` |
| `run_registry.py` | Durable pipeline runs in `users/<id>/logs/web_runs.json`; honors `JOBWRIGHT_WEB_RUN_ID` |
| `resume.py` | PDF source of truth; pymupdf4llm markdown cache at `resume/base.md` for LLM stages |
| `notify.py` | One WhatsApp list of new jobs + dashboard deep links; `send_via_hermes` (honors `JOBWRIGHT_HERMES_DRY_RUN`; timeout raises `SendUncertain`); `claim_for_notify` (atomic, RETURNING) under `notify_lock` (`.notify.lock`, non-blocking); uncertain sends kept in `logs/notify_uncertain.json` |
| `summary.py` | Weekly WhatsApp recap per profile (`jobwright summary`); mark-then-send via `logs/weekly_summary.json`; `run_summary_all` loops `users.yaml`; `_moved` counts a stage move only if the job is still in that stage (or further along) |
| `followups.py` | Follow-up reminders: Applied with no stage change for `followup_days` and no `first_response_at`; `due_followups`, `record_followed_up` (snooze), `record_no_response` (close) |
| `config.py` | Per-user paths on a `_PathState`; `set_active_user` (CLI, process default), `user_context(user_id)` (web, per request via ContextVar), `user_env()` (per-user `.env` read without touching `os.environ`) |
| `users.py` | Registry at `<repo>/users/users.yaml`: users (`emails`, schedule, `human_gate`, `brief_top_n`, `apply_enabled`, `apply_daily_cap`, `apply_min_score`, `apply_employer_cap`, `apply_paused`, `apply_mode` veto|auto, `apply_veto_minutes`, `apply_via` connector|server|off, `weekly_summary`, `followup_days`, `search_enabled`; `is_search_enabled`), `admins`, `ops_target`; `users_for_email`, `is_admin_email` |
| `cf_access.py` | Cloudflare API v4 client: find the Access app (aud, else hostname), read app + reusable policies, `plan_sync` / `apply_sync` of the `jobwright users` allow policy only, `auto_sync` (best effort, web) |
| `onboarding.py` | New profile bound to a login email; LLM draft of profile / searches / criteria from a resume; `apply_draft`; `onboarding_status` (complete = resume + profile + searches; no chat needed), `is_set_up` (resume + profile: gates brief crons and the welcome) |
| `calibration.py` | Optional post-setup "rate a few jobs": `select_jobs` mixes borderline (5-7, twice as often), high and low scores, one per company/title, skips labeled/closed/dead jobs; `calibration()` backs `GET /api/onboarding/calibration` (no LLM) |
| `welcome.py` | One-time welcome in the person's chat + operator heads-up to `ops_target` when setup creates their brief cron (`PUT /api/profile`, admin `PATCH`); `send_welcome_async`; marker `logs/welcome_sent.json`; no-op in dry run. Real messages: never trigger for a real profile to test |
| `whatsapp.py` | Chat list for the admin picker (`hermes send --list whatsapp --json` + bridge names; `GET /api/whatsapp/chats` is admin-only), `chat_name` (display name for a target; resolved group names cached 10 minutes in `_name_cache` so the admin overview doesn't flip to raw ids), test send |
| `hermes_cron.py` | Create/edit/remove `jobwright-brief-<user>` (`--no-agent --deliver local`, generated wrapper), `jobwright-ops-watchdog`, `jobwright-backup`, `jobwright-weekly-summary`; `brief_cron_installed` (wrapper exists); `hermes_dry_run()` |
| `hermes_channels.py` | Per-profile WhatsApp group entries in `~/.hermes/config.yaml` (override prompt, channel prompt, skill binding, allow list) via ruamel round-trip; `plan` / `apply` (backup, atomic, dry-run aware), orphan detection |
| `hermes_broker.py` | Production bridge when the dashboard runs as a different OS user than Hermes: with `JOBWRIGHT_HERMES_BROKER=/run/jobwright-hermes.sock` set, `@brokered` on send / cron / channels / WhatsApp helpers forwards one JSON op over the unix socket; without it (CLI, cron scripts, local `--tmux`) the same functions run in-process. Server entry: `python -m jobwright.hermes_broker serve` (systemd socket → `jobwright-hermes@.service` as user `hermes`). Allowlist `OPS` plus per-arg validators; `SendUncertain` round-trips as `kind=uncertain`. Dry-run (`JOBWRIGHT_HERMES_DRY_RUN`) still applies on both sides. Run/tests: `pytest tests/test_hermes_broker.py -q` |
| `ops.py` | Brief report (status file + this run's own `last_run.json`, per-source discovery health), missed/stuck/timed-out watchdog (cron day-of-week aware), `retry_failed_notifies`, alert delivery to `ops_target` with `JOBWRIGHT_OPS_FALLBACK` (macOS notification / ntfy), `logs/ops_health.json`, `backup_users` / `safe_backup` (integrity check, no prune after errors), `restore_snapshot`, `cleanup_old_brief_files` |
| `stage_budget.py` | Soft per-stage time budgets (`JOBWRIGHT_STAGE_BUDGET_<STAGE>`, enrich 45 min default); loops call `exceeded()` |
| `preflight.py` | Pre-run checks (profile/resume, LLM key, disk, Playwright with `--fix`, Hermes CLI, WhatsApp bridge) |
| `labels.py` | Append-only `score_labels`, `record_label` (`source`: dashboard / dismiss / bulk_dismiss / ...), eval set (explicit labels + board signals; only `not_interested` closes are implicit negatives) |
| `job_identity.py` | `resolve_company` (never a board name), `material_prefix` (`<company>_<title>_<job_id>`) |
| `llm.py` | Claude (`LLM_MODEL=claude-*` + `JOBWRIGHT_ANTHROPIC_API_KEY`: official `anthropic` SDK, cached system block, `output_config` json_schema + effort, SDK retries off so ours apply, refusal / max_tokens treated as empty) / Fireworks (default `accounts/fireworks/models/glm-5p3-flash`) / Gemini failover / OpenAI-compatible; `reasoning_effort`, structured output; usage ledger keyed by active user + `llm_purpose` (decorator or block), `flush_active_usage` writes it to that user's `llm_usage`; `gpt-oss*` names are rejected |
| `database.py` | SQLite schema: `jobs`, `stage_history`, `job_tombstones` (+ triggers), `score_labels`, `score_history`, `llm_usage`, `schema_meta`; `job_id` (blake2b of URL), `advance_funnel`, stats; numbered `MIGRATIONS` (`schema_meta.schema_version`, `run_migrations` from `init_db`); `brief_items` DDL (migration 2) |
| `web/` | FastAPI: `auth.py` (Cloudflare Access JWT / dev), `session.py` (identity + per-request profile middleware), `jobkeys.py` (job routes accept `job_id`), routers `board`, `materials`, `runs`, `settings`, `notify`, `system` (`/me`, `/session`, `/profile` incl. `whatsapp_chat_name`; `PUT /profile` chat change admin-only, cron re-sync only on schedule/chat change or missing wrapper), `onboarding`, `whatsapp` (admin-only chats; non-admin test goes to own chat), `admin`, `quality` (`PATCH /criteria` cutoff-only), `connections`, `jobs` |
| `discovery/` | `jobspy.py` (`-w` / `JOBWRIGHT_DISCOVER_WORKERS`, known-URL skip), `workday.py`, `filters.py` (fit caps; `mission_guard` opt-in), `dedupe.py` (cross-board `dedupe_key`; `collapse_duplicates` closes duplicate open cards after score), `cleanup.py` (`prune_after_score`), `known_urls.py`, `smartextract/` (`DISCOVER_MODE`; `prompts`, `fetch` Playwright intel + HTML cleaning, `judge` LLM calls, `extract` strategy executors + per-site run, `sites` sites.yaml/targets/filtered store, `run`; public names re-exported from the package) |
| `enrichment/` | `detail.py` (full JD), `sponsorship.py` (LLM, not on discover hot path), `apply_url.py` (employer application URL for fit >= 7 jobs lacking one, run at the end of enrich: LinkedIn offsite link via the guest client + site breaker, aggregator redirect unwrapping, Greenhouse/Lever/Ashby public board match; `logs/ats_board_cache.json`; `JOBWRIGHT_APPLY_URL_LIMIT` (60), `JOBWRIGHT_APPLY_URLS=off`) |
| `scoring/` | v2: `matcher.py` (structured judgment + gates), `pipeline_v2.py` (select, Jev reject-only, persist, `score_history`), `criteria.py` (`match_criteria`), `examples.py` (TF-IDF retrieval), `evaluate.py` (`jobwright eval`), `criteria_miner.py`, `applied_similarity.py` (`rank_like_applied`: called by `notify.run_notify` before `brief_top_n` slicing to sort cutoff-clearing jobs by pure-Python TF-IDF similarity to 5+ past applications over title x3 + company + description, mean of top 3; `JOBWRIGHT_RANK_LIKE_APPLIED=0` disables; run via `jobwright --user <id> notify --dry-run`; tests `pytest tests/test_rank_like_applied.py -q`). Legacy: `scorer.py` (`JOBWRIGHT_SCORER=v1`, `SCORE_BATCH_SIZE`), `fastpath.py` (Jev). Also `tailor`, `tailor_instructions`, `cover_letter`, `materials_format.py` (canonical Markdown assembly with code-injected `profile.json` headers, `.md`/`.txt` path resolution via `resolve_material_path` and `generated_material_exists`, DOCX/PDF heading stripping via `normalize_for_structured_parse`, and drawer preview normalization via `format_material_preview` / `format_cover_letter_markdown`; used by `jobwright run tailor\|cover\|docx\|pdf`, `jobwright tailor-job`, `web/routers/{board,materials}.py`, `connector/materials.py`, and `apply/{launcher,runner}.py`; tests `pytest tests/test_materials_format.py -q`), `portfolio`, `pdf`, `docx_export`, `validator` |
| `network/` | `rank.py` (CSV rank), `per_job.py` (per-job connect), `research.py` (Exa research), `manual_connections.py` (per-job manual LinkedIn contacts in `network/manual_job_connections.json` via `get_manual_contacts` / `add_manual_contact` / `remove_manual_contact` / `normalize_linkedin_url` / `contact_display_name`, plus `connections.csv` search via `search_connections_csv`; wired to `web/routers/connections.py` `GET\|POST /api/jobs/{url}/connections`, `DELETE /api/jobs/{url}/connections/{contact_id}`, `GET /api/connections/search` and the job drawer `ConnectionsPanel.tsx`; tests `pytest tests/test_manual_connections.py -q` and `pytest tests/test_web_board.py -k manual_connections`) |
| `apply/` | Safe apply core ([ADR-008](../../docs/adr/ADR-008-safe-automatic-apply.md), [auto-apply.md](../../docs/agents/auto-apply.md)): `runner.apply_job` (gates → own browser → filler first → agent fallback → verify → evidence), `answers` (answer bank in `profile.json` `application_answers`; attestation classifier; `as_filler_dict`), `tools` (agent tool set with the safety rules in code), `agent` (`AnthropicApplyAgent`, manual tool loop, usage ledger `apply`), `browser` (per-user Playwright profile, allowlist, dry-run aborts non-GET), `hitl` (`pending_inputs`, WhatsApp asks, `provide`, `wait_for`), `evidence` (`submissions`, run folder, scrubbed transcript), `verify`, `safety` (kill switch, caps, dedupe, employer cap, auto-pause), `auto` (`apply_picks`: pick / veto / due / report), `secret_store`, `materials`, `prompt`, `fill.py` (FormFiller protocol). Legacy (dry-run only): `launcher`, `chrome`, `dashboard`, `providers/` |
| `connector/` | Claude connector ([ADR-009](../../docs/adr/ADR-009-users-own-claude-applies.md), [claude-connector.md](../../docs/agents/claude-connector.md)): `store` (connector.sqlite: clients, consent nonces, codes, grants, hashed tokens, download links; `verify_access` → `Principal`), `oauth` (metadata, register, consent page via `web.auth.identify`, token + PKCE, refresh rotation, revoke, in-memory rate limits), `server` (`/mcp` ASGI endpoint: bearer → `current_principal` ContextVar + `config.user_context`; session manager per app lifespan; `/mcp/files/<token>`, `/mcp/icon.png`), `tools` (MCP tools + server instructions; `@tool(scope)` binds the profile and rolls back leftovers), `materials` (tailoring brief, save + DOCX/PDF, no LLM) |
| `apply/connector.py` | Connector applying: `evaluate` (every gate + `submit.by` claude / person / nobody), `application_packet`, `start_application` (atomic claim under `BEGIN IMMEDIATE`, pick → `claimed`), `record_submission` (fields with attestation checks, PNG screenshot ≤ 3 MB, `verify_confirmation`, Applied only when verified), `expire_claims` (2 h → `abandoned`) |
| `apply/ats/` | `detect.py` (`detect_ats` / `ats_family`: greenhouse, lever, ashby, workday, icims, smartrecruiters, jobvite, bamboohr, workable, rippling, successfactors, adp, applytojob, breezy, taleo, dayforce, other), `greenhouse.py` (boards-api schema), `ashby.py` (form schema), `forms.py` (filler engine; answer keys in its docstring; CAPTCHA detection), `fillers.py` (`GreenhouseFiller`, `LeverFiller`, `AshbyFiller`, `filler_for`; `fill` never submits; `submit`, `verify`) |
| `apply/providers/` | Legacy, dry-run only: `base.parse_result_output`, `cursor_sdk`, `cursor_cli`, `claude` |
| `wizard/init.py` | `jobwright init` onboarding (PDF resume, not `.txt`) |
| `config/*.yaml` | Shipped employers, sites, search templates |

## Conventions

- Read paths from `jobwright.config` after bootstrap (not stale import aliases). Never cache a user path at module import time.
- CLI: `set_active_user(user_id)` before DB/profile access. Web: handlers already run inside `config.user_context(...)`; use `current_user_id(request)` and never switch the process default.
- Per-user settings in web code: `config.user_env(key)`, not `os.environ`.
- LLM calls: `jobwright.llm` (Claude when `LLM_MODEL=claude-*` and `JOBWRIGHT_ANTHROPIC_API_KEY` is set, else Fireworks via `FIREWORKS_API_KEY`; Gemini failover via `GEMINI_API_KEY`). No `gpt-oss*` models. Tests never reach Anthropic: conftest stubs `llm._make_anthropic_client`; inject a fake on `LLMClient._anthropic`.
- New code paths that send WhatsApp (welcome, test, brief) must stay no-ops under `JOBWRIGHT_HERMES_DRY_RUN`; tests stub `welcome.send_welcome_async` in `conftest.py`.
- Anything that calls `hermes` goes through `hermes_cron._run_hermes` or `notify.send_via_hermes` so `JOBWRIGHT_HERMES_DRY_RUN` is honored.
- Human ratings: `labels.record_label` (append-only). Never overwrite `score_labels`.
- Resume text for LLM stages: `resume.load_resume_text()` (PDF → cached markdown).
- Legacy stage-6 providers print one `RESULT:` line (see `apply/providers/base.py`); the safe path never trusts it: outcomes come from `apply/verify.py`.
- Apply code never puts a secret in a prompt or tool result (`secret_store` + `fill_secret`; `Transcript.scrub`), never answers an attestation from anything but `answers.AnswerBank`, and never talks to Anthropic in tests (conftest stubs `apply.agent.make_client`).

## Database migrations

`database.MIGRATIONS` is an append-only list of `(version, name, fn)`. `init_db` (called by every stage, the CLI bootstrap and the API session) calls `run_migrations`, which reads `schema_meta['schema_version']` (missing = 0) and applies each newer step in its own `BEGIN IMMEDIATE` transaction, re-reading the version inside it so the API and the pipeline can migrate the same DB at once (the loser waits on the lock, then skips). A failing step rolls back and raises; the version stays put. A DB newer than the code is left alone (warning).

- `1 baseline`: everything `init_db` used to run each start (jobs with every `_ALL_COLUMNS` column, `stage_history`, `_AUX_DDL`, the `seed_tombstones_from_history_v1` / `import_user_scores_v1` one-offs behind their legacy markers). A current production DB migrates as a no-op.
- `2 brief_items`: the scoreboard table (`briefstats.ensure_brief_items` still creates it on demand).
- `3 application_url_source`: `jobs.application_url_source`, `application_ats`, `application_url_checked_at` (written by `enrichment/apply_url.py`; discovery and the detail scraper tag theirs too); also NULLs junk `application_url` values (`'None'`/`'nan'`, LinkedIn signup/cold-join walls). Apply eligibility is judged by the apply URL (`config.is_apply_blocked_job(site, url, application_url)`, `config.apply_blocked_sql()`; `sites.yaml` `apply_blocked.hosts`).
- `4 apply_evidence`: `pending_inputs` (human-in-the-loop requests; codes never stored, `value_hash` only), `submissions` (one row per apply attempt with fields / screenshots / verification / cost), `apply_picks` (daily picks with a veto window).
- `5 connector_claims`: `submissions.client_id` (which connector client claimed / recorded an application) + index on `(job_url, outcome)`.
- `6 pending_questions`: `pending_inputs.meta_json` / `asked_by` for connector `ask_person`.
- `7 prepare_auto_started`: `jobs.prepare_auto_started_at` (drawer auto-Prepare once per UTC day; `POST .../tailor` with `auto: true` claims via `claim_prepare_auto_start`).
- Not migrations: `backfill_job_ids`, `backfill_sponsorship_status`, `backfill_funnel_stages` still run on every `init_db`, because some writers (e.g. discovery inserts) leave those fields empty.

To add one:

1. Write `_migrate_vN_<name>(conn)`. It must not commit and must be idempotent: `CREATE ... IF NOT EXISTS`, `_add_column(conn, table, col, type)`, `UPDATE ... WHERE <not yet done>`.
2. Append `(N, "<name>", _migrate_vN_<name>)` to `MIGRATIONS`. Never renumber, edit or remove a shipped step.
3. New `jobs` column: also add it to `_ALL_COLUMNS` (fresh DBs get it from the baseline `CREATE TABLE`). `tests/test_migrations.py::test_db_at_v1_gets_every_later_column` fails if the migration is missing.
4. Add a test in `tests/test_migrations.py` that builds the pre-change shape and checks the step (run twice: no-op).

## Verify a change

```bash
pytest tests/ -v
ruff check src/jobwright/
python -c "from jobwright.apply.providers.base import parse_result_output; assert parse_result_output('RESULT:APPLIED')=='applied'"
jobwright --user <id> eval --limit 60   # scoring changes only
jobwright --user <id> eval --reuse users/<id>/logs/eval_<ts>.json --borderline 5-6   # re-gate a stored run; only new calls cost tokens
```

Single-user doctor: `jobwright doctor`. Multi-profile: `jobwright --user <id> doctor`.

## Tests

| File | Covers |
|------|--------|
| `tests/conftest.py` | Hermetic fixtures (temp `JOBWRIGHT_USERS_ROOT`) |
| `tests/test_users_and_filters.py` | Registry, user paths, filters, prune, apply dry-run default, `python -m` registers every command |
| `tests/test_web_auth.py` | JWT verification, per-email access, admin switching, concurrent mixed-user requests |
| `tests/test_review_flow.py` | Quick review answer + undo sequences (rating label once, Prepare / Closed, reopen clears outcome and close reason) |
| `tests/test_bulk_jobs.py` | `POST /api/jobs/bulk`: parity with single move (stage history, apply stamps, human flag), "Not for me" labels, unknown ids, cap, one transaction, undo clears dismiss labels, active profile only |
| `tests/test_migrations.py` | Numbered migrations: fresh DB reaches latest, older-shape DB migrates (data kept, one-offs once), legacy markers respected, current DB no-op, twice no-op, v1 snapshot guard for new columns, rollback on failure, concurrent runs apply each step once |
| `tests/test_board_order.py` | Lane order: `board_position` migration, `POST /api/board/reorder`, move `position`, clearing on lane change, anti-clobber flag untouched |
| `tests/test_web_multiuser.py` | Onboarding, non-admin isolation, admin settings, chat filtering, `job_id` routes + labels |
| `tests/test_scoring_v2.py` | Criteria, gates, retrieval, labels, eval metrics, incremental persistence |
| `tests/test_scoring_recall.py` | Borderline second opinion, threshold sweep + recommendation, eval `--reuse`, `/api/quality` recommendation |
| `tests/test_rank_like_applied.py` | Daily-list reranking by TF-IDF similarity to past applications (`scoring/applied_similarity.py`), `MIN_APPLIED` fallback, `stage_history` applications without dropping jobs, `JOBWRIGHT_RANK_LIKE_APPLIED=0` |
| `tests/test_scorer.py` | Legacy batch score JSON mapping |
| `tests/test_llm_hardening.py` | LLM retries, structured-output fallback, usage + cost |
| `tests/test_pipeline_integrity.py` | Tombstones, dedupe, run lock, run summary / stage failures |
| `tests/test_discovery_cleanup.py` | Discovery & post-score pruning (`cleanup.py`): protection of human/rated/manual/later-stage cards, noise rules, `prune_noise_jobs`, score-guard recapping, `prune_after_score`, tombstoning |
| `tests/test_discovery_smartextract.py` | Smart extract discovery (`discovery/smartextract/`): HTML cleaning, Playwright signal/API collection, JSON extraction, API judging, strategy briefing, JSON-LD / API / CSS executors, headful retry vs CAPTCHA suppression, target expansion, filtered storage, sequential/parallel run orchestration |
| `tests/test_dedupe_backlog.py` | Duplicate open cards: grouping, keeper choice, close + tombstone, CLI, drawer link |
| `tests/test_ops.py` | Brief report, watchdog, preflight, backups |
| `tests/test_ops_reliability.py` | Fresh-summary / pipeline_rc / locked / timeout reports, per-source discovery health, alert fallback, notify retry, watchdog still-running / timed-out / day-of-week, stage budgets, backup integrity + clutter + restore, old brief file cleanup |
| `tests/test_brief_script.py` | `run_daily_brief.sh`: preflight failure, `pipeline_rc`, `pipeline_locked`, deadline kill + still notify/report |
| `tests/test_notify.py` | Notify formatting and status lines |
| `tests/test_resume.py` | PDF → markdown, cache |
| `tests/test_run_registry.py` | `web_runs.json`, `JOBWRIGHT_WEB_RUN_ID` |
| `tests/test_runs_api.py` | `POST /api/run`, list/stop/stream |
| `tests/test_materials_tailor_api.py` | `POST /api/jobs/{url}/tailor` (spawns `tailor-job`) |
| `tests/test_subtle_tailor.py` | Dashboard instruction prompts |
| `tests/test_cover_letter_examples.py` | Cover-letter example PDF settings API |
| `tests/test_admin_console.py` | Admin v2 API: overview shape + broken profile, patch validation/threshold storage/cron side effects, test message, per-user run |
| `tests/test_cf_access.py` | Access allowlist plan/apply against a mocked Cloudflare API, admin-only routes, best-effort sync hooks |
| `tests/test_followups_summary.py` | Follow-up due logic, snooze, no-response close, notify appendix, weekly summary content and mark-then-send, weekly cron |
| `tests/test_hermes_channels.py` | Hermes config round-trip, per-user prompts, orphans, idempotency, dry-run, backup, CLI + admin API |
| `tests/test_calibration.py` | Calibration selection (band mix, dedupe, exclusions) and `GET /api/onboarding/calibration` with ratings through the label route |
| `tests/test_welcome.py` | Welcome text, send once + operator heads-up, skip without chat or in dry run, failed send retried next time |
| `tests/test_connector.py` | Connector OAuth (metadata, register limits, Access identity on authorize, bad requests, escaping, PKCE, single-use codes, refresh rotation + reuse, revoke, expiry, consent bound to login, profile picker, scopes, login removal), dashboard list/revoke + `apply_via`, per-user isolation, every tool, apply gates and refusals, claims, evidence + verification, picks/veto, tailoring without LLM, expiring links, rate limit, MCP SDK client in-process |
| `tests/test_search_pause.py` | `search_enabled`: default brief skips stages, explicit stages run, follow-up-only notify (sent once), brief report ok, watchdog silent, `users set --pause-search` |
| `tests/test_security_review.py` | Review regressions: profile paths confined to the user's folder, onboarding confirm allowlist, per-request transaction guard (`web/txguard.py`), connection invalidation on profile delete, connections closed when a worker thread ends, admin-only eval/rescore, precise bulk Undo (`restore`), apply stamps kept across Applied and back, safe PDF uploads (10 MB, validate then replace), unreadable resume, users.yaml lock, welcome marker race, atomic usage flush, SIGTERM exit, board columns, http(s) manual jobs |
| `tests/test_hermes_cron.py` | Parse `hermes cron list`; create/edit brief cron; dry-run |
| `tests/test_hermes_broker.py` | Unix-socket broker: local vs forwarded calls, `now` / `config_path` never crossing, `SendUncertain` round trip, op allowlist, every argument validator (user id, cron schedule, target, jid, message, veto minutes, backup dest), `_local` unwrapping so the server never calls itself, every `@brokered` op present in `OPS`, `serve()` framing and request cap |
| `tests/test_apply_safe.py` (+ `apply_fakes.py`) | Safe apply against a local fake ATS with real headless Chromium and a scripted fake Claude client: answers from the bank, unknown / mismatched attestations refused, CAPTCHA pause + resume, email code via the group (never in the model's context), dry run never submits (even a misread button) nor creates accounts, password typed but hidden, Applied only on a verified confirmation, filler first + agent fallback, kill switch / caps / dedupe / employer cap / auto-pause, pick / veto / due (veto after deadline refused, vetoed jobs never re-picked), CLI, API, Hermes prompt |
| `tests/test_apply_verify.py` | Confirmation decision (`apply/verify.py`): high or medium marks Applied; an open form, an error page, or a bare navigation does not; confirmation URLs; `verify_page` reading a page that can throw |
| `tests/test_portfolio_selection.py` | Portfolio stage: model picks kept only for real project ids (at most 5, model order), keyword overlap when the reply is unusable, and which scored jobs get ids written |
| `tests/test_materials_format.py` | Tailored materials Markdown helpers (`scoring/materials_format.py`): code-injected resume headers, heading stripping for parsers, `.md`/`.txt` path resolution, disk existence checks, legacy resume heading upgrade, cover-letter paragraph splitting, and drawer preview formatting |
| `tests/test_materials_render.py` | Tailored resume text to HTML and DOCX: header (location vs contact), skills, second role and bullet character, section order, html-only convert, missing file, cover-letter paragraphs, PDF batch skips covers, sidecars, and existing PDFs |
| `tests/test_manual_connections.py` | Per-job manual LinkedIn connections (`network/manual_connections.py`): LinkedIn URL normalization/validation, `manual_job_connections.json` add/get/remove roundtrip, and `connections.csv` substring/prefix search |

Add tests for new provider behavior, user-resolution logic, or dashboard APIs.
