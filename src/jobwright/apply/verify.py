"""Decide from the confirmation page whether an application was received.

The person's Claude saying "I submitted it" is never enough. ``record_submission``
(``apply/connector.py``) passes the confirmation URL and text it saw to
``verify_confirmation``:

- ``high``: a known ATS confirmation URL, or a success element (e.g.
  ``[data-testid=application-confirmation]``, ``.application-confirmation``)
  together with confirmation text.
- ``medium``: clear confirmation text on a page that no longer shows the
  form's submit button.
- ``low``: confirmation-like text but the form still looks present, or the
  URL changed without text: not enough; reported as ``unverified``.
- ``none``: error text or nothing.

Only ``high`` and ``medium`` mark a job Applied.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CONFIRM_TEXT = re.compile(
    r"thank(s| you) for (applying|your application|your interest|submitting)|"
    r"application (has been |was )?(received|submitted|sent|complete)|"
    r"we('ve| have) received your application|successfully (submitted|applied)|"
    r"your application (is|has been) (on its way|in)|you('ve| have) (successfully )?applied",
    re.I,
)
ERROR_TEXT = re.compile(
    r"(there (was|were) (an )?errors?|please (correct|fix|complete) the|is required|required field|"
    r"could not (be )?submit|submission failed|something went wrong|try again)",
    re.I,
)
CONFIRM_URL = re.compile(
    r"(/confirmation\b|/thank[-_]?you|/thanks\b|/application[-_]?submitted|/applied\b|"
    r"[?&](submitted|success)=(true|1)|greenhouse\.io/.*/confirmation|jobs\.lever\.co/.*/thanks|"
    r"ashbyhq\.com/.*/(application/)?success)",
    re.I,
)
@dataclass
class Verification:
    verified: bool
    confidence: str  # high | medium | low | none
    evidence: str


def verify_confirmation(
    *,
    url: str,
    text: str,
    success_element: bool = False,
    form_still_present: bool = False,
    url_before: str = "",
) -> Verification:
    text = " ".join((text or "").split())
    text_hit = CONFIRM_TEXT.search(text)
    error_hit = ERROR_TEXT.search(text)
    url_hit = CONFIRM_URL.search(url or "")
    if url_hit and (text_hit or success_element):
        return Verification(True, "high", f"confirmation URL {url} and text/element")
    if success_element and text_hit:
        return Verification(True, "high", f"success element + text: {text_hit.group(0)!r}")
    if url_hit and not error_hit:
        return Verification(True, "high", f"confirmation URL {url}")
    if text_hit and not form_still_present and not error_hit:
        return Verification(True, "medium", f"confirmation text: {text_hit.group(0)!r}")
    if text_hit:
        return Verification(False, "low", f"confirmation-like text but the form is still shown: "
                                          f"{text_hit.group(0)!r}")
    if error_hit:
        return Verification(False, "none", f"error text: {error_hit.group(0)!r}")
    if url_before and url and url != url_before:
        return Verification(False, "low", f"page changed to {url} without confirmation text")
    return Verification(False, "none", "no confirmation found")
