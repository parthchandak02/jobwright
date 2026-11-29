"""
Unified LLM client for jobwright.

Auto-detects provider from environment (first match wins):
  claude-* model + JOBWRIGHT_ANTHROPIC_API_KEY -> Anthropic (native SDK)
  FIREWORKS_API_KEY -> Fireworks AI (default: glm-5p3-flash)
  GEMINI_API_KEY    -> Google Gemini (default: gemini-3.7-flash)
  OPENAI_API_KEY    -> OpenAI (default: gpt-4o-mini)
  LLM_URL           -> Local llama.cpp / Ollama compatible endpoint

LLM_MODEL env var overrides the model name for the active provider. Claude is
only used when the model is named (LLM_MODEL=claude-haiku-5-5 or a per-call
model) and the key is set; the key is read from JOBWRIGHT_ANTHROPIC_API_KEY
only, never ANTHROPIC_API_KEY (that one switches on the apply agent).
"""

import contextvars
import email.utils
import logging
import os
import random
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from typing import Callable

import httpx

log = logging.getLogger(__name__)

_FIREWORKS_BASE = "https://api.fireworks.ai/inference/v1"
_ANTHROPIC_BASE = "https://api.anthropic.com"
_ANTHROPIC_KEY_ENV = "JOBWRIGHT_ANTHROPIC_API_KEY"  # never ANTHROPIC_API_KEY (apply agent)
_FIREWORKS_DEFAULT_MODEL = "accounts/fireworks/models/glm-5p3-flash"
_FIREWORKS_SHORT_MODELS = {
    "deepseek-v4-flash-0731": _FIREWORKS_DEFAULT_MODEL,
    "deepseek-v4-flash": _FIREWORKS_DEFAULT_MODEL,
    "deepseek-v4-pro-0813": "accounts/fireworks/models/deepseek-v4-pro-0813",
    "deepseek-v4-pro": "accounts/fireworks/models/deepseek-v4-pro",
    "glm-5p3-flash": "accounts/fireworks/models/glm-5p3-flash",
    "glm-5.3-flash": "accounts/fireworks/models/glm-5p3-flash",
    "glm-5.3": "accounts/fireworks/models/glm-5p3-flash",
    "minimax-m3": "accounts/fireworks/models/minimax-m3",
}

# ---------------------------------------------------------------------------
# Provider detection
# ---------------------------------------------------------------------------

_BANNED_MODEL_MARKERS = ("gpt-oss",)  # banned by the owner; never route to it


def _is_banned_model(model: str | None) -> bool:
    name = (model or "").lower()
    return any(marker in name for marker in _BANNED_MODEL_MARKERS)


def _resolve_fireworks_model(model_override: str) -> str:
    """Map LLM_MODEL to a Fireworks serverless model id."""
    if not model_override:
        return _FIREWORKS_DEFAULT_MODEL
    if model_override.startswith("accounts/fireworks/models/"):
        return model_override
    if model_override in _FIREWORKS_SHORT_MODELS:
        return _FIREWORKS_SHORT_MODELS[model_override]
    if model_override.startswith(("gemini-", "gpt-4", "gpt-3")):
        log.warning(
            "LLM_MODEL=%s is not a Fireworks model; using %s",
            model_override,
            _FIREWORKS_DEFAULT_MODEL,
        )
        return _FIREWORKS_DEFAULT_MODEL
    return model_override


def _detect_provider(model_override: str | None = None) -> tuple[str, str, str]:
    """Return (base_url, model, api_key) based on environment variables.

    Reads env at call time (not module import time) so that load_env() called
    in _bootstrap() is always visible here.

    When LLM_MODEL names a provider-specific model (e.g. gemini-*), route to that
    provider if its API key is set — avoids Fireworks winning over an explicit
    Gemini model in per-user or brief-script env.
    """
    fireworks_key = os.environ.get("FIREWORKS_API_KEY", "")
    gemini_key = os.environ.get("GEMINI_API_KEY", "")
    openai_key = os.environ.get("OPENAI_API_KEY", "")
    local_url = os.environ.get("LLM_URL", "")
    if model_override is None:
        model_override = os.environ.get("LLM_MODEL", "")
    if _is_banned_model(model_override):
        log.warning("LLM model %s is not allowed (banned model family); using the default", model_override)
        model_override = ""

    anthropic_key = os.environ.get(_ANTHROPIC_KEY_ENV, "")
    if model_override.startswith("claude-") and anthropic_key:
        return (_ANTHROPIC_BASE, model_override, anthropic_key)

    if model_override.startswith("gemini-") and gemini_key and not local_url:
        return (
            "https://generativelanguage.googleapis.com/v1beta/openai",
            model_override,
            gemini_key,
        )

    if (
        model_override.startswith("accounts/fireworks/models/")
        or model_override in _FIREWORKS_SHORT_MODELS
    ) and fireworks_key and not local_url:
        return (
            _FIREWORKS_BASE,
            _resolve_fireworks_model(model_override),
            fireworks_key,
        )

    if model_override.startswith(("gpt-4", "gpt-3", "o1", "o3", "o4")) and openai_key and not local_url:
        return (
            "https://api.openai.com/v1",
            model_override,
            openai_key,
        )

    if fireworks_key and not local_url:
        return (
            _FIREWORKS_BASE,
            _resolve_fireworks_model(model_override),
            fireworks_key,
        )

    if gemini_key and not local_url:
        return (
            "https://generativelanguage.googleapis.com/v1beta/openai",
            model_override or "gemini-3.7-flash",
            gemini_key,
        )

    if openai_key and not local_url:
        return (
            "https://api.openai.com/v1",
            model_override or "gpt-4o-mini",
            openai_key,
        )

    if local_url:
        return (
            local_url.rstrip("/"),
            model_override or "local-model",
            os.environ.get("LLM_API_KEY", ""),
        )

    raise RuntimeError(
        "No LLM provider configured. "
        "Set FIREWORKS_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY, LLM_URL, "
        "or JOBWRIGHT_ANTHROPIC_API_KEY with LLM_MODEL=claude-* in your environment."
    )


