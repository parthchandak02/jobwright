"""jobwright configuration: paths, platform detection, user data."""

import os
import platform
import shutil
import stat
import sys
import types
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

# ---------------------------------------------------------------------------
# Per-user path state
#
# Every per-user path (DB_PATH, APP_DIR, ...) lives on a _PathState object. The
# CLI mutates the process-wide default (one process = one user). The web app
# binds a fresh state per request via user_context(), stored in a ContextVar so
# concurrent requests for different users never see each other's paths.
# Module attribute access (config.DB_PATH) and assignment (tests' monkeypatch)
# are routed to the active state through properties on the module class.
# ---------------------------------------------------------------------------

_PATH_FIELDS = (
    "ACTIVE_USER_ID",
    "APP_DIR",
    "DB_PATH",
    "PROFILE_PATH",
    "RESUME_DIR",
    "RESUME_PDF_PATH",
    "RESUME_MD_PATH",
    "RESUME_PATH",
    "COVER_LETTER_INPUT_DIR",
    "COVER_LETTER_TEMPLATE_PATH",
    "COVER_LETTER_EXAMPLES_DIR",
    "SEARCH_CONFIG_PATH",
    "ENV_PATH",
    "CONNECTIONS_PATH",
    "TARGETS_PATH",
    "REFERENCES_DIR",
    "REFERENCES_INBOX_DIR",
    "TAILORED_DIR",
    "COVER_LETTER_DIR",
    "LOG_DIR",
    "NETWORK_DIR",
    "CHROME_WORKER_DIR",
    "APPLY_WORKER_DIR",
)


class _PathState:
    __slots__ = _PATH_FIELDS

    def __init__(self, app_dir: Path, user_id: str | None = None) -> None:
        self.ACTIVE_USER_ID = user_id
        self.point_at(app_dir)

    def point_at(self, app_dir: Path) -> None:
        self.APP_DIR = app_dir
        self.DB_PATH = app_dir / "jobwright.db"
        self.PROFILE_PATH = app_dir / "profile.json"
        self.RESUME_DIR = app_dir / "resume"
        self.COVER_LETTER_INPUT_DIR = app_dir / "cover-letter"
        self.COVER_LETTER_TEMPLATE_PATH = self.COVER_LETTER_INPUT_DIR / "template.txt"
        self.COVER_LETTER_EXAMPLES_DIR = self.COVER_LETTER_INPUT_DIR / "examples"
        self.SEARCH_CONFIG_PATH = app_dir / "searches.yaml"
        self.ENV_PATH = app_dir / ".env"
        self.CONNECTIONS_PATH = app_dir / "connections.csv"
        self.TARGETS_PATH = app_dir / "target_companies.yaml"
        self.REFERENCES_DIR = app_dir / "references"
        self.REFERENCES_INBOX_DIR = self.REFERENCES_DIR / "inbox"
        self.TAILORED_DIR = app_dir / "tailored_resumes"
        self.COVER_LETTER_DIR = app_dir / "cover_letters"
        self.LOG_DIR = app_dir / "logs"
        self.NETWORK_DIR = app_dir / "network"
        self.CHROME_WORKER_DIR = app_dir / "chrome-workers"
        self.APPLY_WORKER_DIR = app_dir / "apply-workers"
        self.refresh_resume_paths()

    def refresh_resume_paths(self) -> None:
        """PDF is source of truth; markdown is derived."""
        structured_pdf = self.RESUME_DIR / "base.pdf"
        legacy_pdf = self.APP_DIR / "resume.pdf"
        if structured_pdf.exists() or not legacy_pdf.exists():
            self.RESUME_PDF_PATH = structured_pdf
        else:
            self.RESUME_PDF_PATH = legacy_pdf
        self.RESUME_MD_PATH = self.RESUME_DIR / "base.md"
        self.RESUME_PATH = self.RESUME_MD_PATH


