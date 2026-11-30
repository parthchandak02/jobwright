"""Kanban board endpoints."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from jobwright.web.jobkeys import resolve_job_key
from jobwright.database import (
    CLOSED_OUTCOMES,
    FUNNEL_STAGES,
    advance_funnel,
    get_connection,
    get_job_by_id,
    job_id_for_url,
)
from jobwright.enrichment.sponsorship import derive_sponsorship_status
from jobwright.scoring.materials_format import generated_material_exists
from jobwright.web.txguard import TxGuardRoute

router = APIRouter(prefix="/api", tags=["board"], route_class=TxGuardRoute)


def _derive_work_model(location: str | None, description: str | None = None) -> str | None:
    text = " ".join(part for part in (location, description) if part).lower()
    if "hybrid" in text:
        return "hybrid"
    if "remote" in text or "work from home" in text or "wfh" in text:
        return "remote"
    if location:
        return "onsite"
    return None


def _effective_fit_score(d: dict) -> int | None:
    user_score = d.get("user_fit_score")
    if user_score is not None:
        return int(user_score)
    ai_score = d.get("fit_score")
    return int(ai_score) if ai_score is not None else None


def _gates(d: dict) -> dict:
    try:
        return json.loads(d.get("score_gates") or "{}") or {}
    except (TypeError, ValueError):
        return {}


def _duplicate_of(job_id: str | None) -> dict | None:
    if not job_id:
        return None
    row = get_connection().execute(
        "SELECT title, company FROM jobs WHERE job_id = ?", (job_id,)
    ).fetchone()
    return {
        "job_id": job_id,
        "title": row["title"] if row else None,
        "company": row["company"] if row else None,
    }


def _followup_fields(d: dict, days: int | None) -> dict:
    from jobwright.followups import followup_state, last_stage_change, resolve_days

    empty = {"followup_due": False, "applied_days_ago": None, "followup_due_at": None}
    if (d.get("funnel_stage") or "backlog") != "applied":
        return empty
    last = d["last_stage_at"] if "last_stage_at" in d else last_stage_change(get_connection(), d.get("url"))
    return followup_state(d, last, resolve_days(days)) or empty


def _checkin_fields(d: dict) -> dict:
    from jobwright.followups import checkin_state

    state = checkin_state(d)
    return {"checkin_open": state["checkin_open"], "checkin_offer_no_response": state["checkin_offer_no_response"]}


def _row_to_card(row, followup_days: int | None = None) -> dict:
    d = dict(row)
    gates = _gates(d)
    if gates:
        # v2 scores store plain reasoning (no legacy "keywords\n" prefix).
        reasoning = ["", d.get("score_reasoning") or ""]
    else:
        reasoning = (d.get("score_reasoning") or "").split("\n", 1)
    user_rationale = (d.get("user_score_rationale") or "").strip()
    url = d.get("url")
    from jobwright.enrichment.detail import _is_permanent_failure

    is_dead = _is_permanent_failure(d.get("detail_error"))
    return {
        "url": url,
        "job_id": job_id_for_url(url) if url else None,
        "whatsapp_notified_at": d.get("whatsapp_notified_at"),
        "prepare_auto_started_at": d.get("prepare_auto_started_at"),
        "title": d.get("title"),
        "company": d.get("company") or d.get("site"),
        "site": d.get("site"),
        "location": d.get("location"),
        "salary": d.get("salary"),
        "work_model": _derive_work_model(d.get("location")),
        "sponsorship_status": d.get("sponsorship_status")
        or derive_sponsorship_status(d.get("full_description") or d.get("description")),
        "fit_score": _effective_fit_score(d),
        "ai_fit_score": d.get("fit_score"),
        "user_fit_score": d.get("user_fit_score"),
        "user_score_rationale": user_rationale or None,
        "user_score_at": d.get("user_score_at"),
        "score_user_modified": d.get("user_fit_score") is not None,
        "keywords": reasoning[0][:120] if reasoning else "",
        "reasoning": reasoning[1][:600] if len(reasoning) > 1 else "",
        "score_confidence": d.get("score_confidence"),
        "score_tier": d.get("score_tier"),
        "score_model": d.get("score_model"),
        "dealbreakers": gates.get("dealbreakers") or [],
        "concerns": gates.get("concerns") or [],
        "score_caps": gates.get("caps") or [],
        "location_ok": gates.get("location_ok"),
        "seniority": gates.get("seniority"),
        "close_reason": d.get("close_reason"),
        "duplicate_of": _duplicate_of(d.get("duplicate_of")),
        "funnel_stage": d.get("funnel_stage") or "backlog",
        "outcome": d.get("outcome"),
        "is_dead": is_dead,
        "source": d.get("source") or "discovered",
        "applied_manually": bool(d.get("applied_manually")),
        "applied_at": d.get("applied_at"),
        "first_response_at": d.get("first_response_at"),
        "follow_up_at": d.get("follow_up_at"),
        "followed_up_at": d.get("followed_up_at"),
        **_followup_fields(d, followup_days),
        **_checkin_fields(d),
        "checkin_answer": d.get("checkin_answer"),
        "checkin_answered_at": d.get("checkin_answered_at"),
        "contact_messaged_at": d.get("contact_messaged_at"),
        "notes": d.get("notes"),
        "board_updated_by": d.get("board_updated_by"),
        "board_updated_at": d.get("board_updated_at"),
        "board_position": d.get("board_position"),
        "has_resume": generated_material_exists(
            d.get("tailored_resume_path"), d.get("tailored_resume_docx_path")
        ),
        "has_cover": generated_material_exists(
            d.get("cover_letter_path"), d.get("cover_letter_docx_path")
        ),
        "application_url": d.get("application_url") or d.get("url"),
        "discovered_at": d.get("discovered_at"),
        "apply_status": d.get("apply_status"),
        # Claude filled the form and handed it back (record_submission needs_human): what's left for the person.
        "needs_you": (d.get("apply_error") or "")[len("needs you:"):].strip() or "Finish and submit"
        if (d.get("apply_error") or "").startswith("needs you") and d.get("funnel_stage") not in ("applied", "closed")
        else None,
    }


CLOSED_ON_BOARD = 150
# Backlog can hold thousands of jobs (one profile reached ~9,000); sending them all crashed
# phone browsers (13.5 MB JSON, ~240k DOM nodes). The board gets the best few hundred, recent
# WhatsApp list jobs first; search (GET /api/search) still reaches every job.
BACKLOG_ON_BOARD = 300

# Default lane order before hand placement: best match first (open lanes),
# most recently touched first (closed).
_OPEN_ORDER = "ORDER BY COALESCE(user_fit_score, fit_score) DESC NULLS LAST, discovered_at DESC"
_CLOSED_ORDER = "ORDER BY COALESCE(board_updated_at, discovered_at) DESC"


def _by_position(items: list, position) -> list:
    """Stable sort: unplaced (NULL position) cards keep the default order on top,
    hand-placed cards follow in their saved order."""
    return sorted(items, key=lambda it: (position(it) is not None, position(it) or 0))


def _lane_urls(conn, stage: str) -> list[str]:
    """Every url in a lane, in the order the board shows it."""
    if stage == "closed":
        sql = f"SELECT url, board_position FROM jobs WHERE funnel_stage = 'closed' {_CLOSED_ORDER}"
        rows = conn.execute(sql).fetchall()
    else:
        sql = (
            "SELECT url, board_position FROM jobs WHERE COALESCE(funnel_stage, 'backlog') = ? "
            f"{_OPEN_ORDER}"
        )
        rows = conn.execute(sql, (stage,)).fetchall()
    return [r["url"] for r in _by_position(rows, lambda r: r["board_position"])]


def _save_lane_order(conn, stage: str, first: list[str]) -> list[str]:
    """Number a lane 0..n-1: ``first`` (urls in this lane) on top in that order,
    every other card in the lane after it in its current order.

    Only ``board_position`` is written: a hand reorder is not a lane change, so
    ``board_updated_by`` (the agent's anti-clobber flag) is left alone.
    """
    lane = _lane_urls(conn, stage)
    in_lane = set(lane)
    head: list[str] = []
    for url in first:
        if url in in_lane and url not in head:
            head.append(url)
    taken = set(head)
    order = head + [u for u in lane if u not in taken]
    conn.executemany(
        "UPDATE jobs SET board_position = ? WHERE url = ?",
        [(i, url) for i, url in enumerate(order)],
    )
    return order


# Long text the board cards never show. The descriptions are only needed for
# the sponsorship fallback, i.e. when sponsorship_status was never stored.
_BOARD_HEAVY = {"full_description", "description"}


def _board_columns(conn) -> str:
    """Column list for board cards: everything but the job descriptions."""
    names = [r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()]
    cols = [f'"{n}"' for n in names if n not in _BOARD_HEAVY]
    cols += [f'CASE WHEN sponsorship_status IS NULL THEN "{n}" END AS "{n}"' for n in names if n in _BOARD_HEAVY]
    return ", ".join(cols)


@router.get("/board")
def get_board() -> dict:
    """Open jobs: every card past Backlog, the best ``BACKLOG_ON_BOARD`` Backlog cards and the newest closed ones."""
    from jobwright.followups import LAST_CHANGE_SQL, resolve_days

    conn = get_connection()
    days = resolve_days(None)
    cols = _board_columns(conn)
    rows = conn.execute(
        f"SELECT {cols}, {LAST_CHANGE_SQL} AS last_stage_at FROM jobs "
        "WHERE COALESCE(funnel_stage, 'backlog') NOT IN ('closed', 'backlog') "
        f"{_OPEN_ORDER}"
    ).fetchall()
    backlog = conn.execute(
        f"SELECT {cols}, {LAST_CHANGE_SQL} AS last_stage_at FROM jobs "
        "WHERE COALESCE(funnel_stage, 'backlog') = 'backlog' "
        "ORDER BY (whatsapp_notified_at IS NOT NULL AND whatsapp_notified_at >= datetime('now', '-14 days')) DESC, "
        "COALESCE(user_fit_score, fit_score) DESC NULLS LAST, discovered_at DESC LIMIT ?",
        (BACKLOG_ON_BOARD,),
    ).fetchall()
    backlog_total = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE COALESCE(funnel_stage, 'backlog') = 'backlog'"
    ).fetchone()[0]
    closed = conn.execute(
        f"SELECT {cols} FROM jobs WHERE funnel_stage = 'closed' {_CLOSED_ORDER} LIMIT ?",
        (CLOSED_ON_BOARD,),
    ).fetchall()
    closed_total = conn.execute("SELECT COUNT(*) FROM jobs WHERE funnel_stage = 'closed'").fetchone()[0]
    columns = {stage: [] for stage in FUNNEL_STAGES}
    for row in [*rows, *backlog, *closed]:
        card = _row_to_card(row, days)
        stage = card["funnel_stage"] if card["funnel_stage"] in columns else "backlog"
        columns[stage].append(card)
    for stage, cards in columns.items():
        columns[stage] = _by_position(cards, lambda c: c["board_position"])
    stage_counts = {stage: len(cards) for stage, cards in columns.items()}
    stage_counts["closed"] = closed_total
    stage_counts["backlog"] = backlog_total
    return {
        "stages": list(FUNNEL_STAGES),
        "columns": columns,
        "total": sum(len(v) for v in columns.values()),
        "closed_total": closed_total,
        "backlog_total": backlog_total,
        "stage_counts": stage_counts,
    }


# Global search (Cmd/Ctrl+F): every job, closed ones included, across the text people remember.
# Weight = where a word was found; a job must contain every word somewhere.
_SEARCH_FIELDS = (("title", 8), ("company", 6), ("location", 2), ("notes", 2), ("close_reason", 1))
_SEARCH_LONG = ("full_description", "description")
SEARCH_LIMIT = 30


def _snippet(text: str, term: str, width: int = 60) -> str:
    """A short window of ``text`` around the first ``term`` (single spaces, ellipses at cut ends)."""
    flat = " ".join(text.split())
    i = flat.lower().find(term)
    if i < 0:
        return ""
    start = max(0, i - width)
    end = min(len(flat), i + len(term) + width)
    return ("…" if start else "") + flat[start:end].strip() + ("…" if end < len(flat) else "")


def _like(term: str) -> str:
    return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


@router.get("/search")
def search_jobs(q: str = "", limit: int = SEARCH_LIMIT) -> dict:
    """Jobs matching every word of ``q`` in title, company, place, notes or description."""
    terms = [t for t in q.lower().split() if t][:8]
    if not terms:
        return {"query": q, "results": [], "total": 0}
    limit = max(1, min(limit, 100))
    fields = [f for f, _ in _SEARCH_FIELDS] + list(_SEARCH_LONG)
    any_field = " OR ".join(f"LOWER(COALESCE({f}, '')) LIKE ? ESCAPE '\\'" for f in fields)
    where = " AND ".join(f"({any_field})" for _ in terms)
    params = [_like(t) for t in terms for _ in fields]
    conn = get_connection()
    rows = conn.execute(
        "SELECT url, job_id, title, company, location, notes, close_reason, full_description, description, "
        "funnel_stage, outcome, fit_score, user_fit_score, board_updated_at, discovered_at "
        f"FROM jobs WHERE {where}",
        params,
    ).fetchall()
    hits = []
    for row in rows:
        d = dict(row)
        weight = 0.0
        snippet = ""
        for term in terms:
            best = 0.0
            for field, w in _SEARCH_FIELDS:
                value = (d.get(field) or "").lower()
                if term in value:
                    # A word that starts the field or a word in it counts more than a fragment.
                    bonus = 1.5 if value.startswith(term) or f" {term}" in value else 1.0
                    best = max(best, w * bonus)
            if best == 0.0:
                best = 0.5
                if not snippet:
                    long_text = d.get("full_description") or d.get("description") or ""
                    snippet = _snippet(long_text, term)
            if not snippet and best <= 2 and term in (d.get("notes") or "").lower():
                snippet = _snippet(d["notes"], term)
            weight += best
        stage = d.get("funnel_stage") or "backlog"
        hits.append(
            {
                "job_id": d.get("job_id") or job_id_for_url(d["url"]),
                "url": d["url"],
                "title": d.get("title"),
                "company": d.get("company"),
                "location": d.get("location"),
                "funnel_stage": stage,
                "outcome": d.get("outcome"),
                "fit_score": _effective_fit_score(d),
                "snippet": snippet or None,
                "_rank": (
                    -weight,
                    stage == "closed",
                    -(_effective_fit_score(d) or 0),
                ),
                "_touched": d.get("board_updated_at") or d.get("discovered_at") or "",
            }
        )
    # Newest activity first among equals: sort by time, then (stably) by rank.
    hits.sort(key=lambda h: h["_touched"], reverse=True)
    hits.sort(key=lambda h: h["_rank"])
    for h in hits:
        del h["_rank"], h["_touched"]
    return {"query": q, "results": hits[:limit], "total": len(hits)}


class ReorderBody(BaseModel):
    stage: str
    job_ids: list[str]


@router.post("/board/reorder")
def reorder_lane(body: ReorderBody) -> dict:
    """Save the hand-made card order of one lane (top first).

    ``job_ids`` are job ids (or urls). Keys not in ``stage`` are ignored (the
    card may have moved meanwhile); cards in the lane that are not listed keep
    their relative order below the listed ones.
    """
    if body.stage not in FUNNEL_STAGES:
        raise HTTPException(400, f"Invalid stage: {body.stage}")
    conn = get_connection()
    urls: list[str] = []
    for key in body.job_ids:
        try:
            urls.append(resolve_job_key(key))
        except HTTPException:
            continue
    order = _save_lane_order(conn, body.stage, urls)
    conn.commit()
    return {"stage": body.stage, "job_ids": [job_id_for_url(u) for u in order]}


@router.get("/jobs/by-id/{job_id}")
def get_job_by_short_id(job_id: str) -> dict:
    """Resolve a card by its deep-link short id (blake2b of the url)."""
    row = get_job_by_id(job_id)
    if row is None:
        raise HTTPException(404, "Job not found")
    return _row_to_card(row)


class MoveBody(BaseModel):
    to_stage: str
    note: str | None = None
    outcome: str | None = None
    close_reason: str | None = None
    reasons: list[str] | None = None
    # Index in the target lane (0 = top). Omitted: the card goes to the top of
    # the unplaced cards (default order).
    position: int | None = None


def _validate_move(to_stage: str, outcome: str | None) -> None:
    if to_stage not in FUNNEL_STAGES:
        raise HTTPException(400, f"Invalid stage: {to_stage}")
    if outcome is not None and outcome not in CLOSED_OUTCOMES:
        raise HTTPException(400, f"Invalid outcome: {outcome}")
    if to_stage == "closed" and not outcome:
        raise HTTPException(400, "outcome required when closing a job")


def _apply_move(conn, url: str, body: MoveBody, label_source: str = "dismiss") -> tuple[str | None, int | None]:
    """One human lane change, exactly as the board does it; does not commit.

    Shared by the single move and the bulk endpoint so both follow the same
    rules: ``advance_funnel`` as ``human`` (the anti-clobber flag), apply stamps
    set or undone, lane position, close reason, and a "Not for me" label when
    the job was dismissed with reasons before applying and never rated.
    Reopening a closed job clears its outcome and close reason (``advance_funnel``). Moving to Applied marks it applied by hand only if it
    was not applied already, so an agent apply keeps its flag.
    Returns ``(from_stage, label_id)``; ``label_id`` is the "Not for me" label
    this move recorded, if any.
    """
    applied_manually = None
    restore_applied = False
    if body.to_stage == "applied":
        prior = conn.execute(
            "SELECT applied_at, undone_applied_at, undone_applied_manually FROM jobs WHERE url = ?", (url,)
        ).fetchone()
        if prior is not None and prior["applied_at"] is None and prior["undone_applied_at"]:
            last = conn.execute(
                "SELECT from_stage FROM stage_history WHERE job_url = ? ORDER BY id DESC LIMIT 1", (url,)
            ).fetchone()
            # Straight back to Applied (Undo / drag back): the original stamps return.
            restore_applied = last is not None and last["from_stage"] == "applied"
        if restore_applied:
            applied_manually = bool(prior["undone_applied_manually"])
        elif prior is None or prior["applied_at"] is None:
            applied_manually = True
    try:
        from_stage = advance_funnel(
            url,
            body.to_stage,
            "human",
            note=body.note,
            outcome=body.outcome if body.to_stage == "closed" else None,
            applied_manually=applied_manually,
            conn=conn,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if body.to_stage == "applied":
        now = datetime.now(UTC).isoformat()
        conn.execute(
            "UPDATE jobs SET applied_at = COALESCE(applied_at, CASE WHEN ? THEN undone_applied_at END, ?), "
            "apply_status = COALESCE(apply_status, 'applied'), "
            "undone_applied_at = NULL, undone_applied_manually = NULL WHERE url = ?",
            (1 if restore_applied else 0, now, url),
        )
    elif from_stage == "applied" and body.to_stage in ("backlog", "prepare"):
        # Human correcting an accidental "Applied": undo the apply stamps, but
        # keep them aside so moving straight back restores the original date
        # (follow-up timing) and who applied.
        conn.execute(
            "UPDATE jobs SET undone_applied_at = applied_at, undone_applied_manually = applied_manually, "
            "applied_at = NULL, applied_manually = 0, "
            "apply_status = CASE WHEN apply_status = 'applied' THEN NULL ELSE apply_status END WHERE url = ?",
            (url,),
        )
    if body.position is not None:
        lane = [u for u in _lane_urls(conn, body.to_stage) if u != url]
        lane.insert(max(0, min(body.position, len(lane))), url)
        _save_lane_order(conn, body.to_stage, lane)
    label_id = None
    if body.to_stage == "closed":
        reasons = [r.strip() for r in (body.reasons or []) if r and r.strip()]
        reason_text = (body.close_reason or "").strip() or ", ".join(reasons)
        if reason_text:
            conn.execute("UPDATE jobs SET close_reason = ? WHERE url = ?", (reason_text, url))
        row = conn.execute("SELECT applied_at, user_fit_score FROM jobs WHERE url = ?", (url,)).fetchone()
        never_applied = row["applied_at"] is None and from_stage in ("backlog", "prepare")
        if never_applied and row["user_fit_score"] is None and (reasons or reason_text) \
                and body.outcome == "not_interested":
            from jobwright.labels import record_label

            label_id = record_label(
                url, 2, rationale=reason_text, reasons=reasons, source=label_source, conn=conn, commit=False
            )
    return from_stage, label_id


@router.post("/jobs/{url:path}/move")
def move_job(url: str, body: MoveBody) -> dict:
    url = resolve_job_key(url)
    _validate_move(body.to_stage, body.outcome)

    conn = get_connection()
    exists = conn.execute("SELECT 1 FROM jobs WHERE url = ?", (url,)).fetchone()
    if not exists:
        raise HTTPException(404, "Job not found")

    try:
        from_stage, _ = _apply_move(conn, url, body)
    except Exception:
        conn.rollback()
        raise
    conn.commit()

    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    return {"from_stage": from_stage, "job": _row_to_card(row)}


BULK_MAX = 500


class BulkRestore(BaseModel):
    """What an Undo puts back for one job (values from before the bulk action)."""

    # The dismiss label the bulk close recorded (its ``label_id``): cleared so
    # the scorer is not trained on a decision the person took back.
    label_id: int | None = None
    # Re-closing: the close reason the job had.
    close_reason: str | None = None
    # Back to Applied: the original apply stamps.
    applied_at: str | None = None
    applied_manually: bool | None = None


class BulkBody(BaseModel):
    job_ids: list[str]
    # "move" = lane change to ``stage``; "close" = Closed with ``outcome``
    # (default "not_interested", i.e. "Not for me") and optional reasons.
    action: Literal["move", "close"]
    stage: str | None = None
    outcome: str | None = None
    reasons: list[str] | None = None
    note: str | None = None
    # Undo of an earlier bulk action, per job id: what to put back besides the lane.
    restore: dict[str, BulkRestore] | None = None


def _clear_own_dismiss_label(conn, url: str, label_id: int) -> bool:
    """Clear the "Not for me" label a bulk close recorded, only if it is still
    the job's latest label (append-only: a "cleared" marker row). A rating made
    since, or a label someone else recorded, is left alone."""
    row = conn.execute(
        "SELECT id, source, verdict FROM score_labels WHERE job_url = ? ORDER BY id DESC LIMIT 1", (url,)
    ).fetchone()
    if row is None or row["id"] != label_id or row["source"] not in ("dismiss", "bulk_dismiss") or row["verdict"] == "cleared":
        return False
    from jobwright.labels import clear_label

    clear_label(url, conn=conn, commit=False)
    return True


@router.post("/jobs/bulk")
def bulk_jobs(body: BulkBody) -> dict:
    """Move or close many cards at once (table selection), in one transaction.

    Each job goes through the same ``_apply_move`` as the single move, so stage
    history, apply stamps, the human anti-clobber flag and "Not for me" labels
    match one-by-one moves. Unknown ids are reported per id, not fatal.
    """
    if not body.job_ids:
        raise HTTPException(400, "job_ids is empty")
    if len(body.job_ids) > BULK_MAX:
        raise HTTPException(400, f"At most {BULK_MAX} jobs at a time")
    if body.action == "close":
        to_stage, outcome = "closed", body.outcome or "not_interested"
    else:
        if not body.stage:
            raise HTTPException(400, "stage required for move")
        if body.stage == "closed":
            raise HTTPException(400, "Use action 'close' to close jobs")
        to_stage, outcome = body.stage, None
    _validate_move(to_stage, outcome)
    move = MoveBody(
        to_stage=to_stage,
        outcome=outcome,
        reasons=body.reasons if body.action == "close" else None,
        close_reason=body.note if body.action == "close" else None,
    )

    conn = get_connection()
    results: list[dict] = []
    done: list[str] = []
    seen: set[str] = set()
    try:
        for key in body.job_ids:
            try:
                url = resolve_job_key(key)
            except HTTPException:
                results.append({"job_id": key, "ok": False, "error": "not_found"})
                continue
            if url in seen:
                continue
            seen.add(url)
            if conn.execute("SELECT 1 FROM jobs WHERE url = ?", (url,)).fetchone() is None:
                results.append({"job_id": key, "ok": False, "error": "not_found"})
                continue
            from_stage, label_id = _apply_move(conn, url, move, label_source="bulk_dismiss")
            job_id = job_id_for_url(url)
            item = (body.restore or {}).get(key) or (body.restore or {}).get(job_id)
            cleared = False
            if item is not None:
                if item.label_id is not None and body.action == "move":
                    cleared = _clear_own_dismiss_label(conn, url, item.label_id)
                if to_stage == "closed" and item.close_reason:
                    conn.execute("UPDATE jobs SET close_reason = ? WHERE url = ?", (item.close_reason, url))
                if to_stage == "applied" and item.applied_at:
                    conn.execute(
                        "UPDATE jobs SET applied_at = ?, applied_manually = COALESCE(?, applied_manually) "
                        "WHERE url = ?",
                        (item.applied_at, None if item.applied_manually is None else int(item.applied_manually),
                         url),
                    )
            results.append({
                "job_id": job_id,
                "ok": True,
                "from_stage": from_stage,
                "to_stage": to_stage,
                "labeled": label_id is not None,
                "label_id": label_id,
                "label_cleared": cleared,
            })
            done.append(url)
    except Exception:
        conn.rollback()
        raise
    conn.commit()

    from jobwright.followups import LAST_CHANGE_SQL, resolve_days

    days = resolve_days(None)
    jobs = []
    for url in done:
        row = conn.execute(f"SELECT *, {LAST_CHANGE_SQL} AS last_stage_at FROM jobs WHERE url = ?", (url,)).fetchone()
        jobs.append(_row_to_card(row, days))
    return {
        "action": body.action,
        "to_stage": to_stage,
        "updated": len(done),
        "results": results,
        "jobs": jobs,
    }


class PatchBody(BaseModel):
    notes: str | None = None
    follow_up_at: str | None = None
    outcome: str | None = None
    title: str | None = None
    company: str | None = None
    user_fit_score: int | None = None
    user_score_rationale: str | None = None
    user_score_reasons: list[str] | None = None
    clear_user_score: bool = False
    close_reason: str | None = None
    # Employer apply link that Open posting uses; "" clears it back to the listing URL.
    application_url: str | None = None


@router.patch("/jobs/{url:path}")
def patch_job(url: str, body: PatchBody, request: Request = None) -> dict:  # type: ignore[assignment]
    url = resolve_job_key(url)
    conn = get_connection()
    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    if not row:
        raise HTTPException(404, "Job not found")

    sets: list[str] = []
    params: list = []
    if body.notes is not None:
        sets.append("notes = ?")
        params.append(body.notes)
    if body.follow_up_at is not None:
        sets.append("follow_up_at = ?")
        params.append(body.follow_up_at or None)
    if body.outcome is not None:
        if body.outcome and body.outcome not in CLOSED_OUTCOMES:
            raise HTTPException(400, f"Invalid outcome: {body.outcome}")
        sets.append("outcome = ?")
        params.append(body.outcome or None)
    if body.title is not None:
        sets.append("title = ?")
        params.append(body.title)
    if body.company is not None:
        sets.append("company = ?")
        params.append(body.company)
    if body.close_reason is not None:
        sets.append("close_reason = ?")
        params.append(body.close_reason.strip() or None)
    if body.application_url is not None:
        from urllib.parse import urlsplit

        from jobwright.apply.ats import ats_family
        from jobwright.web.routers.jobs import _http_url

        value = _http_url(body.application_url, "application_url")
        host = (urlsplit(value).hostname or "").lower() if value else ""
        if host in ("linkedin.com", "lnkd.in") or host.endswith(".linkedin.com"):
            raise HTTPException(400, "That is a LinkedIn link. Paste the employer's own application page.")
        sets.append("application_url = ?, application_url_source = ?, application_ats = ?")
        params.extend([value, "dashboard" if value else None, ats_family(value) if value else None])
    label_change = None
    if body.clear_user_score:
        label_change = ("clear", None, "", [])
    elif body.user_fit_score is not None:
        if not (1 <= body.user_fit_score <= 10):
            raise HTTPException(400, "user_fit_score must be between 1 and 10")
        rationale = (body.user_score_rationale or "").strip()
        reasons = [r for r in (body.user_score_reasons or []) if isinstance(r, str) and r.strip()]
        if not rationale and not reasons:
            raise HTTPException(400, "Add a reason (chip or note) when setting a score")
        label_change = ("set", body.user_fit_score, rationale, reasons)

    if sets:
        now = datetime.now(UTC).isoformat()
        sets.extend(["board_updated_by = ?", "board_updated_at = ?"])
        params.extend(["human", now, url])
        conn.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE url = ?", params)
        conn.commit()

    if label_change is not None:
        from jobwright.labels import clear_label, record_label

        kind, score, rationale, reasons = label_change
        actor = getattr(getattr(request, "state", None), "identity", None)
        actor_email = getattr(actor, "email", None) or None
        if kind == "clear":
            clear_label(url, actor=actor_email, conn=conn)
        else:
            text = rationale or ", ".join(reasons)
            record_label(url, score, rationale=text, reasons=reasons, source="dashboard", actor=actor_email, conn=conn)

    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    return _row_to_card(row)


@router.post("/jobs/{url:path}/response")
def mark_response(url: str) -> dict:
    """Stamp first_response_at (got a reply) without changing lane."""
    url = resolve_job_key(url)
    conn = get_connection()
    row = conn.execute("SELECT first_response_at FROM jobs WHERE url = ?", (url,)).fetchone()
    if not row:
        raise HTTPException(404, "Job not found")
    now = datetime.now(UTC).isoformat()
    if not row["first_response_at"]:
        conn.execute(
            "UPDATE jobs SET first_response_at = ?, board_updated_by = 'human', "
            "board_updated_at = ? WHERE url = ?",
            (now, now, url),
        )
        conn.commit()
    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    return _row_to_card(row)


@router.delete("/jobs/{url:path}/response")
def clear_response(url: str) -> dict:
    url = resolve_job_key(url)
    conn = get_connection()
    exists = conn.execute("SELECT 1 FROM jobs WHERE url = ?", (url,)).fetchone()
    if not exists:
        raise HTTPException(404, "Job not found")
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "UPDATE jobs SET first_response_at = NULL, board_updated_by = 'human', "
        "board_updated_at = ? WHERE url = ?",
        (now, url),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    return _row_to_card(row)


class FollowupBody(BaseModel):
    action: str


@router.post("/jobs/{url:path}/followup")
def followup(url: str, body: FollowupBody) -> dict:
    """"Followed up" snoozes the reminder; "No response" closes the job."""
    from jobwright.followups import record_followed_up, record_no_response

    url = resolve_job_key(url)
    conn = get_connection()
    row = conn.execute("SELECT funnel_stage FROM jobs WHERE url = ?", (url,)).fetchone()
    if not row:
        raise HTTPException(404, "Job not found")
    if row["funnel_stage"] != "applied":
        raise HTTPException(400, "Only applied jobs have follow-ups")
    if body.action == "followed_up":
        record_followed_up(url, conn=conn)
    elif body.action == "no_response":
        record_no_response(url, conn=conn)
    else:
        raise HTTPException(400, "action must be followed_up or no_response")
    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    return _row_to_card(row)


class CheckinBody(BaseModel):
    answer: Literal["interview", "rejected", "nothing_yet", "no_response"]


@router.post("/jobs/{url:path}/checkin")
def checkin(url: str, body: CheckinBody) -> dict:
    """Outcome check-in ("Heard back?"): Interview, They said no, Nothing yet, No response."""
    from jobwright.followups import record_checkin

    url = resolve_job_key(url)
    conn = get_connection()
    row = conn.execute("SELECT funnel_stage FROM jobs WHERE url = ?", (url,)).fetchone()
    if not row:
        raise HTTPException(404, "Job not found")
    if row["funnel_stage"] != "applied":
        raise HTTPException(400, "Only applied jobs have check-ins")
    record_checkin(url, body.answer, conn=conn)
    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    return _row_to_card(row)


class MessagedBody(BaseModel):
    undo: bool = False


@router.post("/jobs/{url:path}/contact-messaged")
def contact_messaged(url: str, body: MessagedBody) -> dict:
    """The warm intro's "Messaged" tap (``undo`` clears it)."""
    from jobwright.network.warm import record_messaged

    url = resolve_job_key(url)
    conn = get_connection()
    if not conn.execute("SELECT 1 FROM jobs WHERE url = ?", (url,)).fetchone():
        raise HTTPException(404, "Job not found")
    record_messaged(url, conn=conn, undo=body.undo)
    row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
    return _row_to_card(row)


@router.get("/jobs/{url:path}/history")
def stage_history(url: str) -> dict:
    url = resolve_job_key(url)
    conn = get_connection()
    rows = conn.execute(
        "SELECT from_stage, to_stage, actor, at, note FROM stage_history "
        "WHERE job_url = ? ORDER BY at ASC, id ASC",
        (url,),
    ).fetchall()
    return {"url": url, "history": [dict(r) for r in rows]}
