"""Questions only the person can answer (``pending_inputs`` table).

The person's own Claude raises them (``ask_questions``, connector tool
``ask_person``, kind ``answer``, ``asked_by = 'connector'``) with optional
choices; one WhatsApp message lists them, and the person answers in Settings,
About you (Application details), on ``/apply/pending/<id>``, or by replying in
WhatsApp (the group's Hermes agent runs ``jobwright --user <id> apply provide
<ref> "<answer>"``). An answer is always saved for that exact question (custom
answer) and, when the question maps to a standard answer key, to that key as
well (always when Claude named the key, otherwise only when the key is still
empty), so the next form with the same question fills itself.

Older rows may have kind ``captcha`` or ``email_code`` (from the removed
server-side runner); they can still be resolved, and their values are never
stored (only a hash).

Resolution: CLI ``apply provide``, ``POST /api/apply/pending/{id}/provide``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jobwright import config
from jobwright.database import get_connection

log = logging.getLogger(__name__)

KINDS = ("captcha", "email_code", "answer")
DEFAULT_WAIT_MINUTES = 20
ANSWER_TTL_DAYS = 14
_ID_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o/1/l/i: typed from a phone


def wait_minutes() -> int:
    try:
        return max(1, min(120, int(os.environ.get("JOBWRIGHT_APPLY_WAIT_MINUTES", DEFAULT_WAIT_MINUTES))))
    except ValueError:
        return DEFAULT_WAIT_MINUTES


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _new_id() -> str:
    return "".join(secrets.choice(_ID_ALPHABET) for _ in range(8))


def inbox_dir() -> Path:
    d = Path(config.APP_DIR) / "apply-inbox"
    d.mkdir(parents=True, exist_ok=True)
    try:
        d.chmod(0o700)
    except OSError:
        pass
    return d


def live_screenshot_path(pending_id: str) -> Path:
    return inbox_dir() / f"{pending_id}.png"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_pending(
    kind: str,
    prompt: str,
    *,
    job: dict | None = None,
    run_id: str | None = None,
    ttl: timedelta | None = None,
    question_key: str | None = None,
    choices: list[str] | None = None,
    key_explicit: bool = False,
    asked_by: str | None = None,
    conn=None,
) -> dict:
    if kind not in KINDS:
        raise ValueError(f"Unknown pending kind {kind!r}")
    conn = conn or get_connection()
    job = job or {}
    if ttl is None:
        ttl = timedelta(days=ANSWER_TTL_DAYS) if kind == "answer" else timedelta(minutes=wait_minutes())
    now = _now()
    row = {
        "id": _new_id(),
        "job_url": job.get("url"),
        "job_id": job.get("job_id"),
        "run_id": run_id,
        "company": job.get("company") or job.get("site") or "",
        "kind": kind,
        "prompt": prompt.strip()[:1000],
        "question_key": question_key,
        "status": "open",
        "created_at": _iso(now),
        "expires_at": _iso(now + ttl),
        "meta_json": json.dumps({"choices": [str(c)[:200] for c in (choices or [])][:20],
                                 "key_explicit": bool(key_explicit)}) if (choices or key_explicit) else None,
        "asked_by": asked_by,
    }
    if kind == "answer":
        # One open question per job + question text: don't ask twice.
        dup = conn.execute(
            "SELECT * FROM pending_inputs WHERE kind = 'answer' AND status = 'open' AND job_url IS ? AND prompt = ?",
            (row["job_url"], row["prompt"]),
        ).fetchone()
        if dup:
            return _public(dict(dup))
    conn.execute(
        "INSERT INTO pending_inputs (id, job_url, job_id, run_id, company, kind, prompt, question_key, status, "
        "created_at, expires_at, meta_json, asked_by) VALUES (:id, :job_url, :job_id, :run_id, :company, :kind, "
        ":prompt, :question_key, :status, :created_at, :expires_at, :meta_json, :asked_by)",
        row,
    )
    conn.commit()
    return _public(dict(row))


def get_pending(pending_id: str, conn=None) -> dict | None:
    conn = conn or get_connection()
    row = conn.execute("SELECT * FROM pending_inputs WHERE id = ?", (pending_id,)).fetchone()
    return _public(dict(row)) if row else None


def _meta(row: dict) -> dict:
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError as exc:
        log.warning("Invalid meta_json for pending request %s (%s): %s", row.get("id"), type(exc).__name__, exc)
        return {}
    if not isinstance(meta, dict):
        log.warning(
            "Unexpected meta_json type %s for pending request %s; ignoring",
            type(meta).__name__,
            row.get("id"),
        )
        return {}
    return meta


def _public(row: dict) -> dict:
    if row.get("kind") in ("email_code", "captcha"):
        row["resolved_value"] = None
    row["choices"] = [str(c) for c in (_meta(row).get("choices") or [])]
    row.pop("meta_json", None)
    return row


def expire_stale(conn=None) -> int:
    conn = conn or get_connection()
    cur = conn.execute(
        "UPDATE pending_inputs SET status = 'expired' WHERE status = 'open' AND expires_at < ?", (_iso(_now()),)
    )
    conn.commit()
    return cur.rowcount


def list_pending(status: str | None = "open", conn=None, limit: int = 50) -> list[dict]:
    conn = conn or get_connection()
    expire_stale(conn)
    if status:
        rows = conn.execute(
            "SELECT * FROM pending_inputs WHERE status = ? ORDER BY created_at DESC LIMIT ?", (status, limit)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM pending_inputs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [_public(dict(r)) for r in rows]


class ProvideError(ValueError):
    pass


def provide(pending_id: str, value: str, *, by: str = "cli", conn=None) -> dict:
    """Resolve an open request. Codes and CAPTCHA results are never stored."""
    conn = conn or get_connection()
    pending_id = (pending_id or "").strip().lower()
    row = conn.execute("SELECT * FROM pending_inputs WHERE id = ?", (pending_id,)).fetchone()
    if row is None:
        raise ProvideError(f"No request {pending_id!r}")
    row = dict(row)
    if row["status"] != "open":
        raise ProvideError(f"Request {pending_id} is already {row['status']}")
    now_iso = _iso(_now())
    if row["expires_at"] and row["expires_at"] < now_iso:
        conn.execute("UPDATE pending_inputs SET status = 'expired' WHERE id = ?", (pending_id,))
        conn.commit()
        raise ProvideError(f"Request {pending_id} expired")
    value = (value or "").strip()
    kind = row["kind"]
    if kind == "captcha":
        value = value or "solved"
    if not value:
        raise ProvideError(f"Empty value for {kind} request {pending_id}")
    if kind == "email_code":
        if len(value) > 64:
            raise ProvideError(
                f"That does not look like a verification code for request {pending_id} "
                f"(got {len(value)} chars, max 64)"
            )
        stored = None
    elif kind == "captcha":
        stored = None
    else:
        stored = value[:2000]
        _save_answer(row, stored, by)
    conn.execute(
        "UPDATE pending_inputs SET status = 'resolved', resolved_at = ?, resolved_by = ?, resolved_value = ?, "
        "value_hash = ? WHERE id = ? AND status = 'open'",
        (now_iso, by, stored, _hash(value), pending_id),
    )
    if kind == "answer" and row.get("job_url"):
        still_open = conn.execute(
            "SELECT 1 FROM pending_inputs WHERE job_url = ? AND status = 'open' "
            "AND (expires_at IS NULL OR expires_at >= ?) LIMIT 1",
            (row["job_url"], now_iso),
        ).fetchone()
        if not still_open:
            # Clear 'needs you' / legacy 'needs_answer' once no open prompts remain for this job.
            conn.execute(
                "UPDATE jobs SET "
                "apply_status = CASE WHEN apply_status = 'needs_answer' THEN NULL ELSE apply_status END, "
                "apply_error = NULL "
                "WHERE url = ? AND (apply_status = 'needs_answer' OR COALESCE(apply_error, '') LIKE 'needs you%')",
                (row["job_url"],),
            )
    conn.commit()
    return get_pending(pending_id, conn) or row


def _save_answer(row: dict, value: str, by: str) -> None:
    """The person's answer goes into the answer bank so the next form with this question fills itself."""
    from jobwright.apply import answers as answers_mod

    source = "whatsapp" if by in ("cli", "whatsapp") else ("settings" if by.startswith("dashboard") else "api")
    answers_mod.set_custom_answer(row["prompt"], value, source=source)
    key = row.get("question_key")
    if key not in answers_mod.SPEC_BY_KEY:
        return
    if _meta(row).get("key_explicit") or answers_mod.load_answers().get(key) is None:
        answers_mod.set_answers({key: value}, source=source)