_DEFAULT_STATE = _PathState(Path(os.environ.get("JOBWRIGHT_DIR", Path.home() / ".jobwright")))
_STATE_CTX: ContextVar[_PathState | None] = ContextVar("jobwright_user_paths", default=None)


def _state() -> _PathState:
    return _STATE_CTX.get() or _DEFAULT_STATE


class _ConfigModule(types.ModuleType):
    pass


def _field_property(name: str) -> property:
    return property(
        lambda _self: getattr(_state(), name),
        lambda _self, value: setattr(_state(), name, value),
    )


for _name in _PATH_FIELDS:
    setattr(_ConfigModule, _name, _field_property(_name))

sys.modules[__name__].__class__ = _ConfigModule

# Package-shipped config (YAML registries)
PACKAGE_DIR = Path(__file__).parent
CONFIG_DIR = PACKAGE_DIR / "config"


def set_app_dir(path: Path | str) -> Path:
    """Point all path constants at a new JOBWRIGHT_DIR (active state only).

    In the CLI this is the process-wide default. Inside user_context() it only
    affects the current request. Always read paths via `jobwright.config.X`.
    """
    app_dir = Path(path).expanduser().resolve()
    state = _state()
    state.point_at(app_dir)
    if _STATE_CTX.get() is None:
        os.environ["JOBWRIGHT_DIR"] = str(app_dir)
    return app_dir


def refresh_user_material_paths() -> None:
    """Resolve resume paths: PDF is source of truth; markdown is derived."""
    _state().refresh_resume_paths()


@contextmanager
def user_context(user_id: str) -> Iterator[Path]:
    """Bind a registry user's paths to the current context (web requests).

    Does not touch the process-wide default or os.environ, so concurrent
    requests for different users are isolated.
    """
    from jobwright.users import get_user

    user = get_user(user_id)
    if user is None:
        raise ValueError(f"Unknown user: {user_id}")
    state = _PathState(user.resolve_data_dir().expanduser().resolve(), user.user_id)
    token = _STATE_CTX.set(state)
    try:
        yield state.APP_DIR
    finally:
        _STATE_CTX.reset(token)


def user_relative_path(relative: str) -> Path:
    """Resolve a profile path inside the active user's APP_DIR.

    Profile paths come from user-editable ``profile.json``, so they are
    confined to that user's folder: anything that resolves outside it
    (``..``, symlinks, another user's absolute path) raises ValueError.
    An absolute path is only accepted when it already points inside APP_DIR.
    """
    root = Path(_state().APP_DIR).resolve()
    p = Path(str(relative)).expanduser()
    candidate = (p if p.is_absolute() else root / p).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"Path is outside this profile's folder: {relative}")
    return candidate


def _profile_path_option(profile: dict | None, key: str) -> Path | None:
    rel = (profile or {}).get(key)
    if not rel:
        return None
    try:
        return user_relative_path(str(rel))
    except (ValueError, OSError):
        return None


def cover_letter_template_path(profile: dict | None = None) -> Path:
    """Cover letter skeleton (input), not generated output."""
    s = _state()
    candidate = _profile_path_option(profile, "cover_letter_template")
    if candidate is not None and candidate.exists():
        return candidate
    if s.COVER_LETTER_TEMPLATE_PATH.exists():
        return s.COVER_LETTER_TEMPLATE_PATH
    legacy = s.REFERENCES_DIR / "cover_letter_template.txt"
    return legacy if legacy.exists() else s.COVER_LETTER_TEMPLATE_PATH


def cover_letter_examples_dir(profile: dict | None = None) -> Path:
    """Directory of real sent cover letters (input examples)."""
    s = _state()
    candidate = _profile_path_option(profile, "cover_letter_examples_dir")
    if candidate is not None and candidate.is_dir():
        return candidate
    if s.COVER_LETTER_EXAMPLES_DIR.is_dir():
        return s.COVER_LETTER_EXAMPLES_DIR
    legacy = s.REFERENCES_DIR / "cover_letter_examples"
    return legacy if legacy.is_dir() else s.COVER_LETTER_EXAMPLES_DIR


