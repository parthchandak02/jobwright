"""Small fresh Backlog: 10-day and unscored expiry, slim storage, compact, daily intake cap."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from typer.testing import CliRunner

from jobwright import config, ops
from jobwright import users as users_mod
from jobwright.database import close_connection, init_db, job_id_for_url
from jobwright.discovery import expiry, intake

TARGET = "whatsapp:120363999999999901@g.us"
U = "https://example.com/jobs/"


def _ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _add(conn, name, stage="backlog", **cols):
    url = U + name
    row = {"url": url, "title": "Program Manager", "company": "Acme", "location": "Remote", "fit_score": 5,
           "discovered_at": _ago(1), "funnel_stage": stage, "job_id": job_id_for_url(url),
           "full_description": "x" * 1000, "description": "y" * 200, **cols}
    conn.execute(f"INSERT INTO jobs ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", list(row.values()))
    conn.commit()
    return url


@pytest.fixture()
def profile():
    users_mod.add_user("ann", name="Alex Rivera", whatsapp_target=TARGET, human_gate=True)
    with config.user_context("ann"):
        conn = init_db()
        yield conn
        close_connection(config.DB_PATH)


def _row(conn, name, cols="funnel_stage, outcome, close_reason"):
    return tuple(conn.execute(f"SELECT {cols} FROM jobs WHERE url = ?", (U + name,)).fetchone())


# 1. Expiry ------------------------------------------------------------------------------------

def test_expiry_rules_and_reasons(profile):
    conn = profile
    _add(conn, "old-scored", discovered_at=_ago(12))
    _add(conn, "young-scored", discovered_at=_ago(9))
    _add(conn, "unscored-4d", fit_score=None, discovered_at=_ago(4))
    _add(conn, "unscored-2d", fit_score=None, discovered_at=_ago(2))
    assert expiry.EXPIRE_DAYS == 10 and expiry.UNSCORED_EXPIRE_DAYS == 3
    assert expiry.CLOSE_REASON != expiry.UNSCORED_CLOSE_REASON

    out = expiry.expire_stale_backlog(conn, apply=True)
    assert out["closed"] == 2 and out["unscored"] == 1
    assert _row(conn, "old-scored") == ("closed", "expired", expiry.CLOSE_REASON)
    assert _row(conn, "unscored-4d") == ("closed", "expired", expiry.UNSCORED_CLOSE_REASON)
    assert _row(conn, "young-scored")[0] == "backlog" and _row(conn, "unscored-2d")[0] == "backlog"
    assert conn.execute("SELECT COUNT(*) FROM job_tombstones").fetchone()[0] == 0


def test_unscored_rule_keeps_every_protection(profile):
    conn = profile
    old = _ago(5)
    kw = {"fit_score": None, "discovered_at": old}
    _add(conn, "plain", **kw)
    _add(conn, "rated", user_fit_score=6, **kw)
    _add(conn, "noted", notes="call recruiter", **kw)
    _add(conn, "moved", board_updated_by="human", **kw)
    _add(conn, "manual", source="manual", **kw)
    _add(conn, "applied", applied_at=old, **kw)
    _add(conn, "labeled", **kw)
    conn.execute("INSERT INTO score_labels (job_url, label_score, source, created_at) VALUES (?, 7, 'web', ?)",
                 (U + "labeled", old))
    _add(conn, "history", **kw)
    conn.execute("INSERT INTO stage_history (job_url, from_stage, to_stage, actor, at) "
                 "VALUES (?, 'closed', 'backlog', 'human', ?)", (U + "history", old))
    _add(conn, "picked", **kw)
    conn.execute("INSERT INTO apply_picks (batch, number, job_url, picked_at, apply_after) VALUES ('b', 1, ?, ?, ?)",
                 (U + "picked", old, old))
    _add(conn, "claimed", **kw)
    conn.execute("INSERT INTO submissions (run_id, job_url, started_at) VALUES ('r', ?, ?)", (U + "claimed", old))
    _add(conn, "shown", **kw)
    conn.execute("INSERT INTO brief_items (brief_date, job_url, shown) VALUES (?, ?, 1)",
                 ((date.today() - timedelta(days=2)).isoformat(), U + "shown"))
    conn.commit()
    assert [j["url"] for j in expiry.find_expired(conn)] == [U + "plain"]


# 2. Slim --------------------------------------------------------------------------------------

def test_slim_only_touches_unopened_expired_and_duplicates(profile):
    conn = profile
    _add(conn, "expired", "closed", outcome="expired", score_reasoning="ok fit")
    _add(conn, "dup", "closed", outcome="duplicate")
    _add(conn, "not-for-me", "closed", outcome="not_interested")
    _add(conn, "open")
    _add(conn, "sent", "closed", outcome="expired", whatsapp_notified_at=_ago(20))
    _add(conn, "rated", "closed", outcome="expired", user_fit_score=3)
    _add(conn, "noted", "closed", outcome="expired", notes="maybe")
    _add(conn, "tailored", "closed", outcome="duplicate", tailored_resume_path="r.md")
    _add(conn, "labeled", "closed", outcome="duplicate")
    conn.execute("INSERT INTO score_labels (job_url, label_score, source, created_at) VALUES (?, 2, 'web', ?)",
                 (U + "labeled", _ago(1)))
    _add(conn, "restored", "closed", outcome="expired")
    conn.execute("INSERT INTO stage_history (job_url, from_stage, to_stage, actor, at) "
                 "VALUES (?, 'closed', 'backlog', 'human', ?)", (U + "restored", _ago(1)))
    _add(conn, "listed", "closed", outcome="expired")
    conn.execute("INSERT INTO brief_items (brief_date, job_url, shown) VALUES (?, ?, 1)",
                 ("2026-01-01", U + "listed"))
    conn.commit()

    preview = expiry.slim_closed(conn)
    assert preview["rows"] == 2 and preview["mb"] == pytest.approx(0.0024, abs=0.1)
    assert _row(conn, "expired", "full_description IS NOT NULL")[0] == 1

    assert expiry.slim_closed(conn, apply=True)["rows"] == 2
    assert _row(conn, "expired", "full_description, description, title, company, fit_score, score_reasoning, "
                "dedupe_key IS NULL, job_id IS NOT NULL")[:6] == (None, None, "Program Manager", "Acme", 5, "ok fit")
    assert _row(conn, "dup", "full_description")[0] is None
    for kept in ("not-for-me", "open", "sent", "rated", "noted", "tailored", "labeled", "restored", "listed"):
        assert _row(conn, kept, "full_description")[0], kept
    assert expiry.slim_closed(conn)["rows"] == 0


def test_slimmed_job_reads_as_empty_description(profile):
    from jobwright.web.routers.jobs import get_job

    url = _add(profile, "gone", "closed", outcome="expired", full_description=None, description=None)
    card = get_job(url)
    assert card["full_description"] == "" and card["title"] == "Program Manager"


def test_expire_cli_slim_previews_then_writes(profile, monkeypatch):
    from jobwright.cli import app

    conn = profile
    _add(conn, "expired", "closed", outcome="expired")
    monkeypatch.setattr("jobwright.cli._bootstrap", lambda: None)
    res = CliRunner().invoke(app, ["expire", "--slim"])
    assert res.exit_code == 0 and "Would drop the description text of 1 closed job" in res.output
    assert _row(conn, "expired", "full_description")[0]
    res = CliRunner().invoke(app, ["expire", "--slim", "--apply"])
    assert "Dropped" in res.output and _row(conn, "expired", "full_description")[0] is None


def test_score_stage_expires_then_slims(profile, monkeypatch):
    import jobwright.pipeline as pipeline
    import jobwright.scoring.scorer as scorer

    _add(profile, "stale", discovered_at=_ago(40))
    monkeypatch.setattr(scorer, "run_scoring", lambda: {"scored": 1, "errors": 0})
    monkeypatch.setattr("jobwright.discovery.cleanup.prune_after_score", lambda conn, dry_run: {})
    out = pipeline._run_score()
    assert out["expired"] == {"closed": 1, "unscored": 0, "days": 10, "slimmed": 1}
    assert _row(profile, "stale", "full_description")[0] is None


# 3. Compact -----------------------------------------------------------------------------------

def test_compact_refuses_under_the_pipeline_lock(profile, monkeypatch):
    from jobwright.cli import app
    from jobwright.pipeline import pipeline_lock

    monkeypatch.setattr("jobwright.cli._bootstrap", lambda: None)
    with pipeline_lock():
        res = CliRunner().invoke(app, ["ops", "compact"])
    assert res.exit_code == 75 and "Not compacted" in res.output
    res = CliRunner().invoke(app, ["ops", "compact"])
    assert res.exit_code == 0 and "MB before" in res.output and "MB after" in res.output


# 4. Intake cap --------------------------------------------------------------------------------

def test_intake_cap_keeps_best_title_matches(profile):
    conn = profile
    since = _ago(0.01)
    _add(conn, "older", fit_score=None, title="Cashier", discovered_at=_ago(1))
    for name, title in (("pm", "Senior Program Manager"), ("ops", "Operations Coordinator"),
                        ("cashier", "Cashier"), ("pgm", "Program Lead"), ("driver", "Delivery Driver")):
        _add(conn, name, fit_score=None, title=title, discovered_at=_ago(0))
    cfg = {"queries": [{"query": "program manager"}, {"query": "operations manager"}]}

    out = intake.cap_new_jobs(conn, since, limit=2, search_cfg=cfg, profile={})
    assert out == {"kept": 2, "capped": 3, "limit": 2}
    kept = {r[0] for r in conn.execute("SELECT url FROM jobs WHERE funnel_stage = 'backlog'")}
    assert kept == {U + "pm", U + "older", U + "pgm"}
    assert _row(conn, "driver") == ("closed", "expired", intake.CAP_REASON)
    assert intake.cap_new_jobs(conn, since, limit=2, search_cfg=cfg, profile={})["capped"] == 0


def test_intake_cap_default_and_report_line(profile, tmp_path, monkeypatch):
    assert intake.max_new_per_run() == 150
    monkeypatch.setenv("JOBWRIGHT_MAX_NEW_PER_RUN", "20")
    assert intake.max_new_per_run() == 20

    logs = config.APP_DIR / "logs"
    logs.mkdir(exist_ok=True)
    (logs / "last_run.json").write_text(json.dumps({"errors": {}, "stages": [
        {"stage": "discover", "status": "ok",
         "detail": {"new": 400, "sources": {"jobspy": {"new": 400, "errors": 0, "rate_limited": 0, "status": "ok"}},
                    "intake": {"kept": 150, "capped": 250, "limit": 150}}},
    ]}))
    status = tmp_path / "BRIEF_STATUS_x"
    status.write_text("started\nnotify_sent 3\ndone RC=0\n")
    rep = ops.build_brief_report(status)
    assert any("intake cap: kept 150 new job(s), closed 250" in line for line in rep.lines)
