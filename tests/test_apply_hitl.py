"""Unit coverage for apply HITL: WhatsApp messages, ask/provide, hand-off notify.

Locks down the path where Claude pauses for a person's answer or hands a filled
form back. No browser, no MCP. Placeholders only (example.com JIDs).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
import pytest

from jobwright import config
from jobwright import users as users_mod
from jobwright.apply import answers as answers_mod
from jobwright.apply import hitl
from jobwright.database import close_connection, get_connection, init_db, job_id_for_url


@pytest.fixture
def env():
    users_mod.add_user("alex", name="Alex Rivera", apply_enabled=True)
    users_mod.update_user("alex", apply_via="connector")
    data = config.set_active_user("alex")
    close_connection()
    init_db()
    (data / "profile.json").write_text(json.dumps({
        "personal": {
            "full_name": "Alex Rivera",
            "email": "user1@example.com",
            "phone": "+1 415 555 0100",
            "city": "Oakland",
        },
        "application_answers": {},
    }), encoding="utf-8")
    yield data
    close_connection()


def _job(**kw) -> dict:
    url = kw.pop("url", "https://jobs.example.com/j/1")
    base = {
        "url": url,
        "job_id": job_id_for_url(url),
        "company": "Example Co",
        "title": "Analyst",
        "site": "greenhouse",
        "application_url": "https://boards.example.com/jobs/1",
    }
    base.update(kw)
    return base


def test_wait_minutes_clamps_and_ignores_junk(monkeypatch):
    monkeypatch.setenv("JOBWRIGHT_APPLY_WAIT_MINUTES", "0")
    assert hitl.wait_minutes() == 1
    monkeypatch.setenv("JOBWRIGHT_APPLY_WAIT_MINUTES", "999")
    assert hitl.wait_minutes() == 120
    monkeypatch.setenv("JOBWRIGHT_APPLY_WAIT_MINUTES", "nope")
    assert hitl.wait_minutes() == hitl.DEFAULT_WAIT_MINUTES


def test_render_questions_and_handoff_include_links_and_notes(monkeypatch):
    monkeypatch.setenv("JOBWRIGHT_PUBLIC_BASE_URL", "https://app.example.com")
    rows = [{
        "id": "q1aaaaaa", "company": "Example Co", "prompt": "Desired pay?",
        "choices": ["100k", "150k"],
    }]
    text = hitl.render_questions(rows, title="Analyst")
    assert "Desired pay?" in text and "100k / 150k" in text
    assert "https://app.example.com/profile?tab=about#application-details" in text
    job = _job()
    handoff = hitl.render_handoff(job, "  Please  click  submit  ", "https://app.example.com/")
    assert "Analyst at Example Co" in handoff
    assert "What's left: Please click submit" in handoff
    assert "Form: https://boards.example.com/jobs/1" in handoff
    assert f"In jobwright: https://app.example.com/jobs/{job['job_id']}" in handoff
    bare = hitl.render_handoff({"title": "", "company": ""}, "", "https://app.example.com")
    assert bare.startswith("📝 A job:") and "What's left" not in bare and "Form:" not in bare


def test_ask_questions_reuses_saved_answers_and_dedupes(env):
    job = _job()
    answers_mod.set_custom_answer("Desired pay?", "150000", source="settings")
    out = hitl.ask_questions([
        {"text": "Desired pay?"},
        {"text": "When can you start?", "choices": ["ASAP", "2 weeks"], "key": "start_date"},
        {"text": "When can you start?"},
    ], job=job)
    assert out[0] == {"question": "Desired pay?", "status": "answered", "value": "150000"}
    assert out[1]["status"] == "asked" and out[1]["id"] and out[1]["choices"] == ["ASAP", "2 weeks"]
    assert out[1]["saves_to"] == "start_date"
    assert out[2]["status"] == "asked" and out[2]["id"] == out[1]["id"]
    with pytest.raises(ValueError, match="word for word"):
        hitl.ask_questions([{"text": "no"}], job=job)
    with pytest.raises(ValueError, match="Unknown answer key"):
        hitl.ask_questions([{"text": "Anything?", "key": "not_a_real_key"}], job=job)


def test_provide_answer_saves_bank_and_clears_needs_answer(env):
    job = _job()
    conn = get_connection()
    conn.execute(
        "INSERT INTO jobs (url, title, company, site, fit_score, job_id, funnel_stage, apply_status, "
        "discovered_at) VALUES (?, 'Analyst', 'Example Co', 'greenhouse', 9, ?, 'prepare', "
        "'needs_answer', ?)",
        (job["url"], job["job_id"], datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    asked = hitl.ask_questions(
        [{"text": "Do you require sponsorship to work in the US?", "key": "requires_sponsorship"}],
        job=job,
    )
    pending_id = asked[0]["id"]
    resolved = hitl.provide(pending_id, "No", by="whatsapp")
    assert resolved["status"] == "resolved"
    bank = answers_mod.load_answers()
    assert bank.custom("Do you require sponsorship to work in the US?") == "No"
    assert bank.get("requires_sponsorship") == "No"
    row = conn.execute("SELECT apply_status FROM jobs WHERE url = ?", (job["url"],)).fetchone()
    assert row["apply_status"] is None
    recent = hitl.answered_questions()
    assert any(r["id"] == pending_id and r["resolved_value"] == "No" for r in recent)


def test_provide_answer_clears_connector_needs_you_after_last_open_question(env):
    conn = get_connection()
    now = datetime.now(timezone.utc).isoformat()

    # Two open questions: 'needs you' clears only after the last open one is answered.
    job = _job(url="https://jobs.example.com/j/needs-you-multi")
    conn.execute(
        "INSERT INTO jobs (url, title, company, site, fit_score, job_id, funnel_stage, apply_status, "
        "apply_error, discovered_at) VALUES (?, 'Analyst', 'Example Co', 'greenhouse', 9, ?, 'prepare', "
        "NULL, 'needs you: Desired pay; Willing to relocate?', ?)",
        (job["url"], job["job_id"], now),
    )
    # In-progress claim with stale needs-you clears apply_error without wiping apply_status.
    in_progress = _job(url="https://jobs.example.com/j/needs-you-active")
    conn.execute(
        "INSERT INTO jobs (url, title, company, site, fit_score, job_id, funnel_stage, apply_status, "
        "apply_error, discovered_at) VALUES (?, 'Analyst', 'Example Co', 'greenhouse', 9, ?, 'prepare', "
        "'in_progress', 'needs you: Desired pay', ?)",
        (in_progress["url"], in_progress["job_id"], now),
    )
    # Failed job keeps its failure error even if an answer is provided for it.
    failed = _job(url="https://jobs.example.com/j/failed-error")
    conn.execute(
        "INSERT INTO jobs (url, title, company, site, fit_score, job_id, funnel_stage, apply_status, "
        "apply_error, discovered_at) VALUES (?, 'Analyst', 'Example Co', 'greenhouse', 9, ?, 'prepare', "
        "'failed', 'failed: form crashed', ?)",
        (failed["url"], failed["job_id"], now),
    )
    # An already-expired sibling question does not block clearing 'needs you'.
    with_expired = _job(url="https://jobs.example.com/j/needs-you-expired")
    conn.execute(
        "INSERT INTO jobs (url, title, company, site, fit_score, job_id, funnel_stage, apply_status, "
        "apply_error, discovered_at) VALUES (?, 'Analyst', 'Example Co', 'greenhouse', 9, ?, 'prepare', "
        "NULL, 'needs you: Notice period?', ?)",
        (with_expired["url"], with_expired["job_id"], now),
    )
    conn.commit()

    asked = hitl.ask_questions(
        [{"text": "Desired pay?"}, {"text": "Willing to relocate?"}],
        job=job,
    )
    hitl.provide(asked[0]["id"], "150000", by="whatsapp")
    row = conn.execute("SELECT apply_status, apply_error FROM jobs WHERE url = ?", (job["url"],)).fetchone()
    assert row["apply_status"] is None
    assert row["apply_error"] == "needs you: Desired pay; Willing to relocate?"

    hitl.provide(asked[1]["id"], "Yes", by="whatsapp")
    row = conn.execute("SELECT apply_status, apply_error FROM jobs WHERE url = ?", (job["url"],)).fetchone()
    assert row["apply_status"] is None
    assert row["apply_error"] is None

    active_q = hitl.ask_questions([{"text": "Start date?"}], job=in_progress)
    hitl.provide(active_q[0]["id"], "2 weeks", by="dashboard")
    active_row = conn.execute(
        "SELECT apply_status, apply_error FROM jobs WHERE url = ?", (in_progress["url"],)
    ).fetchone()
    assert active_row["apply_status"] == "in_progress"
    assert active_row["apply_error"] is None

    failed_q = hitl.ask_questions([{"text": "Work setup preference?"}], job=failed)
    hitl.provide(failed_q[0]["id"], "Remote", by="dashboard")
    failed_row = conn.execute(
        "SELECT apply_status, apply_error FROM jobs WHERE url = ?", (failed["url"],)
    ).fetchone()
    assert failed_row["apply_status"] == "failed"
    assert failed_row["apply_error"] == "failed: form crashed"

    exp_qs = hitl.ask_questions([{"text": "Notice period?"}, {"text": "Referral name?"}], job=with_expired)
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    conn.execute("UPDATE pending_inputs SET expires_at = ? WHERE id = ?", (past, exp_qs[1]["id"]))
    conn.commit()
    hitl.provide(exp_qs[0]["id"], "2 weeks", by="whatsapp")
    exp_row = conn.execute(
        "SELECT apply_status, apply_error FROM jobs WHERE url = ?", (with_expired["url"],)
    ).fetchone()
    assert exp_row["apply_status"] is None
    assert exp_row["apply_error"] is None



def test_provide_refusals(env):
    row = hitl.create_pending("email_code", "Paste the code", job=_job())
    with pytest.raises(hitl.ProvideError, match="No request"):
        hitl.provide("zzzzzzzz", "123456")
    with pytest.raises(hitl.ProvideError, match=f"Empty value for email_code request {row['id']}"):
        hitl.provide(row["id"], "   ")
    with pytest.raises(hitl.ProvideError, match=f"verification code for request {row['id']} \\(got 65 chars, max 64\\)"):
        hitl.provide(row["id"], "x" * 65)
    assert hitl.provide(row["id"], "123456")["status"] == "resolved"
    assert hitl.get_pending(row["id"])["resolved_value"] is None  # codes are never stored
    with pytest.raises(hitl.ProvideError, match="already resolved"):
        hitl.provide(row["id"], "123456")
    expired = hitl.create_pending("captcha", "CAPTCHA", job=_job(url="https://jobs.example.com/j/2"))
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="seconds")
    conn = get_connection()
    conn.execute("UPDATE pending_inputs SET expires_at = ? WHERE id = ?", (past, expired["id"]))
    conn.commit()
    with pytest.raises(hitl.ProvideError, match="expired"):
        hitl.provide(expired["id"], "solved")


def test_notify_paths_stamp_and_skip_without_chat(env, monkeypatch, caplog):
    monkeypatch.setenv("JOBWRIGHT_PUBLIC_BASE_URL", "https://app.example.com")
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr("jobwright.notify.send_via_hermes", lambda msg, target: sent.append((target, msg)))

    users_mod.update_user("alex", whatsapp_target="")
    row = hitl.create_pending("answer", "Desired pay?", job=_job())
    with caplog.at_level("WARNING", logger="jobwright.apply.hitl"):
        assert hitl.notify_questions([row], "alex") is False
        assert hitl.notify_handoff(_job(), "click submit", "alex") is False
    assert not sent
    msgs = [r.message for r in caplog.records]
    assert any("No WhatsApp target for user alex" in m and "pending questions" in m and row["id"] in m for m in msgs)
    assert any("No WhatsApp target for user alex" in m and "hand-off" in m and "Example Co" in m for m in msgs)

    users_mod.update_user("alex", whatsapp_target="whatsapp:120363999999999901@g.us")
    assert hitl.notify_questions([row], "alex") is True
    assert sent and "Desired pay?" in sent[-1][1]
    stamped = hitl.get_pending(row["id"])
    assert stamped and stamped["notified_at"]
    # Already notified: notify_questions skips those rows.
    assert hitl.notify_questions([stamped], "alex") is False

    other = hitl.create_pending(
        "answer", "When can you start?", job=_job(url="https://jobs.example.com/j/3"),
        choices=["ASAP"],
    )
    assert hitl.notify_questions([other], "alex", title="Analyst") is True
    assert "When can you start?" in sent[-1][1]
    assert hitl.get_pending(other["id"])["notified_at"]

    assert hitl.notify_handoff(_job(), "Need your click", "alex") is True
    assert "Need your click" in sent[-1][1]


def test_notify_handoff_treats_uncertain_as_sent(env, monkeypatch, caplog):
    from jobwright.notify import SendUncertain

    users_mod.update_user("alex", whatsapp_target="whatsapp:120363999999999901@g.us")
    job = _job()

    def boom(_msg, _target):
        raise SendUncertain("timeout")

    monkeypatch.setattr("jobwright.notify.send_via_hermes", boom)
    with caplog.at_level("WARNING", logger="jobwright.apply.hitl"):
        assert hitl.notify_handoff(job, "notes", "alex") is True
    assert any(
        "hand-off send uncertain" in r.message and "alex" in r.message and job["job_id"] in r.message
        and "Example Co" in r.message
        for r in caplog.records
    )

    caplog.clear()

    def hard(_msg, _target):
        raise RuntimeError("bridge down")

    monkeypatch.setattr("jobwright.notify.send_via_hermes", hard)
    with caplog.at_level("WARNING", logger="jobwright.apply.hitl"):
        assert hitl.notify_handoff(job, "notes", "alex") is False
    assert any(
        "Posting hand-off for user alex" in r.message and job["job_id"] in r.message
        and "(RuntimeError): bridge down" in r.message
        for r in caplog.records
    )


def test_notify_questions_logs_uncertain_and_failures(env, monkeypatch, caplog):
    from jobwright.notify import SendUncertain

    users_mod.update_user("alex", whatsapp_target="whatsapp:120363999999999901@g.us")
    q1 = hitl.create_pending("answer", "Salary range?", job=_job(url="https://jobs.example.com/j/5"))

    monkeypatch.setattr("jobwright.notify.send_via_hermes", lambda _m, _t: (_ for _ in ()).throw(SendUncertain("slow")))
    with caplog.at_level("WARNING", logger="jobwright.apply.hitl"):
        assert hitl.notify_questions([q1], "alex", title="Analyst") is True
    msgs = [r.message for r in caplog.records]
    assert any("send uncertain" in m and q1["id"] in m and "alex" in m for m in msgs)

    caplog.clear()
    q2 = hitl.create_pending("answer", "Relocation?", job=_job(url="https://jobs.example.com/j/7"))

    def fail(_m, _t):
        raise ConnectionError("gateway refused")

    monkeypatch.setattr("jobwright.notify.send_via_hermes", fail)
    with caplog.at_level("WARNING", logger="jobwright.apply.hitl"):
        assert hitl.notify_questions([q2], "alex", title="Analyst") is False
    msgs = [r.message for r in caplog.records]
    assert any(
        f"Posting questions ({q2['id']})" in m and "alex" in m and "(ConnectionError): gateway refused" in m
        for m in msgs
    )


def test_notify_logs_never_include_whatsapp_target(env, monkeypatch, caplog):
    """Failure and uncertain-send warnings name the user and ids, never the number or group id."""
    from jobwright.notify import SendUncertain

    person = "whatsapp:120363999999999901@g.us"
    ops = "whatsapp:14155550100@s.whatsapp.net"
    users_mod.update_user("alex", whatsapp_target=person)
    monkeypatch.setenv("JOBWRIGHT_OPS_TARGET", ops)

    for exc in (SendUncertain("slow"), ConnectionError("gateway refused")):
        def send(_m, _t, exc=exc):
            raise exc

        monkeypatch.setattr("jobwright.notify.send_via_hermes", send)
        q = hitl.create_pending("answer", "Salary range?", job=_job(url=f"https://jobs.example.com/q/{id(exc)}"))
        with caplog.at_level("DEBUG", logger="jobwright.apply.hitl"):
            hitl.notify_questions([q], "alex", title="Analyst")
            hitl.notify_handoff(_job(), "Need your click", "alex")

    text = caplog.text
    assert "alex" in text
    for secret in (person, ops, "120363999999999901", "14155550100"):
        assert secret not in text


def test_meta_logs_error_context(env, monkeypatch, caplog):
    row = hitl.create_pending("answer", "Notice period?", job=_job(url="https://jobs.example.com/j/9"))
    conn = get_connection()
    conn.execute("UPDATE pending_inputs SET meta_json = '{bad json' WHERE id = ?", (row["id"],))
    conn.commit()
    with caplog.at_level("WARNING", logger="jobwright.apply.hitl"):
        loaded = hitl.get_pending(row["id"])
    assert loaded is not None and loaded["choices"] == []
    assert any("Invalid meta_json" in r.message and row["id"] in r.message for r in caplog.records)

    caplog.clear()
    conn.execute("UPDATE pending_inputs SET meta_json = '[\"not-a-dict\"]' WHERE id = ?", (row["id"],))
    conn.commit()
    with caplog.at_level("WARNING", logger="jobwright.apply.hitl"):
        loaded = hitl.get_pending(row["id"])
    assert loaded is not None and loaded["choices"] == []
    assert any("Unexpected meta_json type list" in r.message and row["id"] in r.message for r in caplog.records)
