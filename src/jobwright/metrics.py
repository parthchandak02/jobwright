"""Daily metrics: is the daily list being used? (``jobwright --user <id> metrics``).

Per local day, read-only over the active profile's DB and logs:

- ``list_sent``: jobs in that day's WhatsApp list (shown ``brief_items`` rows
  or ``whatsapp_notified_at``, counted once per job)
- ``quiet_note``: 1 when the quiet-day note went out (``logs/quiet_day_sent.json``)
- ``applied_72h``: jobs listed that day that were applied to within 72 hours
- ``contacts_messaged``: warm intros marked "Messaged" (``contact_messaged_at``)
- ``checkin_answers``: check-in answers given (``checkin_answered_at``, latest per job)
- ``outcomes``: moves after applying (Applied / Interviewing / Offer to
  Interviewing, Offer or Closed, from ``stage_history``)
- ``new_jobs``: jobs discovered, per source (``site``)

``summary_line`` is the 7-day one-liner the ops brief-report prints; it is
information only and never raises the report's level.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta

POST_APPLY = ("applied", "in_progress", "offer")
OUTCOME_STAGES = ("in_progress", "offer", "closed")


def _day(ts) -> date | None:
    if not ts:
        return None
    text = str(ts).strip()
    try:
        if len(text) == 10:
            return date.fromisoformat(text)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone().date() if dt.tzinfo else dt.date()


def _ts(ts) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.astimezone()


def daily_metrics(conn: sqlite3.Connection | None = None, days: int = 14, today: date | None = None) -> list[dict]:
    """One dict per local day, oldest first, for the last ``days`` days including today."""
    from jobwright.database import get_connection
    from jobwright.notify import quiet_day_dates

    conn = conn or get_connection()
    today = today or datetime.now().astimezone().date()
    span = [today - timedelta(days=i) for i in range(days - 1, -1, -1)]
    first = span[0]
    rows: dict[date, dict] = {
        d: {"date": d.isoformat(), "list_sent": 0, "quiet_note": 0, "applied_72h": 0,
            "contacts_messaged": 0, "checkin_answers": 0, "outcomes": 0, "new_jobs": Counter()}
        for d in span
    }
    since = (datetime.combine(first, datetime.min.time()).astimezone() - timedelta(days=1)).isoformat()

    listed: dict[date, set[str]] = {d: set() for d in span}
    try:
        for r in conn.execute("SELECT brief_date, job_url FROM brief_items WHERE shown = 1 AND brief_date >= ?",
                              (first.isoformat(),)):
            d = _day(r[0])
            if d in listed:
                listed[d].add(r[1])
    except sqlite3.OperationalError:
        pass  # no brief_items table yet
    for r in conn.execute(
        "SELECT url, whatsapp_notified_at, applied_at, contact_messaged_at, checkin_answered_at, "
        "discovered_at, COALESCE(NULLIF(site, ''), 'unknown') FROM jobs WHERE "
        "whatsapp_notified_at >= ? OR contact_messaged_at >= ? OR checkin_answered_at >= ? OR discovered_at >= ?",
        (since, since, since, since),
    ):
        url, notified, applied, messaged, answered, discovered, site = r
        d = _day(notified)
        if d in listed:
            listed[d].add(url)
            sent, done = _ts(notified), _ts(applied)
            if sent and done and timedelta(0) <= done - sent <= timedelta(hours=72):
                rows[d]["applied_72h"] += 1
        if (d := _day(messaged)) in rows:
            rows[d]["contacts_messaged"] += 1
        if (d := _day(answered)) in rows:
            rows[d]["checkin_answers"] += 1
        if (d := _day(discovered)) in rows:
            rows[d]["new_jobs"][site] += 1
    for d, urls in listed.items():
        rows[d]["list_sent"] = len(urls)
    for q in quiet_day_dates():
        if (d := _day(q)) in rows:
            rows[d]["quiet_note"] = 1
    marks = ", ".join("?" for _ in POST_APPLY)
    outs = ", ".join("?" for _ in OUTCOME_STAGES)
    for (at,) in conn.execute(
        f"SELECT at FROM stage_history WHERE at >= ? AND from_stage IN ({marks}) AND to_stage IN ({outs})",
        (since, *POST_APPLY, *OUTCOME_STAGES),
    ):
        if (d := _day(at)) in rows:
            rows[d]["outcomes"] += 1
    return [{**rows[d], "new_jobs": dict(rows[d]["new_jobs"].most_common())} for d in span]


def summary_line(conn: sqlite3.Connection | None = None, days: int = 7) -> str:
    """One line over the last ``days`` days for the ops brief-report."""
    data = daily_metrics(conn, days=days)
    total = Counter()
    for row in data:
        for key in ("list_sent", "quiet_note", "applied_72h", "contacts_messaged", "checkin_answers", "outcomes"):
            total[key] += row[key]
        total["new_jobs"] += sum(row["new_jobs"].values())
    lists = sum(1 for row in data if row["list_sent"])
    return (f"{days}d use: {lists} lists ({total['list_sent']} jobs), {total['quiet_note']} quiet notes, "
            f"{total['applied_72h']} applied within 72h, {total['contacts_messaged']} contacts messaged, "
            f"{total['checkin_answers']} check-in answers, {total['outcomes']} outcomes, "
            f"{total['new_jobs']} new jobs")