# ---------------------------------------------------------------------------
# Token usage ledger
#
# Every successful call adds its token counts to an in-process ledger keyed by
# (user, purpose, provider, model). ``llm_purpose("score")`` tags calls made
# inside a block (it also works as a decorator). The user is the active profile
# (``config.get_active_user_id()``: the CLI process default, or the per-request
# ``config.user_context`` in the API), so concurrent API requests for different
# profiles never flush each other's usage. ``flush_usage`` writes only the
# current user's rows to that user's llm_usage table; pipeline stages and API
# handlers that call the LLM in-process flush via ``flush_active_usage``. Costs
# are computed when a per-model price is known: JOBWRIGHT_LLM_PRICES
# ('{"model": [in_per_1M, out_per_1M, cached_in_per_1M, cache_write_per_1M]}',
# the last two optional) on top of DEFAULT_LLM_PRICES.
# ---------------------------------------------------------------------------

_purpose: contextvars.ContextVar[str] = contextvars.ContextVar("llm_purpose", default="other")
_usage_lock = threading.Lock()
# [prompt, completion, cached (cache reads), calls, cache writes]; prompt includes both cache kinds.
_usage: dict[tuple[str, str, str, str], list[int]] = defaultdict(lambda: [0, 0, 0, 0, 0])
_CURRENT = object()  # sentinel: "the active user"


def _ledger_user() -> str:
    try:
        from jobwright.config import get_active_user_id

        return get_active_user_id() or ""
    except Exception:  # noqa: BLE001 - accounting must never break a call
        return ""


@contextmanager
def llm_purpose(name: str):
    token = _purpose.set(name)
    try:
        yield
    finally:
        _purpose.reset(token)


def current_purpose() -> str:
    return _purpose.get()


def record_usage(provider: str, model: str, usage: dict | None) -> None:
    if not usage:
        return
    if "input_tokens" in usage:
        # Anthropic Messages usage: input_tokens excludes both cache kinds.
        cached = int(usage.get("cache_read_input_tokens") or 0)
        cache_write = int(usage.get("cache_creation_input_tokens") or 0)
        prompt = int(usage.get("input_tokens") or 0) + cached + cache_write
        completion = int(usage.get("output_tokens") or 0)
    else:
        prompt = int(usage.get("prompt_tokens") or usage.get("promptTokenCount") or 0)
        completion = int(usage.get("completion_tokens") or usage.get("candidatesTokenCount") or 0)
        details = usage.get("prompt_tokens_details") or {}
        cached = int(details.get("cached_tokens") or usage.get("cachedContentTokenCount") or 0)
        cache_write = 0
    user = _ledger_user()
    with _usage_lock:
        row = _usage[(user, _purpose.get(), provider, model)]
        row[0] += prompt
        row[1] += completion
        row[2] += cached
        row[3] += 1
        row[4] += cache_write


def usage_snapshot(reset: bool = False, user_id=_CURRENT) -> list[dict]:
    """Aggregated usage since the last reset: purpose/provider/model/tokens/calls.

    Only rows for ``user_id`` (default: the active user) are returned and, with
    ``reset``, cleared; pass ``user_id=None`` for every user (rows then carry
    a ``user_id`` key).
    """
    everyone = user_id is None
    user = _ledger_user() if user_id is _CURRENT else (user_id or "")
    with _usage_lock:
        keys = [k for k in _usage if everyone or k[0] == user]
        rows = []
        for k in keys:
            v = _usage[k]
            row = {"purpose": k[1], "provider": k[2], "model": k[3], "prompt_tokens": v[0],
                   "completion_tokens": v[1], "cached_tokens": v[2], "calls": v[3]}
            if v[4]:
                row["cache_write_tokens"] = v[4]
            if everyone:
                row["user_id"] = k[0] or None
            rows.append(row)
            if reset:
                del _usage[k]
    return rows


