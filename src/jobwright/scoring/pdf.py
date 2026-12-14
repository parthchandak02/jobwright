"""Text-to-PDF conversion for tailored resumes and cover letters.

Parses the structured text resume format, renders via an HTML/CSS template,
and exports to PDF using headless Chromium via Playwright.
"""

import logging
from html import escape
from pathlib import Path

import jobwright.config as config
from jobwright.scoring.materials_format import normalize_for_structured_parse, resolve_material_path

log = logging.getLogger(__name__)

_KNOWN_SECTIONS = frozenset({
    "SUMMARY", "PROFESSIONAL SUMMARY", "EXECUTIVE SUMMARY", "PROFILE", "OBJECTIVE",
    "TECHNICAL SKILLS", "SKILLS", "CORE COMPETENCIES", "EXPERIENCE",
    "WORK EXPERIENCE", "PROFESSIONAL EXPERIENCE", "PROJECTS", "SELECTED PROJECTS",
    "EDUCATION", "CERTIFICATIONS", "AWARDS", "PUBLICATIONS", "LEADERSHIP",
})


def _is_section_header(stripped: str) -> bool:
    """True for ALL-CAPS resume section headers, never date ranges or bullets."""
    return (
        len(stripped) > 3
        and stripped == stripped.upper()
        and any(c.isalpha() for c in stripped)
        and not any(c.isdigit() for c in stripped)
        and not stripped.startswith(("-", "*", "\u2022"))
        and ":" not in stripped
        and "|" not in stripped
    )


def has_resume_section(text: str) -> bool:
    """True when a line is a known resume section (SUMMARY, EXPERIENCE, ...).

    Any other ALL-CAPS line, such as a signed name, is not enough: cover letters
    were being laid out as resumes.
    """
    return any(line.strip() in _KNOWN_SECTIONS for line in text.splitlines())


# ── Resume Parser ────────────────────────────────────────────────────────

def parse_resume(text: str) -> dict:
    """Parse a structured text resume into sections.

    Expects a format with header lines (name, title, location, contact)
    followed by ALL-CAPS section headers (SUMMARY, TECHNICAL SKILLS, etc.).

    Args:
        text: Full resume text.

    Returns:
        {"name": str, "title": str, "location": str, "contact": str, "sections": dict}
    """
    lines = [line.rstrip() for line in text.strip().split("\n")]

    # Header: first few lines before the first section header
    header_lines: list[str] = []
    body_start = len(lines)
    saw_blank = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            saw_blank = True
            continue
        if i > 0 and _is_section_header(stripped) and (
            stripped in _KNOWN_SECTIONS or (saw_blank and "," not in stripped and "@" not in stripped)
        ):
            body_start = i
            break
        header_lines.append(stripped)

    name = header_lines[0] if len(header_lines) > 0 else ""
    title = header_lines[1] if len(header_lines) > 1 else ""
    # The header may have 3 or 4 lines depending on whether location is included
    location = ""
    contact = ""
    if len(header_lines) > 3:
        location = header_lines[2]
        contact = header_lines[3]
    elif len(header_lines) > 2:
        # Could be location or contact -- check for email/phone indicators
        if "@" in header_lines[2] or "|" in header_lines[2]:
            contact = header_lines[2]
        else:
            location = header_lines[2]

    # Split body into sections by ALL-CAPS headers
    sections: dict[str, str] = {}
    current_section: str | None = None
    current_lines: list[str] = []

    for line in lines[body_start:]:
        stripped = line.strip()
        if _is_section_header(stripped):
            if current_section:
                sections[current_section] = "\n".join(current_lines).strip()
            current_section = stripped
            current_lines = []
        else:
            current_lines.append(line)

    if current_section:
        sections[current_section] = "\n".join(current_lines).strip()

    return {
        "name": name,
        "title": title,
        "location": location,
        "contact": contact,
        "sections": sections,
    }


