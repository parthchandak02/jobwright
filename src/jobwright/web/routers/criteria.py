"""Match rules (criteria) and a job's rating history."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from jobwright import config
from jobwright.database import get_connection
from jobwright.web.jobkeys import resolve_job_key
from jobwright.web.session import current_user_id
from jobwright.web.txguard import TxGuardRoute

router = APIRouter(prefix="/api", tags=["criteria"], route_class=TxGuardRoute)


def _profile() -> dict:
    try:
        return json.loads(config.PROFILE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_profile(profile: dict) -> None:
    config.write_text_atomic(Path(config.PROFILE_PATH), json.dumps(profile, indent=2, ensure_ascii=False) + "\n")


@router.get("/criteria")
def get_criteria(request: Request) -> dict:
    from jobwright.scoring.criteria import load_criteria

    current_user_id(request)
    c = load_criteria(_profile())
    return {"criteria": c.to_dict(), "derived": c.derived}


class CriteriaBody(BaseModel):
    criteria: dict[str, Any]


@router.put("/criteria")
def put_criteria(body: CriteriaBody, request: Request) -> dict:
    from jobwright.scoring.criteria import parse_criteria

    current_user_id(request)
    parsed = parse_criteria(body.criteria)
    profile = _profile()
    profile["match_criteria"] = parsed.to_dict()
    _write_profile(profile)
    return {"criteria": parsed.to_dict(), "derived": False}


@router.post("/criteria/suggest")
def suggest(request: Request) -> dict:
    from jobwright.labels import build_eval_set
    from jobwright.resume import load_resume_text
    from jobwright.llm import flush_active_usage
    from jobwright.scoring.criteria_miner import suggest_criteria

    current_user_id(request)
    try:
        resume = load_resume_text()
    except FileNotFoundError as exc:
        raise HTTPException(400, "Upload a resume first.") from exc
    decisions = [i for i in build_eval_set(get_connection()) if i.source != "closed_unapplied"]
    try:
        proposal = suggest_criteria(resume_text=resume, profile=_profile(), decisions=decisions)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Could not draft criteria: {exc}") from exc
    finally:
        flush_active_usage()
    return {"criteria": proposal.to_dict(), "based_on_ratings": len(decisions)}


@router.get("/jobs/{url:path}/labels")
def job_labels(url: str, request: Request) -> dict:
    from jobwright.labels import label_history

    current_user_id(request)
    url = resolve_job_key(url)
    conn = get_connection()
    history = conn.execute(
        "SELECT score, confidence, tier, model, prompt_version, run_kind, created_at FROM score_history "
        "WHERE job_url = ? ORDER BY created_at DESC LIMIT 10",
        (url,),
    ).fetchall()
    return {"labels": label_history(url, conn), "machine_scores": [dict(r) for r in history]}