def load_cover_letter_materials(profile: dict | None = None) -> tuple[str, list[str]]:
    """Load template text and example letter bodies for prompt injection.

    Cover letter examples are PDFs in ``cover-letter/examples/`` (markdown cache
    as sibling ``.md``). ``.txt`` examples are not used.
    """
    from jobwright.resume import cached_pdf_markdown

    template_path = cover_letter_template_path(profile)
    template = ""
    if template_path.is_file() and template_path.suffix.lower() == ".pdf":
        template = cached_pdf_markdown(template_path, template_path.with_suffix(".md")).strip()

    examples: list[str] = []
    examples_dir = cover_letter_examples_dir(profile)
    if not examples_dir.is_dir():
        return template, examples

    for path in sorted(examples_dir.glob("*.pdf")):
        if not path.is_file():
            continue
        text = cached_pdf_markdown(path, path.with_suffix(".md")).strip()
        if text:
            examples.append(text)
    return template, examples


def join_cover_letter_examples(
    examples: list[str], *, per_max: int = 2500, total_max: int = 12000
) -> str:
    """Concatenate example letters for tailor/cover prompts."""
    chunks: list[str] = []
    used = 0
    for i, raw in enumerate(examples, start=1):
        piece = raw.strip()[:per_max]
        if not piece:
            continue
        block = f"EXAMPLE {i}:\n{piece}"
        if used + len(block) > total_max:
            break
        chunks.append(block)
        used += len(block) + 5
    return "\n---\n".join(chunks)


def set_active_user(user_id: str) -> Path:
    """Resolve a registry user and switch APP_DIR to their data directory."""
    from jobwright.users import get_user

    user = get_user(user_id)
    if user is None:
        raise SystemExit(
            f"Unknown user '{user_id}'. Run: jobwright users list\n"
            f"Or add one: jobwright users add {user_id}"
        )
    _state().ACTIVE_USER_ID = user.user_id
    return set_app_dir(user.resolve_data_dir())


def get_active_user_id() -> str | None:
    return _state().ACTIVE_USER_ID


def get_chrome_path() -> str:
    """Auto-detect Chrome/Chromium executable path, cross-platform.

    Override with CHROME_PATH environment variable.
    """
    env_path = os.environ.get("CHROME_PATH")
    if env_path and Path(env_path).exists():
        return env_path

    system = platform.system()

    if system == "Windows":
        candidates = [
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        ]
    elif system == "Darwin":
        candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
    else:  # Linux
        candidates = []
        for name in ("google-chrome", "google-chrome-stable", "chromium-browser", "chromium"):
            found = shutil.which(name)
            if found:
                candidates.append(Path(found))

    for c in candidates:
        if c and c.exists():
            return str(c)

    # Fall back to PATH search
    for name in ("google-chrome", "google-chrome-stable", "chromium-browser", "chromium", "chrome"):
        found = shutil.which(name)
        if found:
            return found

    raise FileNotFoundError(
        "Chrome/Chromium not found. Install Chrome or set CHROME_PATH environment variable."
    )



def secure_dir(path: Path) -> None:
    """Keep a profile directory private without breaking a shared-group layout.

    Default: owner only (0700). A directory with the setgid bit (the VPS layout: the API user and
    Hermes share group ``jwdata``, with ACLs) keeps 2770 instead, because 0700 also zeroes the
    ACL mask and locks the other service out of logs and state.
    """
    try:
        mode = path.stat().st_mode
        path.chmod(0o2770 if mode & stat.S_ISGID else 0o700)
    except OSError:
        pass