def parse_skills(text: str) -> list[tuple[str, str]]:
    """Parse skills section into (category, value) pairs.

    Args:
        text: The TECHNICAL SKILLS section text.

    Returns:
        List of (category_name, skills_string) tuples.
    """
    skills: list[tuple[str, str]] = []
    for line in text.strip().split("\n"):
        line = line.strip()
        if ":" in line:
            cat, val = line.split(":", 1)
            skills.append((cat.strip(), val.strip()))
    return skills


def parse_entries(text: str) -> list[dict]:
    """Parse experience/project entries from section text.

    Args:
        text: The EXPERIENCE or PROJECTS section text.

    Returns:
        List of {"title": str, "subtitle": str, "bullets": list[str]} dicts.
    """
    entries: list[dict] = []
    lines = text.strip().split("\n")
    current: dict | None = None

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(("- ", "* ", "\u2022 ")):
            if current:
                current["bullets"].append(stripped[2:].strip())
        elif current is None or (
            not stripped.startswith(("-", "*", "\u2022"))
            and len(current.get("bullets", [])) > 0
        ):
            # New entry
            if current:
                entries.append(current)
            current = {"title": stripped, "subtitle": "", "bullets": []}
        elif current and not current["subtitle"]:
            current["subtitle"] = stripped
        else:
            if current:
                current["bullets"].append(stripped)

    if current:
        entries.append(current)

    return entries


# ── HTML Template ────────────────────────────────────────────────────────

def _escape_lines(text: str) -> str:
    return "<br>".join(escape(line.strip()) for line in text.strip().splitlines() if line.strip())


def _entries_html(body: str) -> str:
    items = ""
    for e in parse_entries(body):
        bullets = "".join(f"<li>{escape(b)}</li>" for b in e["bullets"])
        subtitle = f'<div class="entry-subtitle">{escape(e["subtitle"])}</div>' if e["subtitle"] else ""
        items += (
            f'<div class="entry"><div class="entry-title">{escape(e["title"])}</div>'
            f"{subtitle}<ul>{bullets}</ul></div>"
        )
    return items


