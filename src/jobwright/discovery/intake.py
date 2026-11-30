"""Daily intake cap: one discover run adds at most ``max_new_per_run()`` Backlog jobs.

Indeed and LinkedIn searches add about 500 jobs a day and very few score 7+,
so after discover the run's new Backlog jobs are ranked without an LLM (title
words matching the person's search queries and target role, then location fit,
then newest) and only the best ``JOBWRIGHT_MAX_NEW_PER_RUN`` (default 150) stay.
The rest close at once with outcome ``expired`` and close_reason
``over the daily intake cap``: their url and dedupe_key stay in the table, so
discovery does not bring them back, and ``expiry.slim_closed`` drops their text.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3

log = logging.getLogger(__name__)

DEFAULT_MAX_NEW_PER_RUN = 150
CAP_REASON = "over the daily intake cap"

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset({"a", "an", "and", "the", "of", "for", "in", "to", "with", "or", "at", "on", "i", "ii", "iii"})


def max_new_per_run() -> int:
    try:
        return max(0, int(os.environ.get("JOBWRIGHT_MAX_NEW_PER_RUN", DEFAULT_MAX_NEW_PER_RUN)))
    except ValueError:
        return DEFAULT_MAX_NEW_PER_RUN


def _words(text: str | None) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def title_match(title: str | None, targets: list[set[str]]) -> float:
    """Best share of one target's words found in the title (0..1)."""
    words = _words(title)
    if not words:
        return 0.0
    return max((len(t & words) / len(t) for t in targets if t), default=0.0)


def _targets(search_cfg: dict, profile: dict) -> list[set[str]]:
    targets = [_words(q.get("query") if isinstance(q, dict) else q) for q in search_cfg.get("queries") or []]
    role = (profile.get("experience") or {}).get("target_role") or profile.get("target_role")
    if role:
        targets.append(_words(role))
    return [t for t in targets if t]


def rank_new_jobs(jobs: list[dict], search_cfg: dict, profile: dict) -> list[dict]:
    """Jobs ordered best first: title match, then location fit, then newest."""
    from jobwright.config import load_location_filters
    from jobwright.discovery.location import location_ok, remote_scope

    targets = _targets(search_cfg, profile)
    accept, reject = load_location_filters(search_cfg)
    remote_any = remote_scope(search_cfg) == "any"

    def key(job: dict) -> tuple:
        loc = 1 if location_ok(job.get("location"), accept, reject, remote_any=remote_any) else 0
        return (round(title_match(job.get("title"), targets), 3), loc, job.get("discovered_at") or "")

    return sorted(jobs, key=key, reverse=True)


def cap_new_jobs(conn: sqlite3.Connection, since: str, *, limit: int | None = None,
                 search_cfg: dict | None = None, profile: dict | None = None) -> dict:
    """Close this run's new Backlog jobs beyond ``limit`` (keeps the best). Returns ``{kept, capped, limit}``."""
    from jobwright.discovery.expiry import close_expired

    limit = max_new_per_run() if limit is None else limit
    conn.row_factory = sqlite3.Row
    jobs = [dict(r) for r in conn.execute(
        "SELECT url, title, location, discovered_at FROM jobs "
        "WHERE discovered_at >= ? AND COALESCE(funnel_stage, 'backlog') = 'backlog' "
        "AND COALESCE(source, 'discovered') != 'manual' AND COALESCE(board_updated_by, '') != 'human' "
        "AND fit_score IS NULL AND user_fit_score IS NULL",
        (since,),
    ).fetchall()]
    if len(jobs) <= limit:
        return {"kept": len(jobs), "capped": 0, "limit": limit}
    if search_cfg is None or profile is None:
        search_cfg, profile = _load_inputs(search_cfg, profile)
    ranked = rank_new_jobs(jobs, search_cfg, profile)
    over = ranked[limit:]
    close_expired(conn, [(j["url"], CAP_REASON) for j in over])
    log.info("Intake cap: kept %d new jobs, closed %d over the cap", limit, len(over))
    return {"kept": limit, "capped": len(over), "limit": limit}


def _load_inputs(search_cfg: dict | None, profile: dict | None) -> tuple[dict, dict]:
    from jobwright.config import load_profile, load_search_config

    if search_cfg is None:
        search_cfg = load_search_config()
    if profile is None:
        try:
            profile = load_profile()
        except FileNotFoundError:
            profile = {}
    return search_cfg, profile