# USD per 1M tokens: [input, output, cached input (cache read), cache write].
# JOBWRIGHT_LLM_PRICES entries win over these.
DEFAULT_LLM_PRICES: dict[str, list[float]] = {
    "claude-haiku-5-5": [0.10, 0.50, 0.01, 0.125],  # prompts up to 100K tokens
}


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0,
                  cache_write_tokens: int = 0) -> float | None:
    """USD from JOBWRIGHT_LLM_PRICES (over DEFAULT_LLM_PRICES) per 1M tokens.

    A price is [input, output], [input, output, cached_input] or
    [input, output, cached_input, cache_write]. ``prompt_tokens`` includes the
    cached and cache-write tokens; without a cache-write price those are billed
    at the input price.
    """
    import json

    prices: dict = dict(DEFAULT_LLM_PRICES)
    raw = os.environ.get("JOBWRIGHT_LLM_PRICES", "").strip()
    if raw:
        try:
            prices.update(json.loads(raw))
        except ValueError:
            pass
    price = prices.get(model) or prices.get(model.rsplit("/", 1)[-1])
    if not price:
        return None
    cached = min(max(int(cached_tokens or 0), 0), prompt_tokens) if len(price) > 2 else 0
    cached_price = float(price[2]) if len(price) > 2 else 0.0
    written = min(max(int(cache_write_tokens or 0), 0), prompt_tokens - cached) if len(price) > 3 else 0
    write_price = float(price[3]) if len(price) > 3 else 0.0
    return round(
        (prompt_tokens - cached - written) / 1e6 * float(price[0])
        + cached / 1e6 * cached_price
        + written / 1e6 * write_price
        + completion_tokens / 1e6 * float(price[1]),
        6,
    )


def flush_usage(conn, run_id: str | None = None, user_id=_CURRENT) -> int:
    """Write the active user's (or ``user_id``'s) ledger rows to llm_usage and reset them.

    ``conn`` must be that user's database. Other users' rows stay in the ledger.
    """
    from datetime import datetime, timezone

    rows = usage_snapshot(reset=True, user_id=user_id if user_id is not None else "")
    if not rows:
        return 0
    now = datetime.now(timezone.utc).isoformat()
    # All rows or none: a savepoint undoes the rows already inserted when a
    # later one (or the commit) fails, so the restored ledger is not written
    # twice on the next flush. Only our own inserts are undone, never the
    # caller's pending work.
    try:
        conn.execute("SAVEPOINT llm_usage_flush")
        for r in rows:
            conn.execute(
                "INSERT INTO llm_usage (at, run_id, purpose, provider, model, prompt_tokens, "
                "completion_tokens, cached_tokens, cost_usd) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (now, run_id, r["purpose"], r["provider"], r["model"], r["prompt_tokens"],
                 r["completion_tokens"], r["cached_tokens"],
                 estimate_cost(r["model"], r["prompt_tokens"], r["completion_tokens"], r["cached_tokens"],
                               r.get("cache_write_tokens", 0))),
            )
        conn.execute("RELEASE llm_usage_flush")
        conn.commit()
    except Exception:
        _undo_flush(conn)
        _restore(rows, user_id)
        raise
    return len(rows)


def _undo_flush(conn) -> None:
    """Drop this flush's inserts after a failure (best effort)."""
    if not getattr(conn, "in_transaction", False):
        return
    try:
        conn.execute("ROLLBACK TO llm_usage_flush")
        conn.execute("RELEASE llm_usage_flush")
    except Exception:  # noqa: BLE001 - savepoint already gone (e.g. the commit failed)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass


def _restore(rows: list[dict], user_id) -> None:
    """Put rows back after a failed write so a later flush can retry."""
    user = _ledger_user() if user_id is _CURRENT else (user_id or "")
    with _usage_lock:
        for r in rows:
            row = _usage[(user, r["purpose"], r["provider"], r["model"])]
            row[0] += r["prompt_tokens"]
            row[1] += r["completion_tokens"]
            row[2] += r["cached_tokens"]
            row[3] += r["calls"]
            row[4] += r.get("cache_write_tokens", 0)


