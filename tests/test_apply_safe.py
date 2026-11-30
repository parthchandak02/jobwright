"""Applying through the person's own Claude: answer bank, safety rails, picks, questions, evidence.

No network, no model calls, no hermes.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from jobwright import config
from jobwright import users as users_mod
from jobwright.apply import answers as answers_mod
from jobwright.apply import auto, evidence, hitl, safety
from jobwright.database import close_connection, get_connection, init_db, job_id_for_url

GROUP = "whatsapp:120363999999999901@g.us"
FULL_ANSWERS = {
    "work_authorized": "Yes", "requires_sponsorship": "No", "criminal_record": None, "background_check": "Yes",
    "age_18_plus": "Yes", "certify": "Yes", "privacy_consent": "Yes", "salary_expectation": "Open to discussing",
    "start_date": "Two weeks after an offer", "relocation": "No", "onsite": "Yes", "previously_worked_here": "No",
    "eeo_gender": "Decline to self-identify", "eeo_race": "Decline to self-identify",
    "eeo_hispanic": "Decline to self-identify", "eeo_veteran": "I am not a protected veteran",
    "eeo_disability": "I do not want to answer", "phone": "+1 415 555 0100", "city": "Oakland",
    "state": "CA", "country": "United States", "education_highest": "BA Economics, Example University, 2019",
    "address_line": "1 Example Street", "postal_code": "94607", "currently_in_country": "Yes",
    "willing_to_travel": "Up to 25%",
    "how_heard": "Company website",
}


@pytest.fixture
def env(monkeypatch):
    users_mod.add_user("alex", name="Alex Rivera", apply_enabled=True, whatsapp_target=GROUP)
    data = config.set_active_user("alex")
    close_connection()
    init_db()
    (data / "profile.json").write_text(json.dumps({"personal": {
        "full_name": "Alex Rivera", "email": "user1@example.com", "phone": "+1 415 555 0100",
        "city": "Oakland", "password": "never-use-this"}}), encoding="utf-8")
    tailored = data / "tailored_resumes"
    tailored.mkdir(exist_ok=True)
    (tailored / "resume.md").write_text("# Alex Rivera\nData analyst. SQL, Python, dashboards.\n", encoding="utf-8")
    (tailored / "resume.docx").write_bytes(b"PK fake docx")
    answers_mod.set_answers({k: v for k, v in FULL_ANSWERS.items() if v is not None}, source="cli")
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr("jobwright.notify.send_via_hermes", lambda text, target: sent.append((target, text)))
    monkeypatch.setenv("JOBWRIGHT_PUBLIC_BASE_URL", "https://dash.example.com")
    yield {"dir": data, "sent": sent}
    close_connection()


def add_job(url: str, *, company: str = "Example Co", title: str = "Data Analyst", score: int = 9,
            application_url: str | None = None, site: str = "greenhouse", dedupe_key: str | None = None,
            stage: str = "backlog", materials: bool = True) -> dict:
    data = Path(config.APP_DIR) / "tailored_resumes"
    conn = get_connection()
    conn.execute(
        "INSERT INTO jobs (url, title, company, site, application_url, fit_score, tailored_resume_path, "
        "tailored_resume_docx_path, cover_letter_path, dedupe_key, job_id, funnel_stage, discovered_at, "
        "full_description) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Analyse data.')",
        (url, title, company, site, application_url or url, score,
         str(data / "resume.md") if materials else None, str(data / "resume.docx") if materials else None,
         str(data / "resume.md") if materials else None, dedupe_key or f"{company}|{title}|{url[-6:]}",
         job_id_for_url(url), stage, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone())


# ---------------------------------------------------------------------------
# Answer bank
# ---------------------------------------------------------------------------


def test_answer_bank_round_trip_and_classifier(env):
    bank = answers_mod.load_answers()
    assert bank.get("work_authorized") == "Yes"
    assert bank.entry("phone")["source"] == "cli" and bank.entry("phone")["updated_at"]
    assert "criminal_record" in [s.key for s in bank.missing()]
    profile = json.loads((env["dir"] / "profile.json").read_text())
    assert profile["personal"]["full_name"] == "Alex Rivera"  # other keys kept
    assert stat.S_IMODE(os.stat(env["dir"] / "profile.json").st_mode) == 0o660
    cases = {
        "Will you now or in the future require sponsorship for employment visa status?": "requires_sponsorship",
        "Are you legally authorized to work in the United States?": "work_authorized",
        "Have you ever been convicted of a felony?": "criminal_record",
        "Do you consent to a background check?": "background_check",
        "What is your gender?": "eeo_gender",
        "Are you Hispanic or Latino?": "eeo_hispanic",
        "Are you at least 18 years of age?": "age_18_plus",
        "I certify that the information provided is true and complete": "certify",
        "What are your salary expectations?": "salary_expectation",
        "When can you start?": "start_date",
        "Are you willing to relocate?": "relocation",
        "Have you previously worked for this company?": "previously_worked_here",
    }
    for question, key in cases.items():
        assert answers_mod.is_attestation(question), question
        assert answers_mod.key_for_question(question) == key, question
    assert not answers_mod.is_attestation("Why do you want to work here?")
    assert answers_mod.is_attestation("Anything", model_category="eeo")
    assert answers_mod.key_for_question("Mobile phone number") == "phone"
    with pytest.raises(ValueError):
        answers_mod.set_answers({"not_a_key": "x"})


def test_answers_cli_show_set_missing(env, monkeypatch):
    from typer.testing import CliRunner

    from jobwright import cli

    monkeypatch.setattr(cli, "_bootstrap", lambda: None)
    r = CliRunner()
    assert r.invoke(cli.app, ["answers", "set", "criminal_record", "No"]).exit_code == 0
    out = r.invoke(cli.app, ["answers", "show"]).output
    assert "criminal_record" in out and "No" in out
    assert "All answers saved" in r.invoke(cli.app, ["answers", "missing"]).output
    assert r.invoke(cli.app, ["answers", "set", "bogus", "x"]).exit_code == 1


def _start_submission(job: dict, *, dry_run: bool = False) -> tuple[int, str]:
    rid = evidence.new_run_id()
    conn = get_connection()
    cur = conn.execute(
        "INSERT INTO submissions (run_id, job_url, job_id, company, title, dedupe_key, provider, dry_run, outcome, "
        "run_dir, started_at) VALUES (?, ?, ?, ?, ?, ?, 'test', ?, 'claimed', ?, ?)",
        (rid, job["url"], job.get("job_id"), job.get("company"), job.get("title"), job.get("dedupe_key"),
         1 if dry_run else 0, str(evidence.run_dir(rid)), datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    return int(cur.lastrowid), rid


def _fake_submission(job: dict, outcome: str = "applied", dry_run: bool = False, days_ago: int = 0) -> None:
    sid, _rid = _start_submission(job, dry_run=dry_run)
    evidence.finish_submission(sid, outcome=outcome, fields=[], needs=[], screenshots={}, transcript_path=None)
    when = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    conn = get_connection()
    conn.execute("UPDATE submissions SET started_at = ? WHERE id = ?", (when, sid))
    conn.commit()


def test_kill_switch_stops_everything(env, monkeypatch):
    monkeypatch.setenv("JOBWRIGHT_APPLY_KILL", "1")
    assert any("kill switch" in r for r in safety.check_profile("alex").reasons)
    monkeypatch.setenv("JOBWRIGHT_APPLY_KILL", "0")
    assert not safety.kill_switch_on()
    assert safety.check_profile("alex").ok


def test_apply_via_off_and_legacy_server_value(env):
    users_mod.update_user("alex", apply_enabled=False)
    assert safety.check_profile("alex").ok  # apply_enabled only decides who presses Submit
    users_mod.update_user("alex", apply_via="off")
    assert any("apply_via: off" in r for r in safety.check_profile("alex").reasons)
    with pytest.raises(ValueError):
        users_mod.update_user("alex", apply_via="server")
    assert users_mod._apply_via("server") == "off"


def test_daily_cap_and_auto_pause(env):
    job = add_job("https://jobs.example.com/a/1")
    _fake_submission(job, "applied")
    _fake_submission(job, "applied")
    assert any("daily cap" in r for r in safety.check_profile("alex").reasons)
    _fake_submission(job, "applied", dry_run=True)  # dry runs never count
    assert safety.live_submissions_today() == 2
    _fake_submission(job, "failed")
    _fake_submission(job, "unverified")
    assert safety.consecutive_failures() == 2
    assert safety.maybe_auto_pause("alex")
    user = users_mod.get_user("alex")
    assert user.apply_paused and "in a row" in user.apply_paused_reason


def test_dedupe_employer_cap_score_and_linkedin(env):
    a = add_job("https://jobs.example.com/a/1", company="Example Co, Inc.", dedupe_key="example co|analyst|sf")
    b = add_job("https://jobs.example.com/a/2", company="Example Co", dedupe_key="example co|analyst|sf")
    c = add_job("https://jobs.example.com/a/3", company="Example Co", title="Engineer", dedupe_key="example co|eng|sf")
    low = add_job("https://jobs.example.com/a/4", company="Other Co", score=7)
    li = add_job("https://www.linkedin.com/jobs/view/1234567890", company="Third Co", site="linkedin",
                 application_url="https://www.linkedin.com/jobs/view/1234567890")
    resolved = add_job("https://www.linkedin.com/jobs/view/1234567891", company="Fourth Co", site="linkedin",
                       application_url="https://boards.greenhouse.io/fourthco/jobs/1")
    assert safety.check_job(b, "alex", live=True).ok
    _fake_submission(a, "applied")
    assert any("same company and title" in r for r in safety.check_job(b, "alex", live=True).reasons)
    assert any("last 30 days" in r for r in safety.check_job(c, "alex", live=True).reasons)
    assert any("below 8" in r for r in safety.check_job(low, "alex", live=True).reasons)
    assert any("LinkedIn" in r for r in safety.check_job(li, "alex", live=True).reasons)
    assert safety.check_job(resolved, "alex", live=True).ok
    conn = get_connection()
    conn.execute("UPDATE submissions SET started_at = ?", ((datetime.now(timezone.utc) - timedelta(days=31)).isoformat(),))
    conn.commit()
    assert safety.check_job(c, "alex", live=True).ok


# ---------------------------------------------------------------------------
# Picks with a veto window
# ---------------------------------------------------------------------------


def test_pick_posts_and_veto_window(env):
    a = add_job("https://jobs.example.com/p/1", company="Alpha", score=9)
    b = add_job("https://jobs.example.com/p/2", company="Beta", score=8)
    add_job("https://jobs.example.com/p/3", company="Gamma", score=7)
    add_job("https://jobs.example.com/p/4", company="Alpha", title="Other", score=8)  # same employer
    now = datetime.now(timezone.utc)
    result = auto.pick("alex", now=now)
    picks = result["picks"]
    assert [p["job_url"] for p in picks] == [a["url"], b["url"]]
    assert picks[0]["apply_after"] == (now + timedelta(minutes=180)).isoformat(timespec="seconds")
    msg = env["sent"][-1][1]
    assert "Your Claude may apply to these from" in msg and "skip all" in msg and "1. *Data Analyst* @ Alpha" in msg
    assert auto.pick("alex", now=now)["reasons"] == ["today's picks are already made"]
    vetoed = auto.veto(2, number=True, by="whatsapp", now=now + timedelta(minutes=5))
    assert vetoed[0]["status"] == "vetoed" and vetoed[0]["vetoed_by"] == "whatsapp"
    with pytest.raises(auto.VetoError, match="already vetoed"):
        auto.veto(picks[1]["id"], now=now)
    with pytest.raises(auto.VetoError, match="Too late"):
        auto.veto(picks[0]["id"], now=now + timedelta(minutes=181))
    # The next day's pick never brings back the vetoed job.
    later = auto.candidates("alex", 5)
    assert b["url"] not in [j["url"] for j in later] and a["url"] not in [j["url"] for j in later]


def test_veto_all_and_after_deadline(env):
    add_job("https://jobs.example.com/v/1", company="Alpha")
    add_job("https://jobs.example.com/v/2", company="Beta")
    now = datetime.now(timezone.utc)
    auto.pick("alex", now=now)
    assert len(auto.veto("all", now=now)) == 2
    with pytest.raises(auto.VetoError, match="Nothing left"):
        auto.veto("all", now=now)


def test_auto_mode_has_no_veto_window(env):
    users_mod.update_user("alex", apply_mode="auto")
    add_job("https://jobs.example.com/m/1", company="Alpha")
    now = datetime.now(timezone.utc)
    picks = auto.pick("alex", now=now)["picks"]
    assert picks[0]["apply_after"] == now.isoformat(timespec="seconds")
    assert env["sent"] == []


def test_veto_cli_and_provide_cli(env, monkeypatch):
    from typer.testing import CliRunner

    from jobwright import cli

    monkeypatch.setattr(cli, "_bootstrap", lambda: None)
    add_job("https://jobs.example.com/c/1", company="Alpha")
    auto.pick("alex")
    r = CliRunner()
    res = r.invoke(cli.app, ["apply", "veto", "1", "--number", "--by", "whatsapp"])
    assert res.exit_code == 0 and "Skipped" in res.output
    res = r.invoke(cli.app, ["apply", "veto", "1", "--number"])
    assert res.exit_code == 1 and "Too late" in res.output
    row = hitl.create_pending("answer", "Do you hold a CPA license?", job={"company": "Alpha"})
    res = r.invoke(cli.app, ["apply", "provide", row["id"], "No"])
    assert res.exit_code == 0 and "Answer saved" in res.output
    assert answers_mod.load_answers().custom("Do you hold a CPA license?") == "No"
    assert r.invoke(cli.app, ["apply", "provide", row["id"], "1"]).exit_code == 1  # already resolved
    for gone in (["apply", "due"], ["apply", "auto"], ["apply", "--live"]):
        assert r.invoke(cli.app, gone).exit_code != 0


# ---------------------------------------------------------------------------
# API + Hermes prompt
# ---------------------------------------------------------------------------


@pytest.fixture
def api(env, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from jobwright.web import session as session_mod
    from jobwright.web.app import app

    monkeypatch.setenv("JOBWRIGHT_DASHBOARD_USER", "alex")
    session_mod.forget_initialized()
    with TestClient(app) as client:
        client.cookies.set("jobwright_user", "alex")
        # The app parks the process default on an empty dir; tests write as alex.
        config.set_active_user("alex")
        close_connection()
        yield client


def test_answers_api(api):
    got = api.get("/api/answers").json()
    assert got["answers"]["work_authorized"]["value"] == "Yes" and "criminal_record" in got["missing"]
    assert any(f["key"] == "eeo_gender" and f["attestation"] for f in got["fields"])
    res = api.put("/api/answers", json={"answers": {"criminal_record": "No", "pronouns": None}})
    assert res.status_code == 200 and res.json()["answers"]["criminal_record"]["source"] == "settings"
    assert api.put("/api/answers", json={"answers": {"nope": "x"}}).status_code == 400
    status = api.get("/api/apply/status").json()
    assert status["apply_mode"] == "veto" and status["apply_daily_cap"] == 2 and status["apply_min_score"] == 8


def test_pending_and_evidence_api(api):
    row = hitl.create_pending("captcha", "CAPTCHA on Example Co", job={"company": "Example Co"})
    hitl.live_screenshot_path(row["id"]).write_bytes(b"\x89PNG fake")
    assert api.get(f"/api/apply/pending/{row['id']}").json()["has_screenshot"] is True
    assert api.get(f"/api/apply/pending/{row['id']}/screenshot").status_code == 200
    assert api.post(f"/api/apply/pending/{row['id']}/provide", json={}).json()["status"] == "resolved"
    assert api.post(f"/api/apply/pending/{row['id']}/provide", json={}).status_code == 409

    job = add_job("https://jobs.example.com/e/1")
    sid, rid = _start_submission(job, dry_run=True)
    (evidence.run_dir(rid) / "review.png").write_bytes(b"\x89PNG fake")
    evidence.finish_submission(sid, outcome="dry_run", fields=[], needs=[], screenshots={"review": "review.png",
                               "evil": "../../profile.json"}, transcript_path=None)
    sub = api.get(f"/api/apply/submissions/{sid}").json()
    assert sub["outcome"] == "dry_run" and "run_dir" not in sub and "transcript_path" not in sub
    assert api.get(f"/api/apply/submissions/{sid}/screenshots/review").status_code == 200
    assert api.get(f"/api/apply/submissions/{sid}/screenshots/evil").status_code == 404


def test_veto_api(api):
    add_job("https://jobs.example.com/x/1", company="Alpha")
    pick = auto.pick("alex")["picks"][0]
    assert api.post(f"/api/apply/picks/{pick['id']}/veto").json()["picks"][0]["status"] == "vetoed"
    assert api.post(f"/api/apply/picks/{pick['id']}/veto").status_code == 409
    assert api.get(f"/api/apply/picks?job={pick['job_id']}").json()["picks"][0]["status"] == "vetoed"


def test_hermes_group_prompt_knows_veto_and_codes(env):
    from jobwright import hermes_channels as hc

    text = hc.render_system_prompt(users_mod.get_user("alex"))
    assert "jobwright --user alex apply veto --number 2 --by whatsapp" in text
    assert "jobwright --user alex apply veto all" in text
    assert "jobwright --user alex apply provide <ref> <code>" in text
    assert "Never read anyone's email" in text
