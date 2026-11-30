"""Nov 2026 "fix now" batch: file modes, loud profile errors, alert dedupe, rank-based list,
quiet-day note, scoring cap and backlog expiry."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from jobwright import config, notify, ops
from jobwright import users as users_mod
from jobwright.database import close_connection, init_db, job_id_for_url

TARGET = "whatsapp:120363999999999901@g.us"
needs_non_root = pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads anything")


def _ago(days: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


def _add(conn, url, stage="backlog", **cols):
    row = {"url": url, "title": "Program Manager", "company": "Acme", "location": "Remote", "fit_score": 8,
           "discovered_at": _ago(1), "funnel_stage": stage, "job_id": job_id_for_url(url), **cols}
    conn.execute(f"INSERT INTO jobs ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", list(row.values()))
    conn.commit()


@pytest.fixture()
def profile():
    users_mod.add_user("ann", name="Alex Rivera", whatsapp_target=TARGET, human_gate=True)
    with config.user_context("ann"):
        conn = init_db()
        yield conn
        close_connection(config.DB_PATH)


def _mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


# 1. Safe file modes -------------------------------------------------------------------------

def test_atomic_writer_is_0660_even_with_a_strict_umask(tmp_path):
    old = os.umask(0o077)
    try:
        path = tmp_path / "profile.json"
        config.write_text_atomic(path, "{}\n")
        assert _mode(path) == 0o660 and path.read_text() == "{}\n"
        path.chmod(0o600)  # an old 0600 file is fixed by the next write
        config.write_text_atomic(path, b"{\"a\": 1}\n")
        assert _mode(path) == 0o660
        assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    finally:
        os.umask(old)


def test_every_profile_writer_leaves_0660(profile):
    from jobwright.apply import answers
    from jobwright.onboarding import apply_draft
    from jobwright.web.routers.criteria import _write_profile

    _write_profile({"experience": {"target_role": "Program manager"}})
    assert _mode(config.PROFILE_PATH) == 0o660
    config.PROFILE_PATH.chmod(0o600)
    apply_draft({"profile": {}, "searches": {"queries": ["program manager"]}})
    assert _mode(config.PROFILE_PATH) == 0o660 and _mode(config.SEARCH_CONFIG_PATH) == 0o660
    config.PROFILE_PATH.chmod(0o600)
    answers._write_profile({"personal": {"full_name": "Alex Rivera"}})
    assert _mode(config.PROFILE_PATH) == 0o660
    assert _mode(users_mod.REGISTRY_PATH) == 0o660


# 2. Fail loudly ---------------------------------------------------------------------------

@needs_non_root
def test_unreadable_profile_raises_with_path_and_os_error(profile):
    config.write_text_atomic(config.PROFILE_PATH, "{}")
    config.PROFILE_PATH.chmod(0)
    try:
        with pytest.raises(config.ProfileUnreadableError) as exc:
            config.load_profile()
        assert str(config.PROFILE_PATH) in str(exc.value) and "PermissionError" in str(exc.value)
        from jobwright.scoring.pipeline_v2 import score_job_list

        with pytest.raises(config.ProfileUnreadableError):
            score_job_list([], resume_text="resume", search_cfg={})
    finally:
        config.PROFILE_PATH.chmod(0o660)


def test_bad_json_profile_is_an_error_not_missing(profile):
    config.PROFILE_PATH.write_text("{not json")
    with pytest.raises(config.ProfileUnreadableError, match="cannot parse"):
        config.load_profile()
    config.PROFILE_PATH.unlink()
    with pytest.raises(FileNotFoundError):
        config.load_profile()


def test_cli_notify_writes_any_exception_to_the_status(profile, tmp_path, monkeypatch):
    from jobwright.cli import app

    def _boom(**_kw):
        raise PermissionError(13, "Permission denied", str(config.PROFILE_PATH))

    monkeypatch.setattr("jobwright.notify.run_notify", _boom)
    monkeypatch.setattr("jobwright.cli._bootstrap", lambda: None)
    status = tmp_path / "BRIEF_STATUS_t"
    res = CliRunner().invoke(app, ["notify", "--status-file", str(status)])
    assert res.exit_code == 1
    line = status.read_text().strip()
    assert line.startswith("notify_failed PermissionError:") and "profile.json" in line


@needs_non_root
def test_preflight_blocks_on_an_unreadable_input(profile):
    from jobwright import preflight

    config.write_text_atomic(config.SEARCH_CONFIG_PATH, "queries: []\n")
    assert preflight.check_inputs_readable().ok
    config.SEARCH_CONFIG_PATH.chmod(0)
    try:
        check = preflight.check_inputs_readable()
        assert not check.ok and check.blocking and str(config.SEARCH_CONFIG_PATH) in check.detail
        assert check in preflight.blocking_failures([check])
    finally:
        config.SEARCH_CONFIG_PATH.chmod(0o660)


# 3. Watchdog --------------------------------------------------------------------------------

def test_watchdog_alerts_when_the_setup_check_fails(monkeypatch):
    from jobwright import onboarding

    early = datetime.now().replace(hour=0, minute=1)
    users_mod.add_user("amy", schedule=f"{early.minute} {early.hour} * * *")
    if datetime.now() < early + timedelta(minutes=30):
        pytest.skip("too early in the day for the start grace window")

    def _denied(_uid):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(onboarding, "is_set_up", _denied)
    reports = {r.user: r for r in ops.watchdog()}
    assert reports["amy"].level == "fail" and reports["amy"].key == "profile_unreadable"
    assert reports["amy"].lines[0].startswith("cannot read profile for amy: PermissionError")
    assert ops.install_missing_brief_crons() == []  # skipped, not crashed


# 4. Alerts on change ------------------------------------------------------------------------

def _rep(level, *problems):
    rep = ops.Report("ann", level, [p for p in problems] + ["LLM tokens (24h): 0"])
    rep.problems = [(level, p) for p in problems]
    return rep


def _run_days(tmp_path, reports, start=date(2026, 11, 1)):
    state = tmp_path / "ops_alert_state.json"
    out = []
    for i, rep in enumerate(reports):
        alert, new_state = ops.decide_brief_alert(rep, today=start + timedelta(days=i), state_path=state)
        ops.save_alert_state(new_state, state)
        out.append(alert)
    return out, json.loads(state.read_text())


def test_fail_alerts_on_change_then_day_3_7_and_weekly(tmp_path):
    fail = "notify failed PermissionError: [Errno 13] Permission denied: profile.json"
    reports = [_rep("ok")] + [_rep("fail", "pipeline exited with code 1", fail) for _ in range(21)] + [_rep("ok")]
    alerts, state = _run_days(tmp_path, reports)
    sent_days = [i for i, a in enumerate(alerts) if a is not None]
    # day index 1 = first FAIL (change); FAIL day 3 = index 3, day 7 = 7, day 14 = 14, day 21 = 21; then recovery
    assert sent_days == [1, 3, 7, 14, 21, 22]
    assert alerts[1].headline == fail  # the real error, not the generic exit code line
    assert alerts[3].headline == f"Still broken, day 3: {fail}"
    assert alerts[14].text().splitlines()[1].startswith("Still broken, day 14:")
    assert alerts[22].level == "ok" and "recovered" in alerts[22].lines[0] and "21 days of FAIL" in alerts[22].lines[0]
    assert state["status"] == "ok" and state["first_failed_at"] is None


def test_warn_repeats_are_not_resent_but_new_warnings_are(tmp_path):
    reports = [
        _rep("warn", "source jobspy: rate-limited, gave up on 3 request(s)"),
        _rep("warn", "source jobspy: rate-limited, gave up on 5 request(s)"),  # same warning
        _rep("warn", "source linkedin failed: blocked"),  # different warning
        _rep("fail", "stage score: error: boom"),  # WARN to FAIL
    ]
    alerts, state = _run_days(tmp_path, reports)
    assert [a is not None for a in alerts] == [True, False, True, True]
    assert alerts[3].headline == "stage score: error: boom"
    assert state["first_failed_at"] == "2026-11-01" and state["consecutive_days"] == 4


def test_same_day_rerun_alerts_only_on_a_level_change(tmp_path):
    state = tmp_path / "s.json"
    day = date(2026, 11, 5)
    for level, expect in (("fail", True), ("fail", False), ("ok", True)):
        rep = _rep(level, "stage score: error: x") if level != "ok" else _rep("ok")
        alert, new = ops.decide_brief_alert(rep, today=day, state_path=state)
        ops.save_alert_state(new, state)
        assert (alert is not None) is expect


def test_cli_brief_report_keeps_state_unsaved_when_delivery_fails(profile, monkeypatch, tmp_path):
    from jobwright.cli import app

    monkeypatch.setattr("jobwright.cli._bootstrap", lambda: None)
    monkeypatch.setattr(ops, "build_brief_report", lambda _s=None: _rep("fail", "stage score: error: x"))
    monkeypatch.setattr(ops, "deliver", lambda rep, force=False: ops._delivery("alert delivery failed", False))
    CliRunner().invoke(app, ["ops", "brief-report"])
    assert not (config.LOG_DIR / ops.ALERT_STATE_FILE).exists()
    monkeypatch.setattr(ops, "deliver", lambda rep, force=False: ops._delivery("sent", True))
    CliRunner().invoke(app, ["ops", "brief-report"])
    assert ops.read_alert_state()["status"] == "fail"


def _last_run(stages, errors=None):
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    (config.LOG_DIR / "last_run.json").write_text(json.dumps({"errors": errors or {}, "stages": stages}))


def test_report_hides_stale_fresh_line_and_flags_no_list(profile, tmp_path):
    conn = profile
    _add(conn, "https://example.com/jobs/a", fit_score=8, discovered_at=_ago(10),
         whatsapp_notified_at=_ago(3))
    _last_run([{"stage": "score", "status": "ok", "detail": {"scored": 0, "errors": 0}}])
    status = tmp_path / "BRIEF_STATUS_x"
    status.write_text("started\nnotify_skipped no new matches\ndone RC=0\n")
    rep = ops.build_brief_report(status)
    assert not any("fresh jobs scored 7+" in line for line in rep.lines)
    assert "Last list or note sent: 3 days ago" in rep.lines
    assert rep.level == "fail" and any("nothing sent to the person for 3 days" in line for _, line in rep.problems)


def test_report_shows_fresh_line_and_recent_list_is_fine(profile, tmp_path):
    conn = profile
    _add(conn, "https://example.com/jobs/a", fit_score=8, whatsapp_notified_at=_ago(0.01))
    _last_run([{"stage": "score", "status": "ok", "detail": {"scored": 4, "errors": 0, "deferred": 9}}])
    status = tmp_path / "BRIEF_STATUS_x"
    status.write_text("started\nnotify_sent 1\ndone RC=0\n")
    rep = ops.build_brief_report(status)
    assert "1 fresh jobs scored 7+ in the last 24h" in rep.lines
    assert "Last list or note sent: today" in rep.lines
    assert "scored 4 jobs (0 failed, deferred 9)" in rep.lines
    assert rep.level == "ok"


# 5. Rank-based list --------------------------------------------------------------------------

def test_list_uses_floor_7_not_the_profile_threshold(profile, monkeypatch):
    conn = profile
    config.write_text_atomic(config.PROFILE_PATH, json.dumps({"match_criteria": {"notify_threshold": 9}}))
    for url, score in (("https://example.com/jobs/8", 8), ("https://example.com/jobs/7", 7),
                       ("https://example.com/jobs/6", 6)):
        _add(conn, url, fit_score=score)
    users_mod.update_user("ann", brief_top_n=1)
    monkeypatch.setattr(notify, "send_via_hermes", lambda *a: None)
    out = notify.run_notify()
    assert out["sent"] == 1 and out["jobs"][0]["job_id"] == job_id_for_url("https://example.com/jobs/8")
    pool = [j["url"] for j in notify.get_unnotified_gated_jobs(conn)]
    assert pool == ["https://example.com/jobs/7"]  # 6 never qualifies; 8 is sent


def test_brief_top_n_has_one_default_and_keeps_explicit_values():
    assert users_mod.DEFAULT_BRIEF_TOP_N == 5
    assert users_mod.UserRecord(user_id="x").brief_top_n == 5
    assert users_mod._from_dict({"user_id": "x"}).brief_top_n == 5
    assert users_mod._from_dict({"user_id": "x", "brief_top_n": 10}).brief_top_n == 10
    assert users_mod._from_dict({"user_id": "x", "brief_top_n": 0}).brief_top_n == 0
    assert users_mod.add_user("bea").brief_top_n == 5


# 6. Quiet-day note ---------------------------------------------------------------------------

def test_quiet_day_note_once_a_day_only_when_healthy(profile, monkeypatch):
    conn = profile
    for i, score in enumerate((6, 4, 5)):
        _add(conn, f"https://example.com/jobs/q{i}", fit_score=score, scored_at=_ago(0.1))
    sent = []
    monkeypatch.setattr(notify, "send_via_hermes", lambda msg, target: sent.append(msg))
    assert notify.run_notify(run_healthy=False)["skipped"] and sent == []  # failed run: operator only
    out = notify.run_notify()
    assert out["quiet_day"] and sent == ["No strong new matches today. I looked at 3 new posts; "
                                         "best was a 6. Next list tomorrow."]
    again = notify.run_notify()
    assert again["skipped"] and "already sent today" in again["reason"] and len(sent) == 1
    assert json.loads((config.LOG_DIR / notify.QUIET_DAY_FILE).read_text())["date"]


def test_quiet_day_never_after_a_list_or_when_paused_or_dry(profile, monkeypatch):
    conn = profile
    sent = []
    monkeypatch.setattr(notify, "send_via_hermes", lambda msg, target: sent.append(msg))
    monkeypatch.setenv("JOBWRIGHT_HERMES_DRY_RUN", "1")
    preview = notify.run_notify()
    assert preview["dry_run"] and preview["message"] == "No strong new matches today. Next list tomorrow."
    assert sent == [] and not (config.LOG_DIR / notify.QUIET_DAY_FILE).exists()
    monkeypatch.delenv("JOBWRIGHT_HERMES_DRY_RUN")
    _add(conn, "https://example.com/jobs/sent", whatsapp_notified_at=datetime.now(UTC).isoformat())
    assert "already went out today" in notify.run_notify()["reason"] and sent == []
    users_mod.update_user("ann", search_enabled=False)
    assert notify.run_notify()["paused"] and sent == []


def test_cli_notify_skips_quiet_note_after_a_failed_pipeline(profile, monkeypatch, tmp_path):
    from jobwright.cli import app

    sent = []
    monkeypatch.setattr(notify, "send_via_hermes", lambda msg, target: sent.append(msg))
    monkeypatch.setattr("jobwright.cli._bootstrap", lambda: None)
    status = tmp_path / "BRIEF_STATUS_t"
    status.write_text("brief_started\npipeline_rc=1 (notifying on ready jobs anyway)\n")
    CliRunner().invoke(app, ["notify", "--status-file", str(status)])
    assert sent == [] and status.read_text().splitlines()[-1].startswith("notify_skipped")
    status.write_text("brief_started\n")
    CliRunner().invoke(app, ["notify", "--status-file", str(status)])
    assert len(sent) == 1 and status.read_text().splitlines()[-1] == "notify_sent 0 (quiet-day note)"


# 7. Scoring cap ------------------------------------------------------------------------------

def test_scoring_cap_scores_newest_first_and_reports_deferred(profile, monkeypatch):
    from jobwright.scoring import pipeline_v2

    conn = profile
    for i in range(3):
        _add(conn, f"https://example.com/jobs/s{i}", fit_score=None, full_description="x",
             discovered_at=_ago(3 - i))
    seen = []
    monkeypatch.setattr(pipeline_v2, "score_job_list",
                        lambda jobs, **kw: seen.extend(j["url"] for j in jobs) or {"scored": len(jobs)})
    monkeypatch.setenv("JOBWRIGHT_SCORE_MAX_PER_RUN", "2")
    out = pipeline_v2.run_scoring_v2()
    assert seen == ["https://example.com/jobs/s2", "https://example.com/jobs/s1"]
    assert out["deferred"] == 1
    monkeypatch.delenv("JOBWRIGHT_SCORE_MAX_PER_RUN")
    assert pipeline_v2.max_per_run() == 1000


# 8. Expiry -----------------------------------------------------------------------------------

def test_expiry_closes_only_untouched_old_backlog(profile):
    from jobwright.discovery.expiry import expire_stale_backlog

    conn = profile
    old = _ago(30)
    _add(conn, "https://example.com/jobs/stale", discovered_at=old)
    _add(conn, "https://example.com/jobs/young", discovered_at=_ago(5))
    _add(conn, "https://example.com/jobs/rated", discovered_at=old, user_fit_score=6)
    _add(conn, "https://example.com/jobs/noted", discovered_at=old, notes="call recruiter")
    _add(conn, "https://example.com/jobs/moved", discovered_at=old, board_updated_by="human")
    _add(conn, "https://example.com/jobs/manual", discovered_at=old, source="manual")
    _add(conn, "https://example.com/jobs/prep", "prepare", discovered_at=old)
    _add(conn, "https://example.com/jobs/shown", discovered_at=old)
    conn.execute("INSERT INTO brief_items (brief_date, job_url, shown) VALUES (?, ?, 1)",
                 ((date.today() - timedelta(days=3)).isoformat(), "https://example.com/jobs/shown"))
    _add(conn, "https://example.com/jobs/picked", discovered_at=old)
    conn.execute("INSERT INTO apply_picks (batch, number, job_url, picked_at, apply_after) "
                 "VALUES ('b', 1, 'https://example.com/jobs/picked', ?, ?)", (old, old))
    conn.commit()

    preview = expire_stale_backlog(conn)
    assert [j["url"] for j in preview["jobs"]] == ["https://example.com/jobs/stale"] and preview["closed"] == 0
    assert conn.execute("SELECT funnel_stage FROM jobs WHERE url LIKE '%stale'").fetchone()[0] == "backlog"

    out = expire_stale_backlog(conn, apply=True)
    assert out["closed"] == 1
    row = conn.execute("SELECT funnel_stage, outcome, close_reason, board_updated_by FROM jobs "
                       "WHERE url LIKE '%stale'").fetchone()
    assert (row[0], row[1], row[3]) == ("closed", "expired", "system") and row[2].startswith("expired")
    hist = conn.execute("SELECT from_stage, to_stage, actor FROM stage_history WHERE job_url LIKE '%stale'").fetchall()
    assert [tuple(h) for h in hist] == [("backlog", "closed", "system")]
    assert conn.execute("SELECT COUNT(*) FROM job_tombstones").fetchone()[0] == 0
    from jobwright.labels import build_eval_set

    assert all(i.url != "https://example.com/jobs/stale" for i in build_eval_set(conn))  # not a training label


def test_expire_cli_previews_by_default(profile, monkeypatch):
    from jobwright.cli import app

    conn = profile
    _add(conn, "https://example.com/jobs/stale", discovered_at=_ago(40))
    monkeypatch.setattr("jobwright.cli._bootstrap", lambda: None)
    res = CliRunner().invoke(app, ["expire"])
    assert res.exit_code == 0 and "Would close 1" in res.output
    assert conn.execute("SELECT funnel_stage FROM jobs").fetchone()[0] == "backlog"
    res = CliRunner().invoke(app, ["expire", "--apply"])
    assert "Closed 1" in res.output
    assert conn.execute("SELECT outcome FROM jobs").fetchone()[0] == "expired"


def test_score_stage_reports_expired_count(profile, monkeypatch):
    import jobwright.pipeline as pipeline
    import jobwright.scoring.scorer as scorer

    _add(profile, "https://example.com/jobs/stale", discovered_at=_ago(40))
    monkeypatch.setattr(scorer, "run_scoring", lambda: {"scored": 1, "errors": 0})
    monkeypatch.setattr("jobwright.discovery.cleanup.prune_after_score", lambda conn, dry_run: {})
    out = pipeline._run_score()
    assert out["expired"] == {"closed": 1, "unscored": 0, "days": 10, "slimmed": 0}  # no text to drop


def test_unused_path_import_guard():
    assert Path(__file__).exists()


def test_quiet_day_note_counts_as_reaching_the_person(tmp_path, monkeypatch):
    """An honest quiet-day note is a message: it must not look like silence to the operator."""
    import json
    import sqlite3
    from datetime import date

    import jobwright.config as config
    from jobwright import ops
    from jobwright.notify import QUIET_DAY_FILE

    monkeypatch.setattr(config, "LOG_DIR", tmp_path)
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE jobs (whatsapp_notified_at TEXT)")
    conn.execute("INSERT INTO jobs VALUES ('2026-11-20T12:00:00+00:00')")
    assert ops.days_since_last_list(conn, today=date(2026, 11, 29)) == 9
    (tmp_path / QUIET_DAY_FILE).write_text(json.dumps({"date": "2026-11-28"}))
    assert ops.days_since_last_list(conn, today=date(2026, 11, 29)) == 1