def ask_questions(questions: list[dict], *, job: dict, asked_by: str = "connector", conn=None) -> list[dict]:
    """Questions only the person can answer, raised by their Claude for one job (kind ``answer``).

    Each question is ``{"text", "choices"?, "key"?}``. ``key`` (a standard answer key) means Claude
    matched it to that answer; without it the keyword classifier's key is filled only when empty.
    Already-answered questions are returned with ``status = 'answered'`` and their saved value instead.
    """
    from jobwright.apply import answers as answers_mod

    conn = conn or get_connection()
    bank = answers_mod.load_answers()
    out: list[dict] = []
    for q in questions:
        text = " ".join(str(q.get("text") or "").split())[:500]
        if len(text) < 3:
            raise ValueError("Each question needs its text, word for word from the form")
        explicit = (q.get("key") or "").strip() or None
        if explicit and explicit not in answers_mod.SPEC_BY_KEY:
            raise ValueError(f"Unknown answer key {explicit!r}")
        key = explicit or answers_mod.key_for_question(text)
        choices = [" ".join(str(c).split()) for c in (q.get("choices") or []) if str(c).strip()]
        saved = bank.custom(text)
        if saved is None and explicit:
            saved = bank.get(explicit)
        if saved is not None:
            out.append({"question": text, "status": "answered", "value": saved})
            continue
        row = create_pending("answer", text, job=job, question_key=key, choices=choices,
                             key_explicit=bool(explicit), asked_by=asked_by, conn=conn)
        out.append({"question": text, "status": "asked", "id": row["id"], "choices": row.get("choices") or [],
                    "saves_to": key or "this exact question", "kind": answers_mod.question_kind(text)})
    return out