def ensure_dirs():
    """Create all required directories."""
    s = _state()
    for d in [
        s.APP_DIR, s.RESUME_DIR, s.COVER_LETTER_INPUT_DIR, s.COVER_LETTER_EXAMPLES_DIR,
        s.TAILORED_DIR, s.COVER_LETTER_DIR, s.LOG_DIR, s.NETWORK_DIR,
        s.CHROME_WORKER_DIR, s.APPLY_WORKER_DIR, s.REFERENCES_DIR, s.REFERENCES_INBOX_DIR,
    ]:
        d.mkdir(parents=True, exist_ok=True)
    secure_dir(s.APP_DIR)


# Mode for per-user files the API and the daily brief both read (profile.json,
# searches.yaml, the resume, users.yaml). Privacy comes from the directory
# (secure_dir: 0700, or 2770 in the shared setgid layout). Never 0600 here: on
# the VPS chmod 0600 zeroes the ACL mask and the brief (another user) gets
# PermissionError on its own profile (the Nov 2026 outage).
SHARED_FILE_MODE = 0o660


def write_text_atomic(path: Path, content: str | bytes) -> None:
    """Atomically replace ``path`` (temp file in the same dir, then rename) with mode 0660."""
    import tempfile

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content.encode("utf-8") if isinstance(content, str) else content)
        os.chmod(tmp, SHARED_FILE_MODE)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class ProfileUnreadableError(RuntimeError):
    """profile.json exists but cannot be read or parsed (permissions, bad JSON)."""


