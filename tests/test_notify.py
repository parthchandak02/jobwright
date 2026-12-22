"""Tests for the simplified WhatsApp daily-notify feature."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from jobwright import notify
from jobwright.database import (
    close_connection,
    get_unnotified_prepare_jobs,
    init_db,
    job_id_for_url,
    mark_whatsapp_notified,
)


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setattr("jobwright.config.DB_PATH", db_path)
    monkeypatch.setattr("jobwright.config.APP_DIR", tmp_path)
    close_connection(db_path)
    conn = init_db(db_path)
    yield conn
    close_connection(db_path)


def _insert_job(conn: sqlite3.Connection, url: str, **cols) -> None:
    defaults = {
        "url": url,
        "title": "Chief of Staff",
        "site": "indeed",
        "company": "Acme",
        "location": "San Francisco, CA",
        "salary": "$150k",
        "fit_score": 8,
        # Fresh: the list leaves out postings older than notify.MAX_POSTING_AGE_DAYS.
        "discovered_at": datetime.now(timezone.utc).isoformat(),
        "funnel_stage": "prepare",
    }
    defaults.update(cols)
    keys = ", ".join(defaults)
    placeholders = ", ".join("?" for _ in defaults)
    conn.execute(f"INSERT INTO jobs ({keys}) VALUES ({placeholders})", list(defaults.values()))
    conn.commit()


def test_build_notification_includes_deep_link():
    url = "https://example.com/job-a"
    jobs = [
        {
            "url": url,
            "title": "Ops Lead",
            "company": "Acme",
            "location": "Remote",
            "fit_score": 9,
            "date_posted": "2026-09-28",
        }
    ]
    msg = notify.build_notification(jobs, "https://jobwright.parthchandak.info/")
    assert msg.startswith("\u2728 *1 new job ready to review*")
    assert "\n*1. Ops Lead*\n\U0001f3e2 Acme  \u00b7  \u2b50 9/10 match\n" in msg
    assert "\n\U0001f4cd Remote\n" in msg
    assert "\n\U0001f4c5 Posted Sep 28\n" in msg
    expected_job_url = f"https://jobwright.parthchandak.info/jobs/{job_id_for_url(url)}?view=list&list=today"
    assert f"\U0001f517 {expected_job_url}" in msg.splitlines()
    assert msg.splitlines()[1] == (
        "\U0001f4cb Open today's list: https://jobwright.parthchandak.info/?view=list&list=today"
    )


def test_bold_keeps_whatsapp_markers_valid():
    from jobwright.whatsapp import bold

    assert bold("  Sr. *Ops*  Lead ") == "*Sr. Ops Lead*"
    assert bold("   ") == ""


def test_posted_line_falls_back_to_found_date():
    assert notify._posted_line({"discovered_at": "2026-09-30T18:00:00+00:00"}).startswith("\U0001f4c5 Found Sep ")
    assert notify._posted_line({}) == "\U0001f4c5 Posted date not listed"


def test_workday_posted_on_date():
    from datetime import date

    from jobwright.discovery.workday import posted_on_date

    today = date(2026, 9, 30)
    assert posted_on_date("Posted Today", today) == "2026-09-30"
    assert posted_on_date("Posted Yesterday", today) == "2026-09-29"
    assert posted_on_date("Posted 3 Days Ago", today) == "2026-09-27"
    assert posted_on_date("Posted 30+ Days Ago", today) is None
    assert posted_on_date("", today) is None


def test_get_unnotified_prepare_jobs_filters_stage_and_null(db: sqlite3.Connection):
    _insert_job(db, "https://example.com/prepare-new", fit_score=9)
    _insert_job(db, "https://example.com/backlog", funnel_stage="backlog")
    _insert_job(
        db,
        "https://example.com/prepare-done",
        fit_score=7,
        whatsapp_notified_at="2026-01-02T00:00:00+00:00",
    )

    jobs = get_unnotified_prepare_jobs(db)
    urls = [j["url"] for j in jobs]
    assert urls == ["https://example.com/prepare-new"]
    assert jobs[0]["fit_score"] == 9


def test_get_unnotified_prepare_jobs_prefers_user_score(db: sqlite3.Connection):
    _insert_job(db, "https://example.com/j1", fit_score=5, user_fit_score=9)
    jobs = get_unnotified_prepare_jobs(db)
    assert jobs[0]["fit_score"] == 9


def test_mark_whatsapp_notified_stamps_and_is_idempotent(db: sqlite3.Connection):
    url = "https://example.com/prepare-new"
    _insert_job(db, url)

    first = mark_whatsapp_notified([url], db)
    assert first == 1
    stamp = db.execute(
        "SELECT whatsapp_notified_at FROM jobs WHERE url = ?", (url,)
    ).fetchone()[0]
    assert stamp is not None

    second = mark_whatsapp_notified([url], db)
    assert second == 0


def test_run_notify_no_prepare_jobs_skips(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    def _boom(*_args, **_kwargs):
        raise AssertionError("hermes should not be called when there is nothing to send")

    monkeypatch.setattr(notify, "send_via_hermes", _boom)
    result = notify.run_notify()
    assert result["sent"] == 0 and result["skipped"] is True and result["jobs"] == []
    assert result["reason"] == "no newly prepared jobs"


def test_run_notify_dry_run_does_not_mark(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    url = "https://example.com/prepare-new"
    _insert_job(db, url)

    def _boom(*_args, **_kwargs):
        raise AssertionError("dry_run must not send")

    monkeypatch.setattr(notify, "send_via_hermes", _boom)
    result = notify.run_notify(dry_run=True)

    assert result["skipped"] is False
    assert result["dry_run"] is True
    assert "message" in result
    assert result["jobs"][0]["job_id"] == job_id_for_url(url)

    stamp = db.execute(
        "SELECT whatsapp_notified_at FROM jobs WHERE url = ?", (url,)
    ).fetchone()[0]
    assert stamp is None


def test_run_notify_sends_and_marks(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    url = "https://example.com/prepare-new"
    _insert_job(db, url)

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "send_via_hermes", lambda msg, target: sent.append((msg, target)))
    monkeypatch.setattr(notify, "get_active_user_id", lambda: "richa")
    monkeypatch.setattr(
        notify, "get_user", lambda _uid: type("U", (), {"whatsapp_target": "whatsapp:123@g.us"})()
    )

    result = notify.run_notify()
    assert result["sent"] == 1
    assert len(sent) == 1
    assert sent[0][1] == "whatsapp:123@g.us"

    stamp = db.execute(
        "SELECT whatsapp_notified_at FROM jobs WHERE url = ?", (url,)
    ).fetchone()[0]
    assert stamp is not None


def test_run_notify_missing_target_raises(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    _insert_job(db, "https://example.com/prepare-new")
    monkeypatch.setattr(notify, "send_via_hermes", lambda *_a, **_k: None)
    monkeypatch.setattr(notify, "get_active_user_id", lambda: "richa")
    monkeypatch.setattr(
        notify, "get_user", lambda _uid: type("U", (), {"whatsapp_target": ""})()
    )
    with pytest.raises(ValueError):
        notify.run_notify()


def _fake_user(whatsapp: str = "whatsapp:123@g.us"):
    return type("U", (), {"whatsapp_target": whatsapp})()


def test_build_review_notification_format():
    url = "https://example.com/job-a"
    jobs = [
        {
            "url": url,
            "title": "Ops Lead",
            "company": "Acme",
            "location": "Remote",
            "fit_score": 9,
        }
    ]
    msg = notify.build_review_notification(jobs, "https://jobwright.parthchandak.info/")
    assert "*1 new job for your review*" in msg
    assert f"\U0001f517 https://jobwright.parthchandak.info/jobs/{job_id_for_url(url)}?view=list&list=today" in msg.splitlines()
    assert "after you approve a job" in msg
    assert "https://jobwright.parthchandak.info/?view=list&list=today" in msg


def test_run_notify_gate_caps_records_and_marks_only_shown(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
):
    # 12 candidate jobs, cap 5, human gate on -> only top 5 sent + recorded.
    for i in range(12):
        _insert_job(
            db,
            f"https://example.com/gate-{i}",
            title=f"Role {i}",
            fit_score=12 - i,  # descending: gate-0 highest (12) .. gate-11 lowest (1)
        )
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "send_via_hermes", lambda msg, target: sent.append((msg, target)))
    monkeypatch.setattr(notify, "get_active_user_id", lambda: "richa")
    monkeypatch.setattr(notify, "get_user", lambda _uid: _fake_user())
    monkeypatch.setattr(notify, "get_human_gate", lambda _uid: True)
    monkeypatch.setattr(notify, "get_brief_top_n", lambda _uid: 5)

    result = notify.run_notify()

    assert result["sent"] == 5
    assert result["human_gate"] is True
    assert result["top_n"] == 5
    assert result["capped"] is True
    assert "for your review*" in result["message"]
    # Only 5 job cards for the capped top-5.
    assert result["message"].count("\U0001f517 https://jobwright") == 5

    # The 5 highest-score jobs are the shown ones.
    shown_urls = [f"https://example.com/gate-{i}" for i in range(5)]
    for u in shown_urls:
        assert f"/jobs/{job_id_for_url(u)}?view=list&list=today" in result["message"]
    for i in range(5, 12):
        assert f"/jobs/{job_id_for_url(f'https://example.com/gate-{i}')}" not in result["message"]

    # brief_items recorded: 12 recorded, 5 shown, ranks 1..5 on the shown ones.
    rows = db.execute(
        "SELECT job_url, cap_rank, shown FROM brief_items ORDER BY cap_rank"
    ).fetchall()
    assert len(rows) == 12
    shown = [r for r in rows if r["shown"] == 1]
    assert len(shown) == 5
    ranks = sorted(r["cap_rank"] for r in shown)
    assert ranks == [1, 2, 3, 4, 5]

    # Only the 5 shown jobs were stamped notified (below-cap stay unnotified).
    marked = db.execute(
        "SELECT COUNT(*) FROM jobs WHERE whatsapp_notified_at IS NOT NULL"
    ).fetchone()[0]
    assert marked == 5


def test_run_notify_gate_uncapped_zero_sends_all(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
):
    for i in range(3):
        _insert_job(db, f"https://example.com/uncap-{i}", title=f"Role {i}", fit_score=8)
    monkeypatch.setattr(notify, "send_via_hermes", lambda *_a, **_k: None)
    monkeypatch.setattr(notify, "get_active_user_id", lambda: "richa")
    monkeypatch.setattr(notify, "get_user", lambda _uid: _fake_user())
    monkeypatch.setattr(notify, "get_human_gate", lambda _uid: False)
    monkeypatch.setattr(notify, "get_brief_top_n", lambda _uid: 0)

    result = notify.run_notify()
    assert result["sent"] == 3
    assert result["top_n"] == 0
    assert result["capped"] is False
    assert "ready to review*" in result["message"]  # legacy format (gate off)


def test_run_notify_records_nothing_on_dry_run(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
):
    _insert_job(db, "https://example.com/prepare-new")
    monkeypatch.setattr(notify, "send_via_hermes", lambda *_a, **_k: None)
    monkeypatch.setattr(notify, "get_active_user_id", lambda: "richa")
    monkeypatch.setattr(notify, "get_user", lambda _uid: _fake_user())
    monkeypatch.setattr(notify, "get_human_gate", lambda _uid: True)
    monkeypatch.setattr(notify, "get_brief_top_n", lambda _uid: 10)

    result = notify.run_notify(dry_run=True)
    assert result["dry_run"] is True and result["sent"] == 0
    assert db.execute("SELECT COUNT(*) FROM brief_items").fetchone()[0] == 0


def test_notify_rolls_back_mark_when_send_fails(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    url = "https://example.com/prepare-fail"
    _insert_job(db, url)
    monkeypatch.setattr(notify, "get_active_user_id", lambda: "richa")

    def _fail(*_a, **_k):
        raise RuntimeError("bridge down")

    monkeypatch.setattr(notify, "send_via_hermes", _fail)
    monkeypatch.setattr(notify, "get_user", lambda uid: type("U", (), {"whatsapp_target": "whatsapp:x@g.us"})())
    with pytest.raises(RuntimeError):
        notify.run_notify()
    assert db.execute("SELECT whatsapp_notified_at FROM jobs WHERE url = ?", (url,)).fetchone()[0] is None


def test_send_via_hermes_times_out(monkeypatch: pytest.MonkeyPatch):
    import subprocess

    def _hang(*_a, **_k):
        raise subprocess.TimeoutExpired(cmd="hermes", timeout=1)

    monkeypatch.setattr(notify.subprocess, "run", _hang)
    with pytest.raises(RuntimeError, match="timed out"):
        notify.send_via_hermes("hi", "whatsapp:x")


def test_notify_skips_reposts_of_already_sent_jobs(db: sqlite3.Connection):
    db.execute(
        "UPDATE jobs SET whatsapp_notified_at = datetime('now')"
    )
    rows = [{"url": "u9", "title": "Program Officer (Remote)", "company": "Acme Foundation, Inc."},
            {"url": "u10", "title": "Program Officer", "company": "Acme Foundation"},
            {"url": "u11", "title": "Director", "company": "Other"}]
    assert [r["url"] for r in notify._dedupe_for_notify(db, rows)] == ["u9", "u11"]


def _target(monkeypatch):
    monkeypatch.setattr(notify, "get_active_user_id", lambda: "user1")
    monkeypatch.setattr(notify, "get_user", lambda _uid: _fake_user("whatsapp:120363999999999901@g.us"))


def test_claim_is_atomic_and_only_claimed_rows_are_released(db: sqlite3.Connection):
    _insert_job(db, "https://example.com/a")
    _insert_job(db, "https://example.com/b")
    db.execute("UPDATE jobs SET whatsapp_notified_at = 'earlier' WHERE url = 'https://example.com/b'")
    db.commit()
    urls = ["https://example.com/a", "https://example.com/b"]
    assert notify.claim_for_notify(db, urls, "s1") == ["https://example.com/a"]
    assert notify.claim_for_notify(db, urls, "s2") == []  # second caller gets nothing
    notify.release_claim(db, urls, "s1")
    stamps = dict(db.execute("SELECT url, whatsapp_notified_at FROM jobs").fetchall())
    assert stamps == {"https://example.com/a": None, "https://example.com/b": "earlier"}


def test_claim_fallback_without_returning(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(notify, "_HAS_RETURNING", False)
    db.isolation_level = None
    try:
        _insert_job(db, "https://example.com/a")
        assert notify.claim_for_notify(db, ["https://example.com/a"], "s1") == ["https://example.com/a"]
        assert notify.claim_for_notify(db, ["https://example.com/a"], "s2") == []
    finally:
        db.isolation_level = ""


def test_notify_sends_only_rows_it_claimed(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    _insert_job(db, "https://example.com/a", title="Ops Lead", company="One")
    _insert_job(db, "https://example.com/b", title="Grants Lead", company="Two")
    _target(monkeypatch)
    real_claim = notify.claim_for_notify

    def racing_claim(conn, urls, stamp):
        # Another notify claims job b between selection and claim.
        real_claim(conn, ["https://example.com/b"], "other-run")
        return real_claim(conn, urls, stamp)

    monkeypatch.setattr(notify, "claim_for_notify", racing_claim)
    sent: list[str] = []
    monkeypatch.setattr(notify, "send_via_hermes", lambda msg, target: sent.append(msg))
    result = notify.run_notify()
    assert result["sent"] == 1 and len(sent) == 1
    assert "Ops Lead" in sent[0] and "Grants Lead" not in sent[0]


def test_second_concurrent_notify_exits_already_sending(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    _insert_job(db, "https://example.com/a")
    _target(monkeypatch)
    sent: list[str] = []
    monkeypatch.setattr(notify, "send_via_hermes", lambda msg, target: sent.append(msg))
    with notify.notify_lock():
        result = notify.run_notify()
    assert result["skipped"] and "already sending" in result["reason"] and not sent
    assert db.execute("SELECT whatsapp_notified_at FROM jobs").fetchone()[0] is None


def test_timeout_keeps_claim_logs_uncertain_and_never_resends(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    from typer.testing import CliRunner

    from jobwright.cli import app

    _insert_job(db, "https://example.com/a")
    _target(monkeypatch)
    calls: list[str] = []

    def _timeout(msg, target):
        calls.append(msg)
        raise notify.SendUncertain("hermes send timed out after 90s (may have been delivered)")

    monkeypatch.setattr(notify, "send_via_hermes", _timeout)
    monkeypatch.setattr("jobwright.cli._bootstrap", lambda: None)
    status = tmp_path / "BRIEF_STATUS_t"
    res = CliRunner().invoke(app, ["notify", "--status-file", str(status)])
    assert res.exit_code == 1 and status.read_text().startswith("notify_uncertain")
    assert db.execute("SELECT whatsapp_notified_at FROM jobs").fetchone()[0] is not None
    assert notify.read_uncertain()[0]["urls"] == ["https://example.com/a"]
    again = notify.run_notify()  # e.g. a watchdog retry: nothing left to send
    assert again["skipped"] and len(calls) == 1
    assert notify.release_uncertain(db) == 1
    assert db.execute("SELECT whatsapp_notified_at FROM jobs").fetchone()[0] is None
    assert notify.read_uncertain() == []


def test_ops_release_uncertain_cli(db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch):
    from typer.testing import CliRunner

    from jobwright.cli import app

    _insert_job(db, "https://example.com/a")
    notify.claim_for_notify(db, ["https://example.com/a"], "s1")
    notify.record_uncertain(["https://example.com/a"], "s1", "timed out")
    monkeypatch.setattr("jobwright.cli._bootstrap", lambda: None)
    res = CliRunner().invoke(app, ["ops", "release-uncertain"])
    assert res.exit_code == 0 and "Released 1 job" in res.output
    assert db.execute("SELECT whatsapp_notified_at FROM jobs").fetchone()[0] is None