def flush_active_usage(run_id: str | None = None) -> int:
    """Best-effort flush of the active user's ledger to their own database.

    Used after each pipeline stage, at CLI exit and by API handlers that call
    the LLM in-process. Never raises: accounting must not sink a run.
    """
    if not usage_snapshot():
        return 0
    try:
        from jobwright.database import get_connection, init_db

        try:
            return flush_usage(get_connection(), run_id)
        except Exception:  # noqa: BLE001 - e.g. a fresh profile without the table yet
            return flush_usage(init_db(), run_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM usage flush failed: %s", exc)
        return 0


def _provider_name(base_url: str) -> str:
    if base_url == _ANTHROPIC_BASE:
        return "anthropic"
    if "fireworks" in base_url:
        return "fireworks"
    if "generativelanguage" in base_url:
        return "gemini"
    if "openai.com" in base_url:
        return "openai"
    return "local"


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------

_MAX_RETRIES = 5
_MAX_RETRY_AFTER = 60  # never sleep longer than this on a provider's Retry-After
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
_EMPTY_RETRIES = 2  # extra in-place retries when a provider returns empty content
_TIMEOUT = 120  # seconds

# Base wait on first 429/503 (doubles each retry, caps at 60s).
# Gemini free tier is 15 RPM = 4s minimum between requests; 10s gives headroom.
_RATE_LIMIT_BASE_WAIT = 10

# Structured calls (scoring) run many in parallel, so they retry 429/5xx with a
# shorter jittered backoff: 2, 4, 8, 16, 32s (each drawn from [w/2, w]), or the
# provider's Retry-After plus a little jitter, never more than 60s. Six attempts
# ride out a rate-limit burst of about a minute. JOBWRIGHT_LLM_STRUCTURED_ATTEMPTS
# overrides the attempt count.
_STRUCTURED_ATTEMPTS = 6
_STRUCTURED_BASE_WAIT = 2.0

# on_retry(status, wait): called before each retry. status is the HTTP status
# (429, 5xx) or 0 for a timeout / transport error. Returning True means the hook
# already waited (e.g. it gave up a concurrency slot, slept and re-queued), so
# the client does not sleep again.
RetryHook = Callable[[int, float], "bool | None"]


def _structured_attempts() -> int:
    try:
        return max(1, int(os.environ.get("JOBWRIGHT_LLM_STRUCTURED_ATTEMPTS", _STRUCTURED_ATTEMPTS)))
    except ValueError:
        return _STRUCTURED_ATTEMPTS


def retry_after_seconds(resp: httpx.Response | None) -> float | None:
    """Seconds from a Retry-After header (delta-seconds or HTTP date), else None."""
    if resp is None:
        return None
    raw = (resp.headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    return max(0.0, when.timestamp() - time.time())


def backoff_wait(resp: httpx.Response | None, attempt: int, base: float = _STRUCTURED_BASE_WAIT,
                 rng: random.Random | None = None) -> float:
    """Jittered wait before retry ``attempt`` (0-based), honoring Retry-After, capped at 60s."""
    rng = rng or random
    hinted = retry_after_seconds(resp)
    if hinted is not None:
        wait = max(hinted, 0.5) + rng.uniform(0.0, 1.0)
    else:
        expo = base * (2 ** attempt)
        wait = rng.uniform(expo / 2, expo)
    return min(float(_MAX_RETRY_AFTER), wait)


_GEMINI_COMPAT_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"
_GEMINI_NATIVE_BASE = "https://generativelanguage.googleapis.com/v1beta"
_VALID_THINKING_LEVELS = frozenset({"minimal", "low", "medium", "high"})


def _gemini_thinking_level() -> str:
    """GEMINI_THINKING_LEVEL env (default low). Used for Gemini 3.x thinking."""
    level = (os.environ.get("GEMINI_THINKING_LEVEL") or "low").strip().lower()
    if level not in _VALID_THINKING_LEVELS:
        log.warning("Invalid GEMINI_THINKING_LEVEL=%s; using low", level)
        return "low"
    return level


def _is_gemini3_model(model: str) -> bool:
    return model.startswith("gemini-3")


# -- Anthropic helpers ------------------------------------------------------

_CLAUDE_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
# Effort used when a structured (scoring) call names none. Haiku 5.5 defaults to
# medium server-side; scoring evals ran at low on the previous models.
_CLAUDE_DEFAULT_STRUCTURED_EFFORT = {"claude-haiku-5-5": "low"}
_CLAUDE_JSON_INSTRUCTION = (
    "Reply with exactly one JSON object and nothing else: no prose, no code fences."
)


def _make_anthropic_client(api_key: str):
    """Official SDK client. Its own retries are off: LLMClient retries 429/5xx itself."""
    import anthropic

    return anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=_TIMEOUT)


def _claude_schema(schema: dict) -> dict:
    """An OpenAI-style ``{"name", "strict", "schema"}`` (or bare) JSON schema for output_config.

    Type lists (``["boolean", "null"]``) become ``anyOf``; the SDK's
    transform_schema then moves keywords the API rejects (minimum, maximum,
    lengths) into descriptions and sets additionalProperties false.
    """
    import anthropic

    body = schema.get("schema") if isinstance(schema.get("schema"), dict) else schema

    def norm(node):
        if isinstance(node, list):
            return [norm(n) for n in node]
        if not isinstance(node, dict):
            return node
        out = {k: norm(v) for k, v in node.items()}
        types = out.get("type")
        if isinstance(types, list):
            out.pop("type")
            rest = {k: out.pop(k) for k in list(out) if k not in ("description", "title")}
            out["anyOf"] = [{"type": t, **(rest if t != "null" else {})} for t in types]
        return out

    return anthropic.transform_schema(norm(body))


def _json_text(text: str) -> str:
    """The JSON object inside a reply that may carry code fences or a sentence around it."""
    stripped = (text or "").strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        return stripped
    start, end = stripped.find("{"), stripped.rfind("}")
    if start != -1 and end > start:
        return stripped[start:end + 1]
    return stripped


def _as_httpx_error(exc: Exception) -> Exception:
    """Map an SDK exception onto the httpx errors the retry loops and callers already handle.

    Status (Retry-After headers kept) -> httpx.HTTPStatusError; timeout ->
    httpx.TimeoutException; connection -> httpx.TransportError. Anthropic's 529
    (overloaded) is treated as 503.
    """
    import anthropic

    request = httpx.Request("POST", f"{_ANTHROPIC_BASE}/v1/messages")
    if isinstance(exc, anthropic.APIStatusError):
        status = 503 if exc.status_code == 529 else exc.status_code
        headers = {}
        for name in ("retry-after", "x-should-retry", "request-id"):
            value = exc.response.headers.get(name) if exc.response is not None else None
            if value:
                headers[name] = value
        response = httpx.Response(status, headers=headers, text=str(exc.message or "")[:500], request=request)
        return httpx.HTTPStatusError(f"Anthropic HTTP {exc.status_code}", request=request, response=response)
    if isinstance(exc, anthropic.APITimeoutError):
        return httpx.ReadTimeout("Anthropic request timed out", request=request)
    if isinstance(exc, anthropic.APIConnectionError):
        return httpx.ConnectError("Anthropic connection error", request=request)
    return exc


class LLMClient:
    """Thin LLM client supporting OpenAI-compatible and native Gemini endpoints.

    For Gemini keys, starts on the OpenAI-compat layer. On a 403 (which
    happens with preview/experimental models not exposed via compat), it
    automatically switches to the native generateContent API and stays there
    for the lifetime of the process.
    """

    def __init__(self, base_url: str, model: str, api_key: str) -> None:
        self.base_url = base_url
        self.model = model
        self.api_key = api_key
        self._client = httpx.Client(timeout=_TIMEOUT)
        # True once we've confirmed the native Gemini API works for this model
        self._use_native_gemini: bool = False
        self._is_gemini: bool = base_url.startswith(_GEMINI_COMPAT_BASE)
        # Lazily-built cross-provider fallback (e.g. Fireworks -> Gemini on empty).
        self._fallback: LLMClient | None = None
        self._is_fallback: bool = False
        self._schema_unsupported: bool = False
        self._reasoning_unsupported: bool = False
        self._is_anthropic: bool = _provider_name(base_url) == "anthropic"
        self._anthropic = None  # SDK client, built on first use

    # -- Anthropic Messages API (official SDK) --------------------------------

    @property
    def anthropic_client(self):
        if self._anthropic is None:
            self._anthropic = _make_anthropic_client(self.api_key)
        return self._anthropic

    def _chat_anthropic(
        self,
        messages: list[dict],
        temperature: float | None,
        max_tokens: int,
        *,
        json_mode: bool = False,
        schema: dict | None = None,
        effort: str | None = None,
    ) -> str:
        """One Messages call. System text goes in a cached top-level block.

        The system prompt is the stable part (scoring: rubric, resume, rules),
        so it carries cache_control; the per-job text stays in the user
        message after the breakpoint. Raises _EmptyLLMResponse on an empty
        reply or stop_reason max_tokens, _ClaudeRefusal on a refusal, and the
        httpx error types for HTTP / transport failures.
        """
        import anthropic

        if temperature is not None:
            log.debug("Dropping temperature=%s for %s (Claude takes the default)", temperature, self.model)
        system_text = "\n\n".join(m.get("content") or "" for m in messages if m.get("role") == "system")
        if json_mode and schema is None:
            system_text = f"{system_text}\n\n{_CLAUDE_JSON_INSTRUCTION}" if system_text else _CLAUDE_JSON_INSTRUCTION
        turns = [
            {"role": m["role"], "content": m.get("content") or ""}
            for m in messages
            if m.get("role") in ("user", "assistant")
        ]
        kwargs: dict = {"model": self.model, "max_tokens": max_tokens, "messages": turns}
        if system_text:
            kwargs["system"] = [{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}]
        output_config: dict = {}
        if effort:
            if effort in _CLAUDE_EFFORTS:
                output_config["effort"] = effort
            else:
                log.debug("Ignoring unknown effort %r for %s", effort, self.model)
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": _claude_schema(schema)}
        if output_config:
            kwargs["output_config"] = output_config
        # JOBWRIGHT_CLAUDE_THINKING=disabled turns thinking off (Haiku 5.5 accepts it at effort high or
        # below): cheaper, and thinking tokens no longer count against max_tokens. Default: the model's own.
        if os.environ.get("JOBWRIGHT_CLAUDE_THINKING", "").strip().lower() == "disabled" and (
            output_config.get("effort") in (None, "low", "medium", "high")
        ):
            kwargs["thinking"] = {"type": "disabled"}

        try:
            resp = self.anthropic_client.messages.create(**kwargs)
        except anthropic.APIError as exc:
            raise _as_httpx_error(exc) from exc

        usage = getattr(resp, "usage", None)
        if usage is not None:
            record_usage("anthropic", self.model, usage.model_dump() if hasattr(usage, "model_dump") else dict(usage))
        stop = getattr(resp, "stop_reason", None)
        if stop == "refusal":
            details = getattr(resp, "stop_details", None)
            log.warning("Claude refused (%s, category=%s)", self.model, getattr(details, "category", None))
            raise _ClaudeRefusal("Claude refused the request")
        text = "".join(getattr(b, "text", "") for b in (resp.content or []) if getattr(b, "type", "") == "text")
        if stop == "max_tokens":
            log.warning("Claude hit max_tokens=%d (%s)", max_tokens, self.model)
            raise _EmptyLLMResponse("LLM response truncated at max_tokens")
        if not text.strip():
            log.warning("Empty Claude content (stop_reason=%s)", stop)
            raise _EmptyLLMResponse("Empty LLM response")
        return _json_text(text) if (json_mode or schema is not None) else text

    # -- Native Gemini API --------------------------------------------------

    def _chat_native_gemini(
        self,
        messages: list[dict],
        temperature: float | None,
        max_tokens: int,
        json_mode: bool = False,
    ) -> str:
        """Call the native Gemini generateContent API.

        Used automatically when the OpenAI-compat endpoint returns 403,
        which happens for preview/experimental models not exposed via compat.

        Converts OpenAI-style messages to Gemini's contents/systemInstruction
        format transparently.
        """
        contents: list[dict] = []
        system_parts: list[dict] = []

        for msg in messages:
            role = msg["role"]
            text = msg.get("content", "")
            if role == "system":
                system_parts.append({"text": text})
            elif role == "user":
                contents.append({"role": "user", "parts": [{"text": text}]})
            elif role == "assistant":
                # Gemini uses "model" instead of "assistant"
                contents.append({"role": "model", "parts": [{"text": text}]})

        # Gemini 3.x: low temperature can cause looping; omit when unset sentinel.
        generation_config: dict = {
            "maxOutputTokens": max_tokens,
        }
        if temperature is not None:
            generation_config["temperature"] = temperature
        if json_mode:
            generation_config["responseMimeType"] = "application/json"
        if _is_gemini3_model(self.model):
            generation_config["thinkingConfig"] = {
                "thinkingLevel": _gemini_thinking_level(),
            }

        payload: dict = {
            "contents": contents,
            "generationConfig": generation_config,
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        url = f"{_GEMINI_NATIVE_BASE}/models/{self.model}:generateContent"
        resp = self._client.post(
            url,
            json=payload,
            headers={"Content-Type": "application/json", "x-goog-api-key": self.api_key},
        )
        resp.raise_for_status()
        data = resp.json()
        record_usage("gemini", self.model, data.get("usageMetadata"))
        candidate = (data.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or [{}]
        text = parts[0].get("text")
        if not (text or "").strip():
            log.warning(
                "Empty native Gemini content (finishReason=%s)",
                candidate.get("finishReason"),
            )
            raise _EmptyLLMResponse("Empty LLM response")
        return text

    # -- OpenAI-compat API --------------------------------------------------

    def _chat_compat(
        self,
        messages: list[dict],
        temperature: float | None,
        max_tokens: int,
        json_mode: bool = False,
    ) -> str:
        """Call the OpenAI-compatible endpoint."""
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        # OpenAI-compat maps reasoning_effort -> Gemini thinking_level.
        if self._is_gemini and _is_gemini3_model(self.model):
            payload["reasoning_effort"] = _gemini_thinking_level()

        resp = self._client.post(
            f"{self.base_url}/chat/completions",
            json=payload,
            headers=headers,
        )

        # 403/404 on Gemini compat = use native generateContent API instead.
        if resp.status_code in (403, 404) and self._is_gemini:
            raise _GeminiCompatForbidden(resp)

        return self._handle_compat_response(resp)

    def _handle_compat_response(self, resp: httpx.Response) -> str:
        resp.raise_for_status()
        data = resp.json()
        record_usage(_provider_name(self.base_url), self.model, data.get("usage"))
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content")
        if not (content or "").strip():
            # Diagnose empty completions: reasoning models can burn the whole
            # token budget on hidden thinking, or json_mode can truncate.
            finish = choice.get("finish_reason")
            usage = data.get("usage")
            has_reasoning = bool((message.get("reasoning_content") or "").strip())
            log.warning(
                "Empty LLM content (finish_reason=%s, usage=%s, reasoning_content=%s)",
                finish, usage, "present" if has_reasoning else "none",
            )
            raise _EmptyLLMResponse("Empty LLM response")
        return content

    # -- public API ---------------------------------------------------------

    def chat(
        self,
        messages: list[dict],
        temperature: float | None = 0.0,
        max_tokens: int = 4096,
        json_mode: bool = False,
        on_retry: RetryHook | None = None,
    ) -> str:
        """Send a chat completion request and return the assistant message text.

        When json_mode=True and the provider is Gemini, uses the native
        generateContent API with responseMimeType=application/json so
        structured outputs are complete and parseable.

        For Gemini 3.x, temperature defaults are left to the API (forcing 0.0
        can cause looping). Callers that pass an explicit temperature still win.
        """
        # JSON on Gemini goes to the native API for this call only (responseMimeType);
        # plain-text calls keep using compat unless compat itself was rejected.
        native_this_call = self._use_native_gemini or (json_mode and self._is_gemini)
        # Google warns low temperature on Gemini 3.x can degrade output.
        if self._is_gemini and _is_gemini3_model(self.model) and temperature == 0.0:
            temperature = None
        # Qwen3 optimization: prepend /no_think to skip chain-of-thought
        # reasoning, saving tokens on structured extraction tasks.
        if "qwen" in self.model.lower() and messages:
            first = messages[0]
            if first.get("role") == "user" and not first["content"].startswith("/no_think"):
                messages = [{"role": first["role"], "content": f"/no_think\n{first['content']}"}] + messages[1:]

        empty_attempts = 0
        for attempt in range(_MAX_RETRIES):
            try:
                if self._is_anthropic:
                    return self._chat_anthropic(messages, temperature, max_tokens, json_mode=json_mode)

                if native_this_call:
                    return self._chat_native_gemini(
                        messages, temperature, max_tokens, json_mode=json_mode
                    )

                return self._chat_compat(messages, temperature, max_tokens, json_mode=json_mode)

            except _EmptyLLMResponse as exc:
                empty_attempts += 1
                # A refusal would only repeat: go straight to the fallback.
                if empty_attempts <= _EMPTY_RETRIES and not isinstance(exc, _ClaudeRefusal):
                    log.warning(
                        "Empty response from %s; retrying (%d/%d)",
                        self.model, empty_attempts, _EMPTY_RETRIES,
                    )
                    continue
                fallback_text = self._try_fallback(
                    messages, temperature, max_tokens, json_mode=json_mode
                )
                if fallback_text is not None:
                    return fallback_text
                raise RuntimeError(
                    f"Empty LLM response from {self.model} after {empty_attempts} attempts"
                )

            except _GeminiCompatForbidden:
                # Model not available on OpenAI-compat layer — switch to native.
                log.warning(
                    "Gemini compat endpoint returned 403 for model '%s'. "
                    "Switching to native generateContent API. "
                    "(Preview/experimental models are often compat-only on native.)",
                    self.model,
                )
                self._use_native_gemini = True
                # Retry immediately with native — don't count as a rate-limit wait
                try:
                    return self._chat_native_gemini(
                        messages, temperature, max_tokens, json_mode=json_mode
                    )
                except httpx.HTTPStatusError as native_exc:
                    raise RuntimeError(
                        f"Both Gemini endpoints failed. Compat: 403 Forbidden. "
                        f"Native: {native_exc.response.status_code} — "
                        f"{native_exc.response.text[:200]}"
                    ) from native_exc

            except httpx.HTTPStatusError as exc:
                resp = exc.response
                if resp.status_code in _RETRY_STATUS and attempt < _MAX_RETRIES - 1:
                    wait = min(_RATE_LIMIT_BASE_WAIT * (2 ** attempt), _MAX_RETRY_AFTER)
                    retry_after = (
                        resp.headers.get("Retry-After")
                        or resp.headers.get("X-RateLimit-Reset-Requests")
                    )
                    if retry_after:
                        try:
                            wait = min(max(float(retry_after), 1.0), _MAX_RETRY_AFTER)
                        except (ValueError, TypeError):
                            pass
                    log.warning(
                        "LLM HTTP %s from %s. Waiting %ds before retry %d/%d.",
                        resp.status_code, self.model, wait, attempt + 1, _MAX_RETRIES,
                    )
                    if on_retry is None or not on_retry(resp.status_code, wait):
                        time.sleep(wait)
                    continue
                raise

            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < _MAX_RETRIES - 1:
                    wait = min(_RATE_LIMIT_BASE_WAIT * (2 ** attempt), _MAX_RETRY_AFTER)
                    log.warning(
                        "LLM transport error (%s), retrying in %ds (attempt %d/%d)",
                        type(exc).__name__, wait, attempt + 1, _MAX_RETRIES,
                    )
                    if on_retry is None or not on_retry(0, wait):
                        time.sleep(wait)
                    continue
                raise

        raise RuntimeError("LLM request failed after all retries")

    def _try_fallback(
        self,
        messages: list[dict],
        temperature: float | None,
        max_tokens: int,
        json_mode: bool = False,
    ) -> str | None:
        """Retry once on a secondary provider when the primary returns empty.

        Only triggers Fireworks/OpenAI -> Gemini today (the documented fallback).
        Returns the response text, or None if no usable fallback is configured.
        """
        if self._is_fallback or self._is_gemini:
            return None  # already Gemini, or we are the fallback client itself
        gemini_key = os.environ.get("GEMINI_API_KEY", "")
        if not gemini_key:
            return None
        if self._fallback is None:
            model = os.environ.get("GEMINI_FALLBACK_MODEL", "gemini-3.7-flash")
            log.warning(
                "Primary provider (%s) returned empty; falling back to Gemini model '%s'",
                self.model, model,
            )
            fb = LLMClient(_GEMINI_COMPAT_BASE, model, gemini_key)
            fb._is_fallback = True
            self._fallback = fb
        try:
            return self._fallback.chat(
                messages, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode
            )
        except Exception as exc:  # noqa: BLE001 - fallback is best-effort
            log.error("Gemini fallback also failed: %s", exc)
            return None

    def chat_structured(
        self,
        messages: list[dict],
        schema: dict,
        *,
        max_tokens: int = 1200,
        temperature: float = 0.0,
        reasoning_effort: str | None = None,
        on_retry: RetryHook | None = None,
    ) -> str:
        """Structured output: json_schema when the provider supports it, else json_object.

        ``reasoning_effort`` (low|medium|high) bounds hidden thinking on reasoning
        models; without it thinking-only models can spend the whole budget and
        return empty content. Dropped automatically if the provider rejects it.

        ``schema`` is an OpenAI-style ``{"name", "strict", "schema"}`` object.
        429/5xx and transport errors are retried up to
        ``JOBWRIGHT_LLM_STRUCTURED_ATTEMPTS`` (6) times with jittered exponential
        backoff that honors Retry-After (capped at 60s); ``on_retry(status, wait)``
        is told about each retry so a caller can slow its own concurrency. Only a
        2xx is recorded in the usage ledger (rate-limited attempts are not billed).
        Other 4xx (401/402/403 billing) raise httpx.HTTPStatusError at once; empty
        content raises _EmptyLLMResponse (callers retry).
        """
        if self._is_anthropic:
            return self._structured_anthropic(messages, schema, max_tokens, reasoning_effort, on_retry)
        if not self._is_gemini and not self._schema_unsupported:
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            payload = {
                "model": self.model,
                "messages": messages,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "response_format": {"type": "json_schema", "json_schema": schema},
            }
            if reasoning_effort and not self._reasoning_unsupported:
                payload["reasoning_effort"] = reasoning_effort
            attempts = _structured_attempts()
            for attempt in range(attempts):
                status, retry_resp = 0, None
                try:
                    resp = self._post_structured(payload, headers)
                    if resp is None:
                        break  # json_schema unsupported: json_object below
                    return self._handle_compat_response(resp)
                except httpx.HTTPStatusError as exc:
                    status, retry_resp = exc.response.status_code, exc.response
                    if status not in _RETRY_STATUS or attempt >= attempts - 1:
                        raise
                except (httpx.TimeoutException, httpx.TransportError):
                    if attempt >= attempts - 1:
                        raise
                wait = backoff_wait(retry_resp, attempt)
                log.warning(
                    "LLM HTTP %s from %s (structured). Waiting %.1fs before retry %d/%d.",
                    status or "transport error", self.model, wait, attempt + 1, attempts - 1,
                )
                if on_retry is None or not on_retry(status, wait):
                    time.sleep(wait)
        return self.chat(messages, temperature=temperature, max_tokens=max_tokens, json_mode=True,
                         on_retry=on_retry)

    def _structured_anthropic(
        self,
        messages: list[dict],
        schema: dict,
        max_tokens: int,
        reasoning_effort: str | None,
        on_retry: RetryHook | None,
    ) -> str:
        """chat_structured on Claude: output_config.format json_schema + effort.

        Same retry contract as the OpenAI-compatible path (429/5xx/transport
        with jittered backoff, on_retry told about each). Empty or truncated
        replies raise _EmptyLLMResponse for the caller to retry; a refusal goes
        to the Gemini fallback once, since asking Claude again will not help.
        """
        effort = reasoning_effort or _CLAUDE_DEFAULT_STRUCTURED_EFFORT.get(self.model)
        attempts = _structured_attempts()
        for attempt in range(attempts):
            status, retry_resp = 0, None
            try:
                return self._chat_anthropic(messages, None, max_tokens, schema=schema, effort=effort)
            except _ClaudeRefusal:
                fallback_text = self._try_fallback(messages, None, max_tokens, json_mode=True)
                if fallback_text is not None:
                    return fallback_text
                raise _EmptyLLMResponse("Claude refused and no fallback is configured") from None
            except httpx.HTTPStatusError as exc:
                status, retry_resp = exc.response.status_code, exc.response
                if status not in _RETRY_STATUS or attempt >= attempts - 1:
                    raise
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt >= attempts - 1:
                    raise
            wait = backoff_wait(retry_resp, attempt)
            log.warning(
                "LLM HTTP %s from %s (structured). Waiting %.1fs before retry %d/%d.",
                status or "transport error", self.model, wait, attempt + 1, attempts - 1,
            )
            if on_retry is None or not on_retry(status, wait):
                time.sleep(wait)
        raise RuntimeError("LLM request failed after all retries")

    def _post_structured(self, payload: dict, headers: dict) -> httpx.Response | None:
        """One json_schema POST. None when the provider rejects json_schema (now sticky)."""
        resp = self._client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
        if resp.status_code == 400 and "reasoning" in resp.text.lower() and "reasoning_effort" in payload:
            log.info("Provider rejected reasoning_effort for %s; retrying without it", self.model)
            self._reasoning_unsupported = True
            payload.pop("reasoning_effort")
            resp = self._client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
        if resp.status_code in (400, 422):
            log.info("Provider rejected json_schema (HTTP %s); using json_object", resp.status_code)
            self._schema_unsupported = True
            return None
        return resp

    def ask(self, prompt: str, **kwargs) -> str:
        """Convenience: single user prompt -> assistant response."""
        return self.chat([{"role": "user", "content": prompt}], **kwargs)

    def close(self) -> None:
        self._client.close()
        if self._anthropic is not None:
            try:
                self._anthropic.close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass
        if self._fallback is not None:
            self._fallback.close()


class _GeminiCompatForbidden(Exception):
    """Sentinel: Gemini OpenAI-compat returned 403. Switch to native API."""
    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        super().__init__(f"Gemini compat 403: {response.text[:200]}")


class _EmptyLLMResponse(RuntimeError):
    """The provider returned a 2xx with empty/blank content (retryable)."""


class _ClaudeRefusal(_EmptyLLMResponse):
    """Claude ended with stop_reason "refusal" (handled like an empty reply)."""


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

_instance: LLMClient | None = None
_instance_lock = threading.Lock()
_named: dict[str, LLMClient] = {}


def reset_client() -> None:
    """Drop cached clients so the next get_client() re-reads env."""
    global _instance
    with _instance_lock:
        if _instance is not None:
            _instance.close()
            _instance = None
        for client in _named.values():
            client.close()
        _named.clear()


def get_client() -> LLMClient:
    """Return (or create) the module-level LLMClient singleton (thread-safe)."""
    global _instance
    if _instance is not None:
        return _instance
    with _instance_lock:
        if _instance is None:
            base_url, model, api_key = _detect_provider()
            log.info("LLM provider: %s  model: %s", base_url, model)
            _instance = LLMClient(base_url, model, api_key)
        return _instance


def get_client_for_model(model: str) -> LLMClient:
    """Client for an explicit model id (e.g. the scoring escalation tier).

    Resolves the provider from the model name with the same rules as LLM_MODEL
    and caches one client per model.
    """
    with _instance_lock:
        client = _named.get(model)
        if client is not None:
            return client
        base_url, resolved, api_key = _detect_provider(model)
        client = LLMClient(base_url, resolved, api_key)
        _named[model] = client
        log.info("LLM client for %s: %s %s", model, base_url, resolved)
        return client