def write_private_text(path: Path, content: str) -> None:
    """Write a file with owner-only permissions (secrets, MCP configs)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def get_agent_provider() -> str:
    """Return configured stage-6 agent provider name.

    ``anthropic`` (default) is the safe tool-driven agent in apply/agent.py.
    ``cursor-sdk`` / ``cursor-cli`` / ``claude`` are legacy and dry-run only.
    """
    load_env()
    return os.environ.get("AGENT_PROVIDER", "anthropic").lower()


def has_apply_agent() -> bool:
    """Check if stage-6 agent backend is available."""
    load_env()
    provider = get_agent_provider()
    if provider == "anthropic":
        return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    if provider == "cursor-sdk":
        return bool(os.environ.get("CURSOR_API_KEY"))
    if provider == "cursor-cli":
        return shutil.which("agent") is not None
    if provider == "claude":
        return shutil.which("claude") is not None
    return False


def load_profile() -> dict:
    """Load user profile from ~/.jobwright/profile.json."""
    path = _state().PROFILE_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"Profile not found at {path}. Run `jobwright init` first."
        )
    return read_profile_file(path)


def read_profile_file(path: Path) -> dict:
    """Parse profile.json. Missing raises FileNotFoundError; any other failure
    (permissions, bad JSON) raises ProfileUnreadableError naming the file and the error,
    so callers that treat "missing" as "use defaults" never swallow a real outage."""
    import json

    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise ProfileUnreadableError(f"cannot read {path}: {type(exc).__name__}: {exc.strerror or exc}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ProfileUnreadableError(f"cannot parse {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ProfileUnreadableError(f"cannot parse {path}: expected a JSON object")
    return data


def load_search_config() -> dict:
    """Load search configuration from ~/.jobwright/searches.yaml."""
    import yaml
    path = _state().SEARCH_CONFIG_PATH
    if not path.exists():
        # Fall back to package-shipped example
        example = CONFIG_DIR / "searches.example.yaml"
        if example.exists():
            return yaml.safe_load(example.read_text(encoding="utf-8")) or {}
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def load_location_filters(search_cfg: dict | None = None) -> tuple[list[str], list[str]]:
    """Return (accept_patterns, reject_patterns) from search config.

    Supports both legacy root keys (location_accept, location_reject_non_remote)
    and nested location.accept_patterns / location.reject_patterns.
    """
    if search_cfg is None:
        search_cfg = load_search_config()
    location_cfg = search_cfg.get("location", {}) or {}
    accept = search_cfg.get("location_accept") or location_cfg.get("accept_patterns") or []
    reject = search_cfg.get("location_reject_non_remote") or location_cfg.get("reject_patterns") or []
    return accept, reject


def load_sites_config() -> dict:
    """Load sites.yaml configuration (sites list, manual_ats, blocked, etc.)."""
    import yaml
    path = CONFIG_DIR / "sites.yaml"
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def is_manual_ats(url: str | None) -> bool:
    """Check if a URL routes through an ATS that requires manual application."""
    if not url:
        return False
    sites_cfg = load_sites_config()
    domains = sites_cfg.get("manual_ats", [])
    url_lower = url.lower()
    return any(domain in url_lower for domain in domains)


def load_blocked_sites() -> tuple[set[str], list[str]]:
    """Load discovery-blocked sites and URL patterns from sites.yaml.

    These never surface in digest, materials, or apply. LinkedIn lives under
    apply_blocked instead (brief OK, auto-apply never).

    Returns:
        (blocked_site_names, blocked_url_patterns)
    """
    cfg = load_sites_config()
    blocked = cfg.get("blocked", {})
    sites = set(blocked.get("sites", []))
    patterns = list(blocked.get("url_patterns", []) or [])
    return sites, patterns


def load_apply_blocked() -> tuple[set[str], list[str]]:
    """Load apply-blocked sites and URL patterns from sites.yaml.

    Jobs matching these still get the full brief (tailor/cover/docx/connect/
    digest) but must never enter the live apply acquire path.
    """
    cfg = load_sites_config()
    blocked = cfg.get("apply_blocked", {}) or {}
    sites = set(blocked.get("sites", []) or [])
    patterns = list(blocked.get("url_patterns", []) or [])
    return sites, patterns


def load_apply_blocked_hosts() -> list[str]:
    """Hosts (with subdomains) whose URLs are never auto-applied (sites.yaml apply_blocked.hosts)."""
    cfg = load_sites_config()
    blocked = cfg.get("apply_blocked", {}) or {}
    return [str(h).lower().strip() for h in (blocked.get("hosts") or []) if h]


def _real_url(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    return text if text.lower().startswith(("http://", "https://")) else None


def apply_target_url(url: str | None, application_url: str | None = None) -> str:
    """The URL an apply would open: application_url when it is a real URL, else the job url."""
    return _real_url(application_url) or (url or "")


def is_apply_blocked_job(site: str | None, url: str | None, application_url: str | None = None) -> bool:
    """True when the job's apply URL is on an apply-blocked host / pattern (e.g. LinkedIn).

    Judged by ``apply_target_url(url, application_url)``: a LinkedIn-sourced
    card whose application_url is the employer's own page is not blocked. A
    legacy ``apply_blocked.sites`` entry still blocks that board's jobs while
    they have no off-site application_url.
    """
    from urllib.parse import urlparse

    sites, patterns = load_apply_blocked()
    target = apply_target_url(url, application_url).lower()
    if (site or "").strip() in sites and not _real_url(application_url):
        return True
    try:
        host = (urlparse(target).hostname or "").lower()
    except ValueError:
        host = ""
    for h in load_apply_blocked_hosts():
        if host == h or host.endswith("." + h):
            return True
    for pat in patterns:
        # YAML patterns use SQL LIKE wildcards (%); treat as substring.
        needle = pat.replace("%", "").lower()
        if needle and needle in target:
            return True
    return False


def apply_blocked_sql() -> tuple[str, list]:
    """SQL fragment (``AND ...``) + params excluding apply-blocked jobs by their apply URL.

    Mirrors ``is_apply_blocked_job`` for the apply queue query: the target is
    ``application_url`` when it is an http(s) URL, else ``url``.
    """
    sites, patterns = load_apply_blocked()
    target = ("(CASE WHEN application_url LIKE 'http%' THEN application_url ELSE url END)")
    clauses: list[str] = []
    params: list = []
    for h in load_apply_blocked_hosts():
        clauses.append(f"lower({target}) NOT LIKE ? AND lower({target}) NOT LIKE ?")
        params.extend([f"%://{h}/%", f"%.{h}/%"])
    for pat in patterns:
        clauses.append(f"lower({target}) NOT LIKE ?")
        params.append(pat.lower())
    if sites:
        marks = ",".join("?" * len(sites))
        clauses.append(f"NOT (COALESCE(site, '') IN ({marks}) AND COALESCE(application_url, '') NOT LIKE 'http%')")
        params.extend(sorted(sites))
    sql = "".join(f" AND {c}" for c in clauses)
    return sql, params


def is_discovery_blocked_job(site: str | None, url: str | None) -> bool:
    """True if site/url matches discovery blocked (never surface)."""
    sites, patterns = load_blocked_sites()
    site_l = (site or "").strip()
    if site_l in sites:
        return True
    url_l = (url or "").lower()
    for pat in patterns:
        needle = pat.replace("%", "").lower()
        if needle and needle in url_l:
            return True
    return False


def load_blocked_sso() -> list[str]:
    """Load blocked SSO domains from sites.yaml."""
    cfg = load_sites_config()
    return cfg.get("blocked_sso", [])


def load_base_urls() -> dict[str, str | None]:
    """Load site base URLs for URL resolution from sites.yaml."""
    cfg = load_sites_config()
    return cfg.get("base_urls", {})


# ---------------------------------------------------------------------------
# Default values — referenced across modules instead of magic numbers
# ---------------------------------------------------------------------------

DEFAULTS = {
    "min_score": 7,
    "max_apply_attempts": 3,
    "max_tailor_attempts": 5,
    "poll_interval": 60,
    "apply_timeout": 300,
    "viewport": "1280x900",
}


def global_env_path() -> Path:
    """Resolve the single canonical .env that holds API keys and shared config.

    Order:
      1. JOBWRIGHT_ENV (explicit override)
      2. repo-root .env (editable install: this file is src/jobwright/config.py)
      3. ~/.jobwright/.env (home-global fallback)

    API keys are NOT per-user. Per-user data dirs hold only profile/resume/
    searches/db; secrets live in one place.
    """
    override = os.environ.get("JOBWRIGHT_ENV")
    if override:
        return Path(override).expanduser()
    repo_env = Path(__file__).resolve().parents[2] / ".env"
    if repo_env.exists():
        return repo_env
    return Path.home() / ".jobwright" / ".env"


def load_user_env_overlay() -> dict[str, str]:
    """Return the active user's optional .env overlay as a dict (no side effects)."""
    from dotenv import dotenv_values

    s = _state()
    try:
        if not s.ENV_PATH.exists() or s.ENV_PATH.resolve() == global_env_path().resolve():
            return {}
    except OSError:
        return {}
    return {k: v for k, v in dotenv_values(s.ENV_PATH).items() if v is not None}


