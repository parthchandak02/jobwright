# Automatic applications (rules, picks, questions, evidence)

How jobwright applies for a consenting person: 1-2 applications a day, only to jobs scoring 8+, under the
person's own email, with every answer traceable. The person's **own Claude** fills and sends each form in
their own browser through the jobwright connector (`apply_via: connector`, [claude-connector.md](claude-connector.md),
[ADR-009](../adr/ADR-009-users-own-claude-applies.md)); jobwright runs the gates before and keeps the evidence
after. The older server-side runner ([ADR-008](../adr/ADR-008-safe-automatic-apply.md)) never sent a real
application and was removed on 2026-11-29.

## Rules the code enforces

| Rule | Where |
|------|-------|
| Attestations (work authorization, sponsorship, criminal record / background check, EEO, age, "I certify", salary, start date, relocation / on-site, worked here before) come **only** from the person's saved answers. Missing: the person's Claude asks (`ask_person`) and hands the form back. | `apply/answers.py` (classifier), `apply/connector.py` (packet `answer_policy`) |
| No CAPTCHA solving, no email access, no LinkedIn Easy Apply. | `apply/connector.py`, `safety.check_job` (apply-URL host check) |
| Applied only when the confirmation is verified (URL / text; `high` or `medium`). Otherwise `unverified`, reported, not moved to Applied. | `apply/verify.py`, `connector.record_submission` |
| Kill switch `JOBWRIGHT_APPLY_KILL`, `apply_via` (`connector` / `off`), `apply_daily_cap` (2), `apply_min_score` (8), dedupe by `dedupe_key`, `apply_employer_cap` (1 per 30 days), auto-pause after 2 failed/unverified attempts in a row. `apply_enabled` decides whether the person's Claude may press Submit itself. | `apply/safety.py`, `apply/connector.py` |

## The person's answers

Stored in `profile.json` under `application_answers` (`{version, answers: {key: {value, source, updated_at}}, custom:
{normalized question: {question, value, source, updated_at}}}`). Keys: `work_authorized, requires_sponsorship,
criminal_record, background_check, age_18_plus, certify, salary_expectation, start_date, relocation, onsite,
currently_in_country, willing_to_travel, previously_worked_here, eeo_gender, eeo_race, eeo_hispanic, eeo_veteran,
eeo_disability, eeo_lgbtq (optional)`, plus common facts (`phone, address_line, city, state, postal_code, country,
how_heard, education_highest (optional: the resume answers it), ...`). Questions the person answers in Settings,
Applications ("Questions from your Claude") or by WhatsApp reply are saved as a custom answer for that exact
question, plus the standard key when it maps to one (see `apply/hitl.py`).

- Dashboard: Settings, **Applications** (`GET/PUT /api/answers`).
- CLI: `jobwright --user <id> answers show|set <key> <value>|missing|import-profile`.

## Daily picks (veto window)

`users.yaml`: `apply_mode: veto` (default) or `auto` (no veto window), `apply_veto_minutes: 180`,
`apply_daily_cap: 2`, `apply_min_score: 8`, `apply_employer_cap: 1`.

1. `jobwright --user <id> apply pick` (the Hermes script `jobwright_apply_pick_<user>.sh`): picks up to the cap
   from Backlog/Prepare (not touched by the person, not LinkedIn, never a vetoed or already-picked job, one per
   employer), stores them in `apply_picks`, and posts "Your Claude may apply to these from 9:30 AM unless you
   reply skip <n> / skip all".
2. The person replies "skip 2" / "skip all" in their group; the group's Hermes agent runs
   `jobwright --user <id> apply veto --number 2 --by whatsapp` / `apply veto all --by whatsapp`. Also the
   "Don't apply" button in the job drawer and on the evidence page (`POST /api/apply/picks/{id}/veto`) and the
   connector tool `veto_pick`. A veto after the apply time is refused ("Too late").
3. The person's own Claude (a scheduled task) works through `list_picks` once their time has come:
   `start_application` claims a pick, `record_submission` closes it.

## Questions (`pending_inputs`)

The person's Claude raises questions only the person can answer (`ask_person`, kind `answer`). One WhatsApp
message lists them; the reply (`apply provide <ref> "<answer>"`), Settings or `/apply/pending/<id>` saves the answer
for that exact question. Older `captcha` / `email_code` rows from the removed runner can still be resolved; their
values are never stored.

## Evidence

`submissions` row per application (fields with label / value / source, the confirmation screenshot, outcome,
verification confidence + evidence) and `<user dir>/apply-runs/<run_id>/` (0700). Dashboard:
`/apply/submissions/<id>`; CLI: `apply submissions [--json]`.

## Commands, endpoints, env

```bash
jobwright --user <id> apply pick [--no-post] | veto <pick_id|all> [--number]
jobwright --user <id> apply provide <ref> [value] | pending [--all] | submissions | resume
jobwright --user <id> answers show | set <key> <value> | missing | import-profile
jobwright users set <id> --apply-daily-cap 2 --apply-min-score 8 --apply-employer-cap 1 --apply-via connector|off
```

API: `GET/PUT /api/answers`, `PUT /api/answers/custom`, `GET /api/apply/status`, `GET /api/apply/pending`,
`GET /api/apply/pending/{id}`, `POST /api/apply/pending/{id}/provide`, `GET /api/apply/pending/{id}/screenshot`,
`GET /api/apply/submissions`, `GET /api/apply/submissions/{id}`,
`GET /api/apply/submissions/{id}/screenshots/{name}`, `GET /api/apply/picks[?job=]`,
`POST /api/apply/picks/{id}/veto`.

Env: `JOBWRIGHT_APPLY_KILL` (any value stops every application).
