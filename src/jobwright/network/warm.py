"""Warm contact per job: the connect stage's best 1st-degree contact, for the list and the drawer.

The connect stage (per_job.py) ranks the person's connections.csv contacts per
job into ``network/job_contacts_latest.json`` (``csv_contacts``, best first).
This module only reads that: no LLM, no scraping. Without a connections.csv
nothing is returned, so a person who never uploaded one sees nothing.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import jobwright.config as config
from jobwright.network.per_job import _norm_company, load_job_contacts

RELATION = "1st connection"


def _company_key(name: str | None) -> str:
    """Company name without "(BCG)", " - HQ", a leading "The", legal suffixes, spaces or case."""
    text = re.sub(r"\([^)]*\)", " ", name or "")
    text = re.split(r"\s+[-|]\s+", text)[0]
    text = re.sub(r"^\s*the\s+", "", text, flags=re.IGNORECASE)
    return _norm_company(re.sub(r"[^\w\s]", " ", text).strip()).replace(" ", "")


def same_company(a: str | None, b: str | None) -> bool:
    """Strict match for a warm intro. The connect stage matches loosely (any shared word, so
    "Bank of America" for "Kia America"); asking someone only makes sense at the same employer."""
    ka, kb = _company_key(a), _company_key(b)
    return bool(ka) and ka == kb


def has_connections() -> bool:
    try:
        return config.CONNECTIONS_PATH.exists()
    except OSError:
        return False


def _best(entry: dict, company: str | None = None) -> dict | None:
    company = company or entry.get("company")
    contacts = [c for c in (entry.get("csv_contacts") or []) if isinstance(c, dict)
                and (c.get("first_name") or "").strip() and same_company(c.get("company"), company)]
    if not contacts:
        return None
    best = max(contacts, key=lambda c: int(c.get("rank_score") or 0))
    first = best["first_name"].strip()
    last = (best.get("last_name") or "").strip()
    url = (best.get("url") or "").strip()
    return {
        "first_name": first,
        "name": f"{first} {last}".strip(),
        "position": (best.get("position") or "").strip() or None,
        "company": (best.get("company") or "").strip() or None,
        "relation": RELATION,
        "url": url if "linkedin.com/" in url.lower() else None,
    }


def warm_contacts() -> dict[str, dict]:
    """{job url: best ranked 1st-degree contact} for every job the connect stage covered."""
    if not has_connections():
        return {}
    store = load_job_contacts()
    jobs: Any = store.get("jobs") if isinstance(store.get("jobs"), dict) else {}
    out: dict[str, dict] = {}
    for url, entry in jobs.items():
        if isinstance(entry, dict):
            best = _best(entry)
            if best:
                out[url] = best
    return out


def warm_contact_for(url: str) -> dict | None:
    return warm_contacts().get(url)


def ask_line(contact: dict) -> str:
    """The daily list's line under a job: "Ask Alex (1st connection)"."""
    return f"\U0001f91d Ask {contact['first_name']} ({contact.get('relation') or RELATION})"


def _sender_first_name() -> str:
    try:
        personal = (config.load_profile() or {}).get("personal") or {}
    except Exception:  # noqa: BLE001 - a draft without a sign-off beats no draft
        return ""
    name = (personal.get("preferred_name") or personal.get("first_name") or personal.get("full_name") or "").strip()
    return name.split()[0] if name else ""


def intro_draft(contact: dict, job: dict, sender: str | None = None) -> str:
    """Three-line message from a fixed template (no LLM)."""
    sender = _sender_first_name() if sender is None else sender
    title = (job.get("title") or "").strip() or "a role"
    company = (job.get("company") or "").strip() or contact.get("company") or "your company"
    sign = f" {sender}" if sender else ""
    return "\n".join([
        f"Hi {contact['first_name']}, hope you are doing well!",
        f"I'm applying for the {title} role at {company} and would love to hear what the team is like.",
        f"Would you be open to a quick chat, or to referring me? Thank you!{sign}",
    ])


def warm_intro(url: str, job: dict) -> dict | None:
    """Drawer payload: the contact, the draft and when it was marked messaged."""
    contact = warm_contact_for(url)
    if not contact:
        return None
    return {**contact, "draft": intro_draft(contact, job), "messaged_at": job.get("contact_messaged_at")}


def record_messaged(url: str, conn=None, undo: bool = False) -> str | None:
    """Stamp (or clear) ``contact_messaged_at``; returns the new value."""
    from jobwright.database import get_connection

    conn = conn or get_connection()
    at = None if undo else datetime.now(UTC).isoformat()
    conn.execute("UPDATE jobs SET contact_messaged_at = ? WHERE url = ?", (at, url))
    conn.commit()
    return at