def user_env(key: str, default: str = "") -> str:
    """Read a setting from the active user's .env overlay, then os.environ.

    Use for per-user settings (e.g. TYPESAFE_API_KEY) that must not leak across
    users in the long-lived web process.
    """
    overlay = load_user_env_overlay()
    if overlay.get(key):
        return overlay[key]
    return os.environ.get(key, default)


_last_brief_model: str | None = None


def load_env():
    """Load environment from the single global .env, then any per-user overlay.

    Global secrets come from one .env (see global_env_path). The active user's
    data dir may carry an optional .env overlay layered on top. The overlay is
    applied to os.environ only for process-wide (CLI) state: inside a web
    user_context() it is skipped so one user's settings never leak into another
    request (read those via user_env()). Real shell environment variables win
    over the global file so manual overrides still work.
    """
    global _last_brief_model
    from dotenv import load_dotenv

    global_env = global_env_path()
    if global_env.exists():
        load_dotenv(global_env, override=False)

    if _STATE_CTX.get() is None:
        env_path = _state().ENV_PATH
        if env_path.exists() and env_path.resolve() != global_env.resolve():
            load_dotenv(env_path, override=True)

    # Brief / operator override (run_daily_brief.sh sets this before pipeline).
    brief_model = os.environ.get("JOBWRIGHT_LLM_MODEL", "").strip()
    if brief_model:
        os.environ["LLM_MODEL"] = brief_model
        if brief_model != _last_brief_model:
            _last_brief_model = brief_model
            try:
                import jobwright.llm as llm_mod

                llm_mod.reset_client()
            except (ImportError, AttributeError):
                pass


