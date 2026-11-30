"""Close old Backlog jobs nobody touched, so the backlog does not grow forever.

A Backlog job discovered more than ``EXPIRE_DAYS`` (21) days ago closes with
outcome ``expired`` (actor ``system``, close_reason set, stage_history
written by ``advance_funnel``) when the person never touched it: no rating, no
notes, never moved by a human, not added by hand, never applied, not in an
apply pick or a connector claim, and not shown in a daily list within the last
21 days. No tombstone is written, so a restored card (drag back to Backlog)
stays and discovery may find the posting again. System closes are not
training labels (labels.py counts only human closes).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

EXPIRE_DAYS = 21
CLOSE_REASON = f"expired: untouched in Backlog for {EXPIRE_DAYS}+ days"

_CANDIDATES_SQL = """
SELECT j.url, j.job_id, j.title, j.company, j.fit_score, j.discovered_at FROM jobs j
WHERE COALESCE(j.funnel_stage, 'backlog') = 'backlog'
  AND j.discovered_at IS NOT NULL AND j.discovered_at < :cutoff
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
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=days)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(_CANDIDATES_SQL, {"cutoff": cutoff.isoformat(),
                                          "cutoff_date": cutoff.date().isoformat()}).fetchall()
    return [dict(r) for r in rows]


def expire_stale_backlog(conn: sqlite3.Connection, *, apply: bool = False, days: int = EXPIRE_DAYS,
                         now: datetime | None = None) -> dict:
    """Preview (default) or close untouched Backlog jobs older than ``days``."""
    from jobwright.database import advance_funnel

    jobs = find_expired(conn, days=days, now=now)
    closed = 0
    if apply:
        for job in jobs:
            advance_funnel(job["url"], "closed", "system", note=CLOSE_REASON, outcome="expired", conn=conn)
            conn.execute("UPDATE jobs SET close_reason = ? WHERE url = ?", (CLOSE_REASON, job["url"]))
            closed += 1
        conn.commit()
        if closed:
            log.info("Expiry: closed %d untouched backlog jobs older than %d days", closed, days)
    return {"candidates": len(jobs), "closed": closed, "days": days, "applied": apply, "jobs": jobs}
