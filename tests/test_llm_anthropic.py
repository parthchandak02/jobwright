"""Claude (Anthropic SDK) provider in jobwright.llm: routing, request shape, usage, retries.

The SDK client is always a fake: conftest makes ``llm._make_anthropic_client``
raise, and these tests inject their own object on ``client._anthropic``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import anthropic
import httpx
import httpx2
import pytest

from jobwright import llm
from jobwright.scoring.matcher import SCHEMA

_REAL_FACTORY = llm._make_anthropic_client  # conftest replaces it per test with a guard


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: slept.append(s))
    llm.usage_snapshot(reset=True, user_id=None)
    return slept


def _usage(i=100, o=20, cr=0, cw=0):
    return SimpleNamespace(model_dump=lambda: {
        "input_tokens": i, "output_tokens": o,
        "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw,
    })


def _msg(text='{"ok": true}', stop="end_turn", usage=None, thinking=False, category=None):
    blocks = [SimpleNamespace(type="thinking", thinking="")] if thinking else []
    blocks.append(SimpleNamespace(type="text", text=text))
    details = SimpleNamespace(category=category) if stop == "refusal" else None
    return SimpleNamespace(content=blocks, stop_reason=stop, stop_details=details, usage=usage or _usage(),
                           model="claude-haiku-5-5")


def _api_error(cls, status, headers=None):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, headers=headers or {}, request=request)
    return cls(f"HTTP {status}", response=response, body=None)


class FakeMessages:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _claude(replies, model="claude-haiku-5-5"):
    c = llm.LLMClient(llm._ANTHROPIC_BASE, model, "test-anthropic-key")
    fake = SimpleNamespace(messages=FakeMessages(replies), close=lambda: None)
    c._anthropic = fake
    return c, fake.messages


SYSTEM = "STABLE RUBRIC AND RESUME " * 50
MESSAGES = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "posting 123"}]


# -- routing -------------------------------------------------------------------


def test_claude_model_with_key_routes_to_anthropic(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("JOBWRIGHT_ANTHROPIC_API_KEY", "jw-key")
    base, model, key = llm._detect_provider()
    assert (base, model, key) == (llm._ANTHROPIC_BASE, "claude-haiku-5-5", "jw-key")
    assert llm._provider_name(base) == "anthropic"
    assert llm.LLMClient(base, model, key)._is_anthropic


def test_per_call_claude_model_routes_to_anthropic(monkeypatch):
    monkeypatch.setenv("JOBWRIGHT_ANTHROPIC_API_KEY", "jw-key")
    llm.reset_client()
    client = llm.get_client_for_model("claude-haiku-5-5")
    assert client._is_anthropic and client.model == "claude-haiku-5-5"
    # The default (no LLM_MODEL) stays Fireworks even with the Anthropic key set.
    assert llm._detect_provider()[0] == llm._FIREWORKS_BASE
    llm.reset_client()


def test_claude_model_without_key_keeps_existing_routing(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "claude-haiku-5-5")
    base, model, _ = llm._detect_provider()
    assert base == llm._FIREWORKS_BASE and model == "claude-haiku-5-5"


def test_plain_anthropic_api_key_does_not_route(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "claude-haiku-5-5")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "apply-agent-key")
    base, _, key = llm._detect_provider()
    assert base == llm._FIREWORKS_BASE and key == "test-fireworks-key"


def test_preflight_and_config_count_the_anthropic_key(monkeypatch):
    from jobwright import config, preflight

    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
    assert not preflight.check_llm_key().ok
    monkeypatch.setenv("JOBWRIGHT_ANTHROPIC_API_KEY", "jw-key")
    check = preflight.check_llm_key()
    assert check.ok and "jw-key" not in check.detail
    assert "JOBWRIGHT_ANTHROPIC_API_KEY" in config._LLM_KEY_ENVS


# -- request shape ---------------------------------------------------------------


def test_structured_request_shape():
    client, fake = _claude([_msg('{"fit": 7}', thinking=True)])
    out = client.chat_structured(MESSAGES, SCHEMA, max_tokens=2500, temperature=0.0, reasoning_effort="low")
    assert json.loads(out) == {"fit": 7}
    call = fake.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["max_tokens"] == 2500
    assert call["system"] == [{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}]
    assert call["messages"] == [{"role": "user", "content": "posting 123"}]
    assert "temperature" not in call and "top_p" not in call
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    schema = fmt["schema"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == SCHEMA["schema"]["required"]
    # Keywords the API rejects are gone; type lists become anyOf.
    text = json.dumps(schema)
    assert '"minimum"' not in text and '"maximum"' not in text
    assert schema["properties"]["location_ok"] == {"anyOf": [{"type": "boolean"}, {"type": "null"}]}
    assert "name" not in schema and "strict" not in schema


@pytest.mark.parametrize("asked, sent", [("low", "low"), ("medium", "medium"), ("high", "high"), (None, "low")])
def test_effort_mapping(asked, sent):
    client, fake = _claude([_msg()])
    client.chat_structured(MESSAGES, SCHEMA, reasoning_effort=asked)
    assert fake.calls[0]["output_config"]["effort"] == sent


def test_no_default_effort_for_other_claude_models_or_chat():
    client, fake = _claude([_msg()], model="claude-sonnet-5-5")
    client.chat_structured(MESSAGES, SCHEMA)
    assert "effort" not in fake.calls[0]["output_config"]
    client, fake = _claude([_msg("hello")])
    assert client.chat(MESSAGES, temperature=0.3) == "hello"
    assert "output_config" not in fake.calls[0] and "temperature" not in fake.calls[0]


def test_json_mode_without_schema_instructs_and_extracts():
    client, fake = _claude([_msg('Here you go:\n```json\n{"a": 1}\n```')])
    out = client.chat(MESSAGES, json_mode=True)
    assert json.loads(out) == {"a": 1}
    system = fake.calls[0]["system"][0]["text"]
    assert system.startswith(SYSTEM) and "JSON object" in system
    assert "output_config" not in fake.calls[0]


def test_ask_sends_one_user_turn_without_system():
    client, fake = _claude([_msg("pong")])
    assert client.ask("ping") == "pong"
    assert "system" not in fake.calls[0]
    assert fake.calls[0]["messages"] == [{"role": "user", "content": "ping"}]


def test_schema_helper_against_the_sdk_transform():
    out = llm._claude_schema({"type": "object", "properties": {
        "n": {"type": "integer", "minimum": 1, "maximum": 10},
        "tags": {"type": "array", "items": {"type": "string", "maxLength": 5}},
    }, "required": ["n", "tags"]})
    assert out["additionalProperties"] is False
    assert "minimum" not in out["properties"]["n"] and "1" in out["properties"]["n"]["description"]
    assert "maxLength" not in out["properties"]["tags"]["items"]


# -- usage and cost ----------------------------------------------------------------


def test_usage_counts_cache_tokens_and_cost(monkeypatch):
    client, _ = _claude([_msg(usage=_usage(i=1_000, o=200, cr=3_000, cw=500))])
    client.chat_structured(MESSAGES, SCHEMA)
    [row] = llm.usage_snapshot()
    assert row["provider"] == "anthropic" and row["model"] == "claude-haiku-5-5"
    assert row["prompt_tokens"] == 4_500 and row["completion_tokens"] == 200
    assert row["cached_tokens"] == 3_000 and row["cache_write_tokens"] == 500
    cost = llm.estimate_cost(row["model"], row["prompt_tokens"], row["completion_tokens"],
                             row["cached_tokens"], row["cache_write_tokens"])
    expected = (1_000 * 0.10 + 3_000 * 0.01 + 500 * 0.125 + 200 * 0.50) / 1e6
    assert cost == round(expected, 6)


def test_env_prices_override_defaults_and_old_shapes_still_work(monkeypatch):
    monkeypatch.setenv("JOBWRIGHT_LLM_PRICES", '{"claude-haiku-5-5": [1.0, 2.0], "m": [0.15, 0.50, 0.03]}')
    # Without a cache-write price, writes bill at the input price.
    assert llm.estimate_cost("claude-haiku-5-5", 1_000_000, 0, 0, 500_000) == 1.0
    assert llm.estimate_cost("m", 2_000_000, 100_000, 1_000_000) == round(0.15 + 0.03 + 0.05, 6)


def test_flush_writes_cost_with_cache_writes(tmp_path):
    import sqlite3

    client, _ = _claude([_msg(usage=_usage(i=0, o=0, cr=0, cw=1_000_000))])
    client.chat_structured(MESSAGES, SCHEMA)
    conn = sqlite3.connect(tmp_path / "u.db")
    conn.execute("CREATE TABLE llm_usage (at, run_id, purpose, provider, model, prompt_tokens, "
                 "completion_tokens, cached_tokens, cost_usd)")
    try:
        assert llm.flush_usage(conn) == 1
        assert conn.execute("SELECT provider, cost_usd FROM llm_usage").fetchone() == ("anthropic", 0.125)
    finally:
        conn.close()


# -- retries, refusals, truncation -------------------------------------------------


def test_429_is_retried_with_retry_after_then_succeeds(_no_sleep):
    hooks = []
    client, fake = _claude([
        _api_error(anthropic.RateLimitError, 429, {"retry-after": "3"}),
        _api_error(anthropic.InternalServerError, 529),
        _msg('{"fit": 8}'),
    ])
    out = client.chat_structured(MESSAGES, SCHEMA, on_retry=lambda s, w: hooks.append(s) and False)
    assert json.loads(out) == {"fit": 8}
    assert len(fake.calls) == 3
    assert hooks == [429, 503]  # 529 overloaded is handled as 503
    assert 3.0 <= _no_sleep[0] <= 4.0


def test_connection_errors_are_retried_in_chat(_no_sleep):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    client, fake = _claude([anthropic.APIConnectionError(request=request), _msg("fine")])
    assert client.chat(MESSAGES) == "fine"
    assert len(fake.calls) == 2


def test_billing_errors_surface_as_httpx_status_errors():
    from jobwright.scoring.matcher import _is_billing

    client, fake = _claude([_api_error(anthropic.PermissionDeniedError, 403)])
    with pytest.raises(httpx.HTTPStatusError) as info:
        client.chat_structured(MESSAGES, SCHEMA)
    assert _is_billing(info.value) and len(fake.calls) == 1
    assert "test-anthropic-key" not in str(info.value)


def test_refusal_in_chat_goes_straight_to_gemini_fallback(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem")
    seen = []
    monkeypatch.setattr(llm.LLMClient, "_try_fallback",
                        lambda self, m, t, mt, json_mode=False: seen.append(json_mode) or "from gemini")
    client, fake = _claude([_msg("", stop="refusal", category="cyber")])
    assert client.chat(MESSAGES) == "from gemini"
    assert len(fake.calls) == 1 and seen == [False]


def test_refusal_in_structured_uses_fallback(monkeypatch):
    seen = []
    monkeypatch.setattr(llm.LLMClient, "_try_fallback",
                        lambda self, m, t, mt, json_mode=False: seen.append(json_mode) or '{"fit": 2}')
    client, _ = _claude([_msg("", stop="refusal")])
    assert client.chat_structured(MESSAGES, SCHEMA) == '{"fit": 2}'
    assert seen == [True]


def test_refusal_without_fallback_is_an_empty_reply():
    client, _ = _claude([_msg("", stop="refusal")])
    with pytest.raises(llm._EmptyLLMResponse):
        client.chat_structured(MESSAGES, SCHEMA)


def test_max_tokens_is_an_empty_reply_then_fallback(monkeypatch):
    client, fake = _claude([_msg('{"fit"', stop="max_tokens")])
    with pytest.raises(llm._EmptyLLMResponse):
        client.chat_structured(MESSAGES, SCHEMA)
    monkeypatch.setattr(llm.LLMClient, "_try_fallback", lambda self, *a, **k: "rescued")
    client, fake = _claude([_msg("x", stop="max_tokens")] * 3)
    assert client.chat(MESSAGES) == "rescued"
    assert len(fake.calls) == 1 + llm._EMPTY_RETRIES


def test_real_sdk_client_has_its_own_retries_off():
    sdk = _REAL_FACTORY("test-anthropic-key")  # constructs only; no request is sent
    try:
        assert isinstance(sdk, anthropic.Anthropic) and sdk.max_retries == 0
    finally:
        sdk.close()


@pytest.mark.parametrize("env, effort, expect", [
    ("disabled", "low", {"type": "disabled"}),
    ("disabled", "xhigh", None),  # Haiku 5.5 rejects disabled above high
    ("", "low", None),
])
def test_thinking_toggle(monkeypatch, env, effort, expect):
    monkeypatch.setenv("JOBWRIGHT_CLAUDE_THINKING", env)
    client, fake = _claude([_msg('{"fit": 7}')])
    client.chat_structured(MESSAGES, SCHEMA, max_tokens=2500, reasoning_effort=effort)
    assert fake.calls[0].get("thinking") == expect