# ---------------------------------------------------------------------------
# Tier system — feature gating by installed dependencies
# ---------------------------------------------------------------------------

TIER_LABELS = {
    1: "Discovery",
    2: "AI Scoring & Tailoring",
    3: "Full Auto-Apply (Cursor/Hermes)",
}

TIER_COMMANDS: dict[int, list[str]] = {
    1: ["init", "run discover", "run enrich", "status", "dashboard"],
    2: ["run score", "run tailor", "run cover", "run pdf", "run"],
    3: ["apply"],
}


# Any of these configures an LLM provider (the Anthropic key only with LLM_MODEL=claude-*).
_LLM_KEY_ENVS = ("FIREWORKS_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_URL", "JOBWRIGHT_ANTHROPIC_API_KEY")


def get_tier() -> int:
    """Detect the current tier based on available dependencies.

    Tier 1 (Discovery):            Python + pip
    Tier 2 (AI Scoring & Tailoring): + LLM API key
    Tier 3 (Full Auto-Apply):       + Agent provider (Cursor SDK/CLI or Claude) + Chrome
    """
    load_env()

    has_llm = any(os.environ.get(k) for k in _LLM_KEY_ENVS)
    if not has_llm:
        return 1

    try:
        get_chrome_path()
        has_chrome = True
    except FileNotFoundError:
        has_chrome = False

    if has_apply_agent() and has_chrome:
        return 3

    return 2


def check_tier(required: int, feature: str) -> None:
    """Raise SystemExit with a clear message if the current tier is too low.

    Args:
        required: Minimum tier needed (1, 2, or 3).
        feature: Human-readable description of the feature being gated.
    """
    current = get_tier()
    if current >= required:
        return

    from rich.console import Console
    _console = Console(stderr=True)

    missing: list[str] = []
    if required >= 2 and not any(os.environ.get(k) for k in _LLM_KEY_ENVS):
        missing.append("LLM API key — run [bold]jobwright init[/bold] or set FIREWORKS_API_KEY")
    if required >= 3:
        provider = get_agent_provider()
        if not has_apply_agent():
            if provider == "anthropic":
                missing.append("ANTHROPIC_API_KEY — set in the repo .env")
            elif provider == "cursor-sdk":
                missing.append("CURSOR_API_KEY — set in the repo .env (Cursor Dashboard → Integrations)")
            elif provider == "cursor-cli":
                missing.append("Cursor Agent CLI — install: curl https://cursor.com/install -fsSL | bash")
            else:
                missing.append("Claude Code CLI — install from [bold]https://claude.ai/code[/bold]")
        try:
            get_chrome_path()
        except FileNotFoundError:
            missing.append("Chrome/Chromium — install or set CHROME_PATH")
        if not shutil.which("npx"):
            missing.append("Node.js (npx) — needed for Playwright MCP")

    _console.print(
        f"\n[red]'{feature}' requires {TIER_LABELS.get(required, f'Tier {required}')} (Tier {required}).[/red]\n"
        f"Current tier: {TIER_LABELS.get(current, f'Tier {current}')} (Tier {current})."
    )
    if missing:
        _console.print("\n[yellow]Missing:[/yellow]")
        for m in missing:
            _console.print(f"  - {m}")
    _console.print()
    raise SystemExit(1)
