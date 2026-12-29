"""Follow-up reminders: applied jobs with no stage change for N days.

A job is due when it has sat in Applied for ``followup_days`` (users.yaml,
default 10) since it last changed stage or was last followed up, and the user
has not recorded a reply (``first_response_at``). "Followed up" stamps
``followed_up_at`` and snoozes via ``follow_up_at``; "No response" closes the
job with close_reason ``no_response``.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from jobwright.database import advance_funnel, get_connection, job_id_for_url

NO_RESPONSE_REASON = "no_response"
NO_RESPONSE_OUTCOME = "ghosted"

LAST_CHANGE_SQL = "(SELECT MAX(h.at) FROM stage_history h WHERE h.job_url = jobs.url)"


def _parse(ts) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def resolve_days(days: int | None) -> int:
    if days:
        return int(days)
    from jobwright.config import get_active_user_id
    from jobwright.users import get_followup_days

    return get_followup_days(get_active_user_id())


def last_stage_change(conn: sqlite3.Connection, url: str) -> str | None:
    row = conn.execute("SELECT MAX(at) FROM stage_history WHERE job_url = ?", (url,)).fetchone()
    return row[0] if row else None


def followup_state(job: dict, last_change: str | None, days: int, now: datetime | None = None) -> dict | None:
    """Follow-up fields for one job, or None when it is not in Applied or a reply was recorded."""
    if (job.get("funnel_stage") or "backlog") != "applied":
        return None
    if job.get("first_response_at"):
        return None
    now = now or datetime.now(UTC)
    applied = _parse(last_change) or _parse(job.get("applied_at"))
    if applied is None:
        return None
    base = max(applied, _parse(job.get("followed_up_at")) or applied)
    snoozed_until = _parse(job.get("follow_up_at"))
    due_at = snoozed_until if snoozed_until and snoozed_until > applied else base + timedelta(days=days)
    return {
        "followup_due": now >= due_at,
        "applied_days_ago": max((now - applied).days, 0),
        "followup_due_at": due_at.isoformat(),
    }


def due_followups(
    conn: sqlite3.Connection | None = None,
    days: int | None = None,
    limit: int | None = None,
    now: datetime | None = None,
) -> list[dict]:
    """Applied jobs whose follow-up is due, longest-waiting first."""
    conn = conn or get_connection()
    days = resolve_days(days)
    rows = conn.execute(
        f"SELECT *, {LAST_CHANGE_SQL} AS last_stage_at FROM jobs WHERE funnel_stage = 'applied'"
    ).fetchall()
    out = []
    for row in rows:
        d = dict(row)
        state = followup_state(d, d.get("last_stage_at"), days, now)
        if not state or not state["followup_due"]:
            continue
        out.append({
            "url": d["url"],
            "job_id": d.get("job_id") or job_id_for_url(d["url"]),
            "title": d.get("title") or "Untitled role",
            "company": d.get("company") or "Unknown",
            **state,
        })
    out.sort(key=lambda j: j["applied_days_ago"], reverse=True)
    return out[:limit] if limit else out


def record_followed_up(url: str, days: int | None = None, conn: sqlite3.Connection | None = None) -> None:
    """Stamp a follow-up and snooze the reminder for ``days``."""
    conn = conn or get_connection()
    now = datetime.now(UTC)
    conn.execute(
        "UPDATE jobs SET followed_up_at = ?, follow_up_at = ?, board_updated_by = 'human', "
        "board_updated_at = ? WHERE url = ?",
        (now.isoformat(), (now + timedelta(days=resolve_days(days))).isoformat(), now.isoformat(), url),
    )
    conn.commit()


def record_no_response(url: str, conn: sqlite3.Connection | None = None) -> None:
    """Close an applied job that never got a reply."""
    conn = conn or get_connection()
    advance_funnel(url, "closed", "human", note="no response", outcome=NO_RESPONSE_OUTCOME, conn=conn)
    conn.execute("UPDATE jobs SET close_reason = ? WHERE url = ?", (NO_RESPONSE_REASON, url))
    conn.commit()


def format_followups(items: list[dict], base_url: str) -> str:
    """WhatsApp block listing due follow-ups (same card style as the daily list)."""
    from jobwright.whatsapp import bold

    base_url = base_url.rstrip("/")
    lines = ["\u23f0 " + bold("Time to follow up") + " (no reply yet)"]
    for job in items:
        days = job["applied_days_ago"]
        lines.append("")
        lines.append(bold(job["title"]))
        lines.append(f"\U0001f3e2 {job['company']}  \u00b7  applied {days} day{'s' if days != 1 else ''} ago")
        lines.append(f"\U0001f517 {base_url}/jobs/{job['job_id']}?list=today")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Outcome check-ins: "Heard back from <Company>?" 7 and 14 days after applying
# ---------------------------------------------------------------------------
#
# A job in Applied with no outcome and no recorded reply is asked about 7 days
# after ``applied_at``, then again every 7 days while the person has not
# answered in the last 7 days (so 7, 14, 21). An application older than
# CHECKIN_LAST_DAY is asked once (old ones from before check-ins existed),
# never again after that. From CHECKIN_GHOST_DAYS the job page also offers
# "No response" (closes as ghosted). The WhatsApp line links to
# /jobs/<id>?checkin=1&list=today, where the answer is recorded (record_checkin).
# list=today keeps Back on today's list after the job is closed.

CHECKIN_FIRST_DAYS = 7
CHECKIN_EVERY_DAYS = 7
CHECKIN_GHOST_DAYS = 21
CHECKIN_LAST_DAY = 28
MAX_CHECKINS = 3
CHECKIN_ANSWERS = ("interview", "rejected", "nothing_yet", "no_response")


def checkin_state(job: dict, now: datetime | None = None) -> dict:
    """Check-in fields for one job (the drawer prompt and the WhatsApp line)."""
    empty = {"checkin_open": False, "checkin_due": False, "checkin_offer_no_response": False}
    if (job.get("funnel_stage") or "backlog") != "applied" or job.get("outcome") or job.get("first_response_at"):
        return empty
    applied = _parse(job.get("applied_at"))
    if applied is None:
        return empty
    now = now or datetime.now(UTC)
    days = (now - applied).days
    if days < CHECKIN_FIRST_DAYS:
        return empty
    every = timedelta(days=CHECKIN_EVERY_DAYS)
    answered = _parse(job.get("checkin_answered_at"))
    asked = _parse(job.get("checkin_asked_at"))
    open_ = answered is None or now - answered >= every
    due = open_ and (asked is None or (now - asked >= every and days < CHECKIN_LAST_DAY))
    return {"checkin_open": open_, "checkin_due": due, "checkin_offer_no_response": days >= CHECKIN_GHOST_DAYS}


def due_checkins(
    conn: sqlite3.Connection | None = None,
    limit: int | None = MAX_CHECKINS,
    now: datetime | None = None,
) -> list[dict]:
    """Applied jobs to ask "Heard back?" about today, most recent application first."""
    conn = conn or get_connection()
    rows = conn.execute(
        "SELECT url, job_id, title, company, funnel_stage, outcome, first_response_at, applied_at, "
        "checkin_asked_at, checkin_answered_at FROM jobs WHERE funnel_stage = 'applied' "
        "AND outcome IS NULL AND applied_at IS NOT NULL"
    ).fetchall()
    now = now or datetime.now(UTC)
    out = []
    for row in rows:
        d = dict(row)
        if not checkin_state(d, now)["checkin_due"]:
            continue
        out.append({
            "url": d["url"],
            "job_id": d.get("job_id") or job_id_for_url(d["url"]),
            "title": d.get("title") or "Untitled role",
            "company": d.get("company") or "the company",
            "applied_days_ago": max((now - _parse(d["applied_at"])).days, 0),
        })
    out.sort(key=lambda j: j["applied_days_ago"])
    return out[:limit] if limit else out


def format_checkins(items: list[dict], base_url: str) -> str:
    """WhatsApp block: one "Heard back from <Company>? Tap: <link>" line per job."""
    from jobwright.whatsapp import bold

    base_url = base_url.rstrip("/")
    lines = ["\U0001f4ec " + bold("Any news?")]
    for job in items:
        lines.append(
            f"Heard back from {job['company']}? Tap: {base_url}/jobs/{job['job_id']}?checkin=1&list=today"
        )
    return "\n".join(lines)


def mark_checkins_asked(urls: list[str], conn: sqlite3.Connection | None = None, at: str | None = None) -> None:
    """Stamp ``checkin_asked_at`` after the message carrying these check-ins went out."""
    if not urls:
        return
    conn = conn or get_connection()
    at = at or datetime.now(UTC).isoformat()
    conn.executemany("UPDATE jobs SET checkin_asked_at = ? WHERE url = ?", [(at, u) for u in urls])
    conn.commit()


def record_checkin(url: str, answer: str, conn: sqlite3.Connection | None = None) -> None:
    """Record a check-in answer, writing the existing stage / outcome.

    interview = move to Interviewing (in_progress) and stamp the first reply;
    rejected = Closed with outcome rejected; no_response = Closed as ghosted
    (record_no_response); nothing_yet = only the timestamp, so it asks again
    in CHECKIN_EVERY_DAYS.
    """
    if answer not in CHECKIN_ANSWERS:
        raise ValueError(f"answer must be one of {', '.join(CHECKIN_ANSWERS)}")
    conn = conn or get_connection()
    now = datetime.now(UTC).isoformat()
    if answer == "interview":
        advance_funnel(url, "in_progress", "human", note="check-in: interview", conn=conn)
        conn.execute("UPDATE jobs SET first_response_at = COALESCE(first_response_at, ?) WHERE url = ?", (now, url))
    elif answer == "rejected":
        advance_funnel(url, "closed", "human", note="check-in: they said no", outcome="rejected", conn=conn)
    elif answer == "no_response":
        record_no_response(url, conn=conn)
    conn.execute(
        "UPDATE jobs SET checkin_answered_at = ?, checkin_answer = ?, board_updated_by = 'human', "
        "board_updated_at = ? WHERE url = ?",
        (now, answer, now, url),
    )
    conn.commit()
