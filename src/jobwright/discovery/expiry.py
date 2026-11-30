"""Keep the Backlog a small fresh pool: close old jobs nobody touched, then drop their text.

Lists only use jobs from the last 7 days and leave out postings over 10 days
old, so older Backlog jobs never matter. Two rules close a Backlog job with
outcome ``expired`` (actor ``system``, close_reason set, stage_history written
by ``advance_funnel``):

* discovered more than ``EXPIRE_DAYS`` (10) days ago, or
* still unscored (``fit_score IS NULL``) and discovered more than
  ``UNSCORED_EXPIRE_DAYS`` (3) days ago,

and only when the person never touched it: no rating or label, no notes, never
moved by a human, not added by hand, never applied, not in an apply pick or a
connector claim, and not shown in a daily list within the last ``EXPIRE_DAYS``
days. No tombstone is written, so a restored card (drag back to Backlog) stays
and discovery may find the posting again. System closes are not training labels
(labels.py counts only human closes).

``slim_closed`` then sets ``full_description`` and ``description`` to NULL on
jobs closed as ``expired`` or ``duplicate`` that nobody ever opened, keeping
title, company, url, location, salary, score, reasoning, dedupe_key and job_id.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

EXPIRE_DAYS = 10
UNSCORED_EXPIRE_DAYS = 3
CLOSE_REASON = f"expired: untouched in Backlog for {EXPIRE_DAYS}+ days"
UNSCORED_CLOSE_REASON = f"expired: not scored within {UNSCORED_EXPIRE_DAYS} days"

_CANDIDATES_SQL = """
SELECT j.url, j.job_id, j.title, j.company, j.fit_score, j.discovered_at FROM jobs j
WHERE COALESCE(j.funnel_stage, 'backlog') = 'backlog'
  AND j.discovered_at IS NOT NULL
  AND (j.discovered_at < :cutoff OR (j.fit_score IS NULL AND j.discovered_at < :unscored_cutoff))
  AND j.user_fit_score IS NULL
  AND COALESCE(TRIM(j.notes), '') = ''
  AND COALESCE(j.board_updated_by, '') != 'human'
  AND COALESCE(j.source, 'discovered') != 'manual'
  AND j.applied_at IS NULL AND COALESCE(j.applied_manually, 0) = 0
  AND j.prepare_auto_started_at IS NULL
  AND (j.whatsapp_notified_at IS NULL OR j.whatsapp_notified_at < :cutoff)
  AND NOT EXISTS (SELECT 1 FROM score_labels l WHERE l.job_url = j.url)
  AND NOT EXISTS (SELECT 1 FROM stage_history h WHERE h.job_url = j.url AND h.actor = 'human')
  AND NOT EXISTS (SELECT 1 FROM apply_picks p WHERE p.job_url = j.url)
  AND NOT EXISTS (SELECT 1 FROM submissions s WHERE s.job_url = j.url)
  AND NOT EXISTS (SELECT 1 FROM brief_items b WHERE b.job_url = j.url AND b.shown = 1
                  AND b.brief_date >= :cutoff_date)
ORDER BY j.discovered_at
"""


def find_expired(conn: sqlite3.Connection, days: int = EXPIRE_DAYS, now: datetime | None = None) -> list[dict]:
    """Backlog jobs either rule would close; each carries its ``close_reason``."""
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(_CANDIDATES_SQL, {
        "cutoff": cutoff.isoformat(),
        "unscored_cutoff": (now - timedelta(days=UNSCORED_EXPIRE_DAYS)).isoformat(),
        "cutoff_date": cutoff.date().isoformat(),
    }).fetchall()
    out = []
    for r in rows:
        job = dict(r)
        old = job["discovered_at"] < cutoff.isoformat()
        job["close_reason"] = CLOSE_REASON if old else UNSCORED_CLOSE_REASON
        out.append(job)
    return out


def close_expired(conn: sqlite3.Connection, urls_reasons: list[tuple[str, str]]) -> int:
    """Close each job as ``expired`` (system actor, restorable) with its close_reason. Commits."""
    from jobwright.database import advance_funnel

    for url, reason in urls_reasons:
        advance_funnel(url, "closed", "system", note=reason, outcome="expired", conn=conn)
        conn.execute("UPDATE jobs SET close_reason = ? WHERE url = ?", (reason, url))
    conn.commit()
    return len(urls_reasons)


def expire_stale_backlog(conn: sqlite3.Connection, *, apply: bool = False, days: int = EXPIRE_DAYS,
                         now: datetime | None = None) -> dict:
    """Preview (default) or close untouched Backlog jobs (older than ``days``, or unscored after 3 days)."""
    jobs = find_expired(conn, days=days, now=now)
    unscored = sum(1 for j in jobs if j["close_reason"] == UNSCORED_CLOSE_REASON)
    closed = close_expired(conn, [(j["url"], j["close_reason"]) for j in jobs]) if apply else 0
    if closed:
        log.info("Expiry: closed %d untouched backlog jobs (%d unscored)", closed, unscored)
    return {"candidates": len(jobs), "closed": closed, "unscored": unscored, "days": days,
            "unscored_days": UNSCORED_EXPIRE_DAYS, "applied": apply, "jobs": jobs}


# -- Slim storage -------------------------------------------------------------------------------

_SLIM_WHERE = """
FROM jobs j
WHERE j.funnel_stage = 'closed' AND j.outcome IN ('expired', 'duplicate')
  AND (j.full_description IS NOT NULL OR j.description IS NOT NULL)
  AND j.user_fit_score IS NULL
  AND COALESCE(TRIM(j.notes), '') = ''
  AND COALESCE(j.board_updated_by, '') != 'human'
  AND COALESCE(j.source, 'discovered') != 'manual'
  AND j.applied_at IS NULL AND COALESCE(j.applied_manually, 0) = 0
  AND j.whatsapp_notified_at IS NULL
  AND j.tailored_resume_path IS NULL AND j.tailored_resume_docx_path IS NULL
  AND j.cover_letter_path IS NULL AND j.cover_letter_docx_path IS NULL
  AND NOT EXISTS (SELECT 1 FROM score_labels l WHERE l.job_url = j.url)
  AND NOT EXISTS (SELECT 1 FROM stage_history h WHERE h.job_url = j.url AND h.actor = 'human')
  AND NOT EXISTS (SELECT 1 FROM apply_picks p WHERE p.job_url = j.url)
  AND NOT EXISTS (SELECT 1 FROM submissions s WHERE s.job_url = j.url)
  AND NOT EXISTS (SELECT 1 FROM brief_items b WHERE b.job_url = j.url AND b.shown = 1)
"""


def slim_closed(conn: sqlite3.Connection, *, apply: bool = False) -> dict:
    """Preview (default) or drop the description text of expired / duplicate jobs nobody opened.

    Returns ``{"rows", "mb", "applied"}``; ``mb`` is the text size freed (roughly, in MB).
    The space returns to the file only after ``jobwright ops compact``.
    """
    rows, size = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(COALESCE(j.full_description, '') AS BLOB))"
        " + LENGTH(CAST(COALESCE(j.description, '') AS BLOB))), 0) " + _SLIM_WHERE
    ).fetchone()
    if apply and rows:
        conn.execute("UPDATE jobs SET full_description = NULL, description = NULL "
                     "WHERE url IN (SELECT j.url " + _SLIM_WHERE + ")")
        conn.commit()
        log.info("Slim: dropped description text of %d closed jobs", rows)
    return {"rows": int(rows), "mb": round(int(size) / 1_000_000, 1), "applied": apply}
