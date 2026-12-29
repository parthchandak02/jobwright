"""Nov 29 2026 "measure + small fixes": outcome check-ins, Interviewing label, warm contact per pick,
freshness ranking, 1-day dead-man, Workday off by default, daily metrics."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from typer.testing import CliRunner

from jobwright import config, followups, metrics, notify, ops
from jobwright import users as users_mod
from jobwright.database import close_connection, init_db, job_id_for_url
from jobwright.network import warm

TARGET = "whatsapp:120363999999999901@g.us"
NOW = datetime(2026, 11, 29, 18, 0, tzinfo=UTC)


def _ago(days: float, now: datetime | None = None) -> str:
    return ((now or datetime.now(UTC)) - timedelta(days=days)).isoformat()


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


def _contacts(store: dict[str, list[dict]], csv: bool = True) -> None:
    """Write a connect-stage store (job url -> ranked csv contacts) and, optionally, a connections.csv."""
    config.NETWORK_DIR.mkdir(parents=True, exist_ok=True)
    jobs = {url: {"company": "Acme", "csv_contacts": [{"company": "Acme Inc", **c} for c in cs],
                  "web_contacts": [{"first_name": "Web", "rank_score": 9}]}
            for url, cs in store.items()}
    (config.NETWORK_DIR / "job_contacts_latest.json").write_text(json.dumps({"jobs": jobs}))
    if csv:
        config.CONNECTIONS_PATH.write_text("First Name,Last Name,Company,Position\nSam,Lee,Acme,PM\n")


def _sent(monkeypatch) -> list[str]:
    sent: list[str] = []
    monkeypatch.setattr(notify, "send_via_hermes", lambda message, target: sent.append(message))
    monkeypatch.setattr(notify, "notify_lock", _no_lock)
    return sent


class _no_lock:
    def __call__(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_no_lock = _no_lock()


# 1. Outcome check-ins ----------------------------------------------------------------------------

def test_checkin_schedule_7_14_21_then_stops():
    applied = {"funnel_stage": "applied", "applied_at": _ago(7, NOW)}
    assert followups.checkin_state({**applied, "applied_at": _ago(6, NOW)}, NOW)["checkin_due"] is False
    state = followups.checkin_state(applied, NOW)
    assert state["checkin_due"] and state["checkin_open"] and not state["checkin_offer_no_response"]
    asked_today = {**applied, "checkin_asked_at": _ago(0.1, NOW)}
    assert followups.checkin_state(asked_today, NOW)["checkin_due"] is False
    # Nothing yet at day 7: asked again at 14.
    day14 = {"funnel_stage": "applied", "applied_at": _ago(14, NOW), "checkin_asked_at": _ago(7, NOW),
             "checkin_answered_at": _ago(7, NOW)}
    assert followups.checkin_state(day14, NOW)["checkin_due"] is True
    day21 = {**day14, "applied_at": _ago(21, NOW)}
    assert followups.checkin_state(day21, NOW)["checkin_offer_no_response"] is True
    # Asked at 21, nothing since: no more asks after day 28.
    day28 = {"funnel_stage": "applied", "applied_at": _ago(28, NOW), "checkin_asked_at": _ago(7, NOW)}
    assert followups.checkin_state(day28, NOW)["checkin_due"] is False
    # An old application never asked is asked once.
    old = {"funnel_stage": "applied", "applied_at": _ago(60, NOW)}
    assert followups.checkin_state(old, NOW)["checkin_due"] is True
    for done in ({"outcome": "rejected"}, {"first_response_at": _ago(1, NOW)}, {"funnel_stage": "in_progress"}):
        assert followups.checkin_state({**applied, **done}, NOW)["checkin_due"] is False


def test_due_checkins_newest_first_and_capped(profile):
    for i, days in enumerate((8, 30, 9, 12, 15)):
        _add(profile, f"https://example.com/a{i}", "applied", company=f"Co{i}", applied_at=_ago(days))
    due = followups.due_checkins(profile)
    assert [j["company"] for j in due] == ["Co0", "Co2", "Co3"]
    block = followups.format_checkins(due, "https://jw.example.com/")
    assert block.splitlines()[0] == "\U0001f4ec *Any news?*"
    assert f"Heard back from Co0? Tap: https://jw.example.com/jobs/{job_id_for_url('https://example.com/a0')}?checkin=1&list=today" \
        in block


def test_list_carries_checkins_and_drops_them_from_followups(profile, monkeypatch):
    sent = _sent(monkeypatch)
    _add(profile, "https://example.com/new", fit_score=9)
    _add(profile, "https://example.com/applied", "applied", company="Beta", applied_at=_ago(12))
    result = notify.run_notify()
    assert result["sent"] == 1 and result["checkins"] == 1 and result["followups"] == 0
    assert "Heard back from Beta? Tap:" in sent[0] and "Time to follow up" not in sent[0]
    asked = profile.execute("SELECT checkin_asked_at FROM jobs WHERE url = 'https://example.com/applied'").fetchone()
    assert asked[0]
    assert followups.due_checkins(profile) == []


def test_quiet_day_note_carries_checkins_once_a_day(profile, monkeypatch):
    sent = _sent(monkeypatch)
    _add(profile, "https://example.com/applied", "applied", company="Beta", applied_at=_ago(8))
    first = notify.run_notify()
    assert first["quiet_day"] and first["checkins"] == 1
    assert sent[0].startswith("No strong new matches today.") and "Heard back from Beta?" in sent[0]
    assert notify.run_notify()["skipped"] is True and len(sent) == 1
    assert date.today().isoformat() in notify.quiet_day_dates()


def test_record_checkin_answers(profile):
    for name in ("int", "no", "wait", "ghost"):
        _add(profile, f"https://example.com/{name}", "applied", applied_at=_ago(22))
    followups.record_checkin("https://example.com/int", "interview", profile)
    followups.record_checkin("https://example.com/no", "rejected", profile)
    followups.record_checkin("https://example.com/wait", "nothing_yet", profile)
    followups.record_checkin("https://example.com/ghost", "no_response", profile)
    rows = {r["url"].rsplit("/", 1)[1]: dict(r) for r in profile.execute(
        "SELECT url, funnel_stage, outcome, first_response_at, checkin_answer, checkin_answered_at FROM jobs")}
    assert rows["int"]["funnel_stage"] == "in_progress" and rows["int"]["first_response_at"]
    assert (rows["no"]["funnel_stage"], rows["no"]["outcome"]) == ("closed", "rejected")
    assert rows["wait"]["funnel_stage"] == "applied" and rows["wait"]["checkin_answer"] == "nothing_yet"
    assert (rows["ghost"]["funnel_stage"], rows["ghost"]["outcome"]) == ("closed", "ghosted")
    assert all(r["checkin_answered_at"] for r in rows.values())
    wait = profile.execute("SELECT * FROM jobs WHERE url = 'https://example.com/wait'").fetchone()
    assert followups.checkin_state(dict(wait))["checkin_open"] is False
    with pytest.raises(ValueError):
        followups.record_checkin("https://example.com/wait", "maybe", profile)


def test_checkin_and_messaged_api(monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    monkeypatch.setenv("JOBWRIGHT_DASHBOARD_USER", "ann")
    users_mod.add_user("ann", name="Alex Rivera")
    from jobwright.web.app import app

    with config.user_context("ann"):
        conn = init_db()
        _add(conn, "https://example.com/applied", "applied", applied_at=_ago(22))
        _add(conn, "https://example.com/back")
        _contacts({"https://example.com/back": [
            {"first_name": "Sam", "last_name": "Lee", "rank_score": 8, "position": "PM",
             "url": "https://www.linkedin.com/in/example-sam"},
            {"first_name": "Kim", "last_name": "Park", "rank_score": 6},
        ]})
    jid, back = job_id_for_url("https://example.com/applied"), job_id_for_url("https://example.com/back")
    with TestClient(app) as client:
        card = client.get(f"/api/jobs/{jid}").json()
        assert card["checkin_open"] is True and card["checkin_offer_no_response"] is True
        assert client.post(f"/api/jobs/{back}/checkin", json={"answer": "interview"}).status_code == 400
        assert client.post(f"/api/jobs/{jid}/checkin", json={"answer": "maybe"}).status_code == 422
        card = client.post(f"/api/jobs/{jid}/checkin", json={"answer": "interview"}).json()
        assert card["funnel_stage"] == "in_progress" and card["checkin_answer"] == "interview"

        intro = client.get(f"/api/jobs/{back}/connections").json()["warm_intro"]
        assert intro["first_name"] == "Sam" and intro["relation"] == "1st connection"
        assert intro["url"] == "https://www.linkedin.com/in/example-sam"
        assert len(intro["draft"].splitlines()) == 3 and "Program Manager role at Acme" in intro["draft"]
        card = client.post(f"/api/jobs/{back}/contact-messaged", json={}).json()
        assert card["contact_messaged_at"]
        card = client.post(f"/api/jobs/{back}/contact-messaged", json={"undo": True}).json()
        assert card["contact_messaged_at"] is None
        assert client.get(f"/api/jobs/{jid}/connections").json()["warm_intro"] is None
    with config.user_context("ann"):
        close_connection(config.DB_PATH)


# 2. Interviewing label -----------------------------------------------------------------------------

def test_weekly_summary_says_interviewing():
    from jobwright.summary import build_summary

    stats = {"start": "2026-11-22", "end": "2026-11-29", "found": 0, "sent": 0, "applied": 0,
             "in_progress": 2, "offer": 0, "closed": 0}
    msg = build_summary(stats, "https://jw.example.com", name="Alex")
    assert "2 jobs now Interviewing" in msg and "In Progress" not in msg


# 3. Warm contact on each pick ----------------------------------------------------------------------

def test_list_line_asks_warm_contact_only_with_connections_csv(profile, monkeypatch):
    _add(profile, "https://example.com/a", fit_score=9)
    _add(profile, "https://example.com/b", fit_score=8, title="Ops Lead")
    _contacts({"https://example.com/a": [{"first_name": "Sam", "last_name": "Lee", "rank_score": 8}]}, csv=False)
    msg = notify.run_notify(dry_run=True)["message"]
    assert "Ask " not in msg  # no connections.csv: nothing, no nag
    config.CONNECTIONS_PATH.write_text("First Name,Last Name\nSam,Lee\n")
    msg = notify.run_notify(dry_run=True)["message"]
    first, second = msg.split("*2. ")
    assert "\U0001f91d Ask Sam (1st connection)" in first and "Ask " not in second
    assert warm.warm_contacts()["https://example.com/a"]["name"] == "Sam Lee"


def test_warm_contact_needs_the_same_employer():
    assert warm.same_company("The J. M. Smucker Company", "J. M. Smucker")
    assert warm.same_company("Habitat for Humanity International - HQ", "Habitat for Humanity International")
    assert warm.same_company("Boston Consulting Group (BCG)", "Boston Consulting Group")
    assert warm.same_company("Open AI", "OpenAI")
    for job, contact in (("Kia America", "Bank of America"), ("City and County of San Francisco", "Cisco"),
                         ("Minerva University", "Columbia University"), ("ECMC Group", "Boston Consulting Group")):
        assert not warm.same_company(job, contact)
    entry = {"company": "Acme", "csv_contacts": [
        {"first_name": "Kim", "company": "Acme Labs Group", "rank_score": 9},
        {"first_name": "Sam", "company": "Acme, Inc.", "rank_score": 6},
    ]}
    assert warm._best(entry)["first_name"] == "Sam"


def test_intro_draft_is_three_template_lines():
    draft = warm.intro_draft({"first_name": "Sam"}, {"title": "Ops Lead", "company": "Acme"}, sender="Alex")
    lines = draft.splitlines()
    assert len(lines) == 3 and lines[0].startswith("Hi Sam,") and lines[2].endswith("Thank you! Alex")
    assert "—" not in draft and "–" not in draft


# 4. Freshness ---------------------------------------------------------------------------------------

def test_order_by_score_then_posting_age_and_drop_old_without_warm_contact():
    today = date(2026, 11, 29)
    jobs = [
        {"url": "old9", "fit_score": 9, "date_posted": "2026-11-10"},
        {"url": "warm9", "fit_score": 9, "date_posted": "2026-11-01"},
        {"url": "new8", "fit_score": 8, "date_posted": "2026-11-28"},
        {"url": "mid9", "fit_score": 9, "date_posted": "2026-11-25"},
        {"url": "found9", "fit_score": 9, "discovered_at": "2026-11-29T08:00:00+00:00"},
        {"url": "edge8", "fit_score": 8, "date_posted": "2026-11-19"},
    ]
    out = notify.order_by_freshness(jobs, {"warm9": {"first_name": "Sam"}}, today)
    assert [j["url"] for j in out] == ["found9", "mid9", "warm9", "new8", "edge8"]


def test_stale_postings_alone_send_the_quiet_note(profile, monkeypatch):
    _add(profile, "https://example.com/stale", fit_score=9, date_posted=_ago(15)[:10])
    result = notify.run_notify(dry_run=True)
    assert result.get("quiet_day") and "posted in the last 10 days" not in result["message"]


# 5. Dead-man at one day ------------------------------------------------------------------------------

def test_nothing_sent_for_one_day_fails(profile, tmp_path, monkeypatch):
    fixed = datetime(2026, 11, 29, 12, 0)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed if tz is None else fixed.astimezone(tz)

    monkeypatch.setattr(ops, "datetime", _Clock)
    monkeypatch.setattr(metrics, "datetime", _Clock)
    now = fixed.astimezone()
    _add(profile, "https://example.com/a", discovered_at=_ago(10, now), whatsapp_notified_at=_ago(1.2, now))
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    (config.LOG_DIR / "last_run.json").write_text(json.dumps({"errors": {}, "stages": []}))
    status = tmp_path / "BRIEF_STATUS_x"
    status.write_text("started\nnotify_skipped already\ndone RC=0\n")
    rep = ops.build_brief_report(status)
    assert rep.level == "fail" and any("nothing sent to the person for 1 day" in line for _, line in rep.problems)
    # A quiet-day note today counts as sent.
    (config.LOG_DIR / notify.QUIET_DAY_FILE).write_text(json.dumps({"date": fixed.date().isoformat()}))
    rep = ops.build_brief_report(status)
    assert not any("nothing sent" in line for _, line in rep.problems)
    assert any(line.startswith("7d use: ") for line in rep.lines)


# 6. Workday off by default --------------------------------------------------------------------------

def test_workday_is_off_unless_turned_on(monkeypatch):
    from jobwright import pipeline

    calls: list[str] = []
    monkeypatch.delenv("DISCOVER_WORKDAY", raising=False)
    monkeypatch.setattr("jobwright.discovery.jobspy.run_discovery", lambda workers=1: {"new": 0})
    monkeypatch.setattr("jobwright.discovery.impactboards.run_impact_boards", lambda workers=1: {})
    monkeypatch.setattr("jobwright.discovery.workday.run_workday_discovery",
                        lambda workers=1: calls.append("workday") or {"new": 0})
    monkeypatch.setattr(pipeline, "_dedupe", lambda: {})
    assert pipeline._run_discover()["workday"] == "skipped" and calls == []
    monkeypatch.setenv("DISCOVER_WORKDAY", "1")
    assert pipeline._run_discover()["workday"] == "ok" and calls == ["workday"]


# 7. Daily metrics -----------------------------------------------------------------------------------

def test_daily_metrics_and_cli(profile):
    now = datetime.now(UTC)
    listed = (now - timedelta(days=2)).isoformat()
    _add(profile, "https://example.com/a", "applied", whatsapp_notified_at=listed,
         applied_at=(now - timedelta(days=1)).isoformat(), site="indeed", contact_messaged_at=now.isoformat())
    _add(profile, "https://example.com/b", whatsapp_notified_at=listed, site="linkedin")
    _add(profile, "https://example.com/c", "closed", outcome="rejected", site="indeed",
         checkin_answered_at=now.isoformat(), checkin_answer="rejected")
    profile.execute("INSERT INTO stage_history (job_url, from_stage, to_stage, actor, at) "
                    "VALUES ('https://example.com/c', 'applied', 'closed', 'human', ?)", (now.isoformat(),))
    profile.commit()
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    today = now.astimezone().date()
    (config.LOG_DIR / notify.QUIET_DAY_FILE).write_text(json.dumps(
        {"date": today.isoformat(), "dates": [(today - timedelta(days=1)).isoformat()]}))

    rows = {r["date"]: r for r in metrics.daily_metrics(profile, days=14)}
    assert len(rows) == 14
    listed_day = rows[datetime.fromisoformat(listed).astimezone().date().isoformat()]
    assert listed_day["list_sent"] == 2 and listed_day["applied_72h"] == 1
    t = rows[today.isoformat()]
    assert t["quiet_note"] == 1 and t["contacts_messaged"] == 1 and t["checkin_answers"] == 1 and t["outcomes"] == 1
    assert rows[(today - timedelta(days=1)).isoformat()]["quiet_note"] == 1
    assert sum(sum(r["new_jobs"].values()) for r in rows.values()) == 3
    line = metrics.summary_line(profile)
    assert line.startswith("7d use: 1 lists (2 jobs), 2 quiet notes, 1 applied within 72h, 1 contacts messaged")

    from jobwright.cli import app

    result = CliRunner().invoke(app, ["--user", "ann", "metrics", "--days", "3"])
    assert result.exit_code == 0, result.output
    assert "Daily metrics" in result.output and "7d use:" in result.output