def build_html(resume: dict) -> str:
    """Build professional resume HTML from parsed data.

    Args:
        resume: Parsed resume dict from parse_resume().

    Returns:
        Complete HTML string ready for PDF rendering.
    """
    sections = resume["sections"]

    section_blocks: list[str] = []
    for heading, body in sections.items():
        upper = heading.upper()
        title_html = escape(heading.title())
        if "SKILL" in upper or upper == "CORE COMPETENCIES":
            skills = parse_skills(body)
            if skills:
                rows = "".join(
                    f'<div class="skill-row"><span class="skill-cat">{escape(cat)}:</span> {escape(val)}</div>\n'
                    for cat, val in skills
                )
                content = rows
            else:
                content = f'<div class="summary">{_escape_lines(body)}</div>'
        elif upper in (
            "EXPERIENCE",
            "WORK EXPERIENCE",
            "PROFESSIONAL EXPERIENCE",
            "PROJECTS",
            "SELECTED PROJECTS",
        ):
            content = _entries_html(body)
        elif upper == "EDUCATION":
            content = f'<div class="edu">{_escape_lines(body)}</div>'
        else:
            body_lines = [line.strip() for line in body.strip().splitlines() if line.strip()]
            bullet_prefixes = ("- ", "* ", "\u2022 ")
            if body_lines and any(line.startswith(bullet_prefixes) for line in body_lines):
                bullets = "".join(
                    f"<li>{escape(line[2:].strip() if line.startswith(bullet_prefixes) else line)}</li>"
                    for line in body_lines
                )
                content = f"<ul>{bullets}</ul>"
            else:
                content = f'<div class="summary">{_escape_lines(body)}</div>'
        section_blocks.append(f'<div class="section"><div class="section-title">{title_html}</div>{content}</div>')

    sections_html = "\n".join(section_blocks)

    # Contact line parsing
    contact = resume["contact"]
    contact_parts = [p.strip() for p in contact.split("|")] if contact else []
    contact_html = " &nbsp;|&nbsp; ".join(escape(p) for p in contact_parts)

    # Location line (may be empty)
    location_html = f'<div class="location">{escape(resume["location"])}</div>' if resume["location"] else ""

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
@page {{
    size: letter;
    margin: 0.35in 0.5in;
}}
* {{
    margin: 0;
    padding: 0;
    box-sizing: border-box;
}}
body {{
    font-family: 'Calibri', 'Segoe UI', Arial, sans-serif;
    font-size: 10pt;
    line-height: 1.35;
    color: #1a1a1a;
}}
.header {{
    text-align: center;
    margin-bottom: 4px;
    padding-bottom: 4px;
    border-bottom: 1.5px solid #2a7ab5;
}}
.name {{
    font-size: 18pt;
    font-weight: 700;
    color: #1a3a5c;
    letter-spacing: 0.5px;
}}
.title {{
    font-size: 10.5pt;
    color: #3a6b8c;
    margin: 1px 0;
}}
.location {{
    font-size: 9pt;
    color: #555;
}}
.contact {{
    font-size: 9pt;
    color: #444;
    margin-top: 1px;
}}
.contact a {{
    color: #2c3e50;
    text-decoration: none;
}}
.section {{
    margin-top: 5px;
}}
.section-title {{
    font-size: 10pt;
    font-weight: 700;
    color: #1a3a5c;
    text-transform: uppercase;
    letter-spacing: 0.8px;
    border-bottom: 1.5px solid #2a7ab5;
    padding-bottom: 1px;
    margin-bottom: 3px;
}}
.summary {{
    font-size: 9.5pt;
    color: #333;
    line-height: 1.4;
}}
.skill-row {{
    font-size: 9.5pt;
    margin: 0;
    line-height: 1.35;
}}
.skill-cat {{
    font-weight: 600;
    color: #1a3a5c;
}}
.entry {{
    margin-bottom: 4px;
    break-inside: avoid;
}}
.entry-title {{
    font-weight: 600;
    font-size: 10pt;
    color: #1a3a5c;
}}
.entry-subtitle {{
    font-size: 9pt;
    color: #4a7a9b;
    font-style: italic;
    margin-bottom: 1px;
}}
ul {{
    margin-left: 14px;
    padding: 0;
}}
li {{
    font-size: 9.5pt;
    margin-bottom: 1px;
    line-height: 1.35;
}}
.edu {{
    font-size: 10pt;
}}
</style>
</head>
<body>
<div class="header">
    <div class="name">{escape(resume['name'])}</div>
    <div class="title">{escape(resume['title'])}</div>
    {location_html}
    <div class="contact">{contact_html}</div>