def answered_questions(conn=None, *, days: int = 30, limit: int = 50) -> list[dict]:
    """Recently answered ``answer`` requests (with the answer: the person gave it to be used)."""
    conn = conn or get_connection()
    since = _iso(_now() - timedelta(days=days))
    rows = conn.execute(
        "SELECT * FROM pending_inputs WHERE kind = 'answer' AND status = 'resolved' AND resolved_at >= ? "
        "ORDER BY resolved_at DESC LIMIT ?", (since, limit)).fetchall()
    return [_public(dict(r)) for r in rows]


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


def _dashboard_url() -> str:
    from jobwright.notify import DEFAULT_BASE_URL

    return os.environ.get("JOBWRIGHT_PUBLIC_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def render_questions(rows: list[dict], *, title: str = "") -> str:
    from jobwright.whatsapp import bold

    company = (rows[0].get("company") if rows else "") or "the employer"
    lines = [f"❓ Your Claude is applying to {bold(title or 'a job')} at {bold(company)} and needs your answer:"]
    for r in rows:
        choices = f" ({' / '.join(r.get('choices') or [])})" if r.get("choices") else ""
        lines.append(f"• “{r['prompt']}”{choices} (ref {r['id']})")
    lines.append(f"Reply with the ref and your answer, or answer in Settings → About you: {_dashboard_url()}"
                 "/profile?tab=about#application-details. I'll remember it for every application after this.")
    return "\n".join(lines)


def notify_questions(rows: list[dict], user_id: str | None, *, title: str = "") -> bool:
    """One WhatsApp message for several questions from the person's Claude (no-op without a chat)."""
    from jobwright.notify import SendUncertain, send_via_hermes
    from jobwright.users import get_user

    rows = [r for r in rows if r.get("id") and not r.get("notified_at")]
    if not rows:
        return False
    ids = ", ".join(r["id"] for r in rows)
    user = get_user(user_id) if user_id else None
    if not (user and user.whatsapp_target):
        log.warning("No WhatsApp target for user %s; pending questions (%s) not posted", user_id, ids)
        return False
    try:
        send_via_hermes(render_questions(rows, title=title), user.whatsapp_target)
    except SendUncertain as exc:
        log.warning(
            "WhatsApp send uncertain for user %s pending questions (%s): %s; treating as sent",
            user_id,
            ids,
            exc,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "Posting questions (%s) for user %s (%s) failed (%s): %s",
            ids,
            user_id,
            title or "untitled",
            type(exc).__name__,
            exc,
        )
        return False
    conn = get_connection()
    for r in rows:
        conn.execute("UPDATE pending_inputs SET notified_at = ? WHERE id = ?", (_iso(_now()), r["id"]))
    conn.commit()
    return True


def render_handoff(job: dict, notes: str, base_url: str) -> str:
    """WhatsApp text when the person's Claude filled a form and handed it back (needs_human)."""
    what = " at ".join(x for x in (job.get("title"), job.get("company")) if x) or "A job"
    lines = [f"📝 {what}: your Claude filled in the application and it's waiting for you."]
    if notes.strip():
        lines.append(f"What's left: {' '.join(notes.split())[:400]}")
    link = job.get("application_url") or job.get("url")
    if link:
        lines.append(f"Form: {link}")
    if job.get("job_id"):
        lines.append(f"In jobwright: {base_url.rstrip('/')}/jobs/{job['job_id']}")
    return "\n".join(lines)


def notify_handoff(job: dict, notes: str, user_id: str | None) -> bool:
    """Tell the person on WhatsApp that a filled form waits for them (no-op without a chat)."""
    from jobwright.notify import SendUncertain, send_via_hermes
    from jobwright.users import get_user

    job_ref = job.get("job_id") or job.get("url") or "unknown"
    company = job.get("company") or "unknown company"
    user = get_user(user_id) if user_id else None
    if not (user and user.whatsapp_target):
        log.warning("No WhatsApp target for user %s; hand-off for job %s (%s) not posted", user_id, job_ref, company)
        return False
    base = os.environ.get("JOBWRIGHT_PUBLIC_BASE_URL", "https://jobwright.parthchandak.info")
    try:
        send_via_hermes(render_handoff(job, notes, base), user.whatsapp_target)
    except SendUncertain as exc:
        log.warning(
            "WhatsApp hand-off send uncertain for user %s (job %s at %s): %s; treating as sent",
            user_id,
            job_ref,
            company,
            exc,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "Posting hand-off for user %s (job %s at %s) failed (%s): %s",
            user_id,
            job_ref,
            company,
            type(exc).__name__,
            exc,
        )
        return False
    return True