</div>
{sections_html}
</body>
</html>"""


# ── PDF Renderer ─────────────────────────────────────────────────────────

def _render_chromium(html: str, output_path: str) -> None:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-dev-shm-usage"])
        try:
            page = browser.new_page()
            page.set_content(html, wait_until="networkidle")
            page.pdf(
                path=output_path,
                format="Letter",
                margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
                print_background=True,
            )
        finally:
            browser.close()


def _render_mupdf(html: str, output_path: str) -> None:
    """No-browser fallback (PyMuPDF's HTML story): plainer styling, but always a real PDF."""
    import fitz  # pymupdf

    rect = fitz.paper_rect("letter")
    where = rect + (54, 54, -54, -54)  # 0.75in margins
    story = fitz.Story(html=html)
    writer = fitz.DocumentWriter(output_path)
    more = True
    while more:
        device = writer.begin_page(rect)
        more, _ = story.place(where)
        story.draw(device)
        writer.end_page()
    writer.close()


def render_pdf(html: str, output_path: str) -> None:
    """Render HTML to a Letter PDF.

    Headless Chromium first (tried twice: on a busy machine a fresh browser can die mid-render with
    TargetClosedError), then PyMuPDF so a PDF is always made.
    """
    last: Exception | None = None
    for attempt in (1, 2):
        try:
            _render_chromium(html, output_path)
            return
        except Exception as exc:  # noqa: BLE001 - browser crash, missing Chromium, event loop
            last = exc
            log.warning("Chromium PDF attempt %d failed: %s: %s", attempt, type(exc).__name__, exc)
    try:
        _render_mupdf(html, output_path)
        log.info("PDF made without Chromium (fallback) after %s", type(last).__name__)
    except Exception:
        if last is not None:
            raise last
        raise


# ── Public API ───────────────────────────────────────────────────────────

def build_cover_letter_html(text: str) -> str:
    """Build clean paragraph HTML for an unstructured cover letter."""
    paragraphs: list[str] = []
    for raw_para in text.strip().split("\n\n"):
        cleaned = raw_para.strip()
        if not cleaned:
            continue
        lines = [escape(line.strip()) for line in cleaned.splitlines() if line.strip()]
        if lines:
            paragraphs.append(f'<p class="para">{"<br>".join(lines)}</p>')
    body_html = "\n".join(paragraphs)
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
@page {{
    size: letter;
    margin: 0.75in;
}}
* {{
    margin: 0;
    padding: 0;
    box-sizing: border-box;
}}
body {{
    font-family: 'Calibri', 'Segoe UI', Arial, sans-serif;
    font-size: 10.5pt;
    line-height: 1.5;
    color: #1a1a1a;
}}
.para {{
    margin-bottom: 12px;
}}
</style>
</head>
<body>
{body_html}
</body>
</html>"""


def convert_to_pdf(
    text_path: Path, output_path: Path | None = None, html_only: bool = False
) -> Path:
    """Convert a markdown/text resume or cover letter to PDF.

    Args:
        text_path: Path to the .md or legacy .txt file to convert.
        output_path: Optional override for the output path. Defaults to same
            name with .pdf extension.
        html_only: If True, output HTML instead of PDF.

    Returns:
        Path to the generated PDF (or HTML) file.
    """
    resolved = resolve_material_path(text_path)
    if not resolved:
        raise FileNotFoundError(f"Material file not found: {text_path}")
    text = resolved.read_text(encoding="utf-8")
    normalized = normalize_for_structured_parse(text)
    if has_resume_section(normalized):
        html = build_html(parse_resume(normalized))
    else:
        html = build_cover_letter_html(normalized)

    if html_only:
        out = output_path or resolved.with_suffix(".html")
        out = Path(out)
        out.write_text(html, encoding="utf-8")
        log.info("HTML generated: %s", out)
        return out

    out = output_path or resolved.with_suffix(".pdf")
    out = Path(out)
    render_pdf(html, str(out))
    log.info("PDF generated: %s", out)
    return out


def batch_convert(limit: int = 50) -> int:
    """Convert markdown/text files in config.TAILORED_DIR that lack PDFs.

    Scans for .md and legacy .txt files (excluding _JOB.txt sidecars), checks if a
    .pdf with the same stem already exists, and converts any that are missing.

    Args:
        limit: Maximum number of files to convert.

    Returns:
        Number of PDFs generated.
    """
    if not config.TAILORED_DIR.exists():
        log.warning("Tailored directory does not exist: %s", config.TAILORED_DIR)
        return 0

    md_files = sorted(config.TAILORED_DIR.glob("*.md"))
    txt_files = sorted(config.TAILORED_DIR.glob("*.txt"))
    candidates = [
        f for f in (*md_files, *txt_files)
        if not f.name.endswith("_JOB.txt")
        and not f.name.endswith("_CL.txt")
        and not f.name.endswith("_CL.md")
    ]

    # Filter to those without a corresponding PDF
    to_convert: list[Path] = []
    for f in candidates:
        pdf_path = f.with_suffix(".pdf")
        if not pdf_path.exists():
            to_convert.append(f)
        if len(to_convert) >= limit:
            break

    if not to_convert:
        log.info("All material files already have PDFs.")
        return 0

    log.info("Converting %d files to PDF...", len(to_convert))
    converted = 0
    for f in to_convert:
        try:
            convert_to_pdf(f)
            converted += 1
        except Exception as e:
            log.error("Failed to convert %s: %s", f.name, e)

    log.info("Done: %d/%d PDFs generated in %s", converted, len(to_convert), config.TAILORED_DIR)
    return converted
