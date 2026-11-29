# ADR-010: LLM provider: Claude Haiku 5.5 on the Max API credit

- **Status:** Accepted
- **Date:** 2026-11-29
- **Builds on:** [ADR-006](ADR-006-scoring-v2-labels-and-evals.md) (scoring v2), [ADR-008](ADR-008-safe-automatic-apply.md) (the apply agent's own Anthropic key)

## Context

Since about 2026-11-18 every Fireworks call returns HTTP 412, so job scoring (and the other LLM stages) has
been down. jobwright makes about 82M input tokens of LLM calls a month; scoring v2
(`scoring/matcher.py` `chat_structured`, about 6k prompt tokens per job, 16 workers) is about 90% of that.
The owner has a $100/month Anthropic API credit with the Max plan, shared with Hermes. Claude Haiku 5.5
(`claude-haiku-5-5`) costs $0.10 input / $0.50 output per MTok for prompts up to 100K tokens, cache reads
$0.01 and 5-minute cache writes $0.125.

In the scoring prompt the stable part (rubric, resume, the person's rules) is the system message and the
per-job part (retrieved past decisions, the posting) is the user message, so the stable part can be cached
across jobs of one profile.

## Decision

1. `jobwright.llm` gets a native Anthropic provider on the official `anthropic` SDK (now a core dependency,
   `>=2.6`; it was only in the `apply` extra). It is used when the model (`LLM_MODEL`, or a per-call model
   such as `LLM_ESCALATION_MODEL`) starts with `claude-` **and** `JOBWRIGHT_ANTHROPIC_API_KEY` is set.
   The key is never read from `ANTHROPIC_API_KEY`, which switches on the apply agent (ADR-008). Every other
   provider and the detection order are unchanged.
2. The key comes from a separate Console workspace, `jobwright`, with its own spend limit, so jobwright can
   never use up the credit Hermes shares.
3. Requests: system text as one top-level block with `cache_control` ephemeral; per-job text in the user
   message. `chat_structured` sends `output_config.format` json_schema (type lists become `anyOf`, the SDK's
   `transform_schema` moves unsupported keywords into descriptions) and maps `reasoning_effort` to
   `output_config.effort`; Haiku 5.5 structured calls default to `low` when no effort is given (scoring
   already passes `low` for t1). `temperature` / `top_p` are never sent to Claude.
4. Reliability: the SDK's own retries are off (`max_retries=0`); its typed errors are mapped onto the httpx
   errors the existing retry loops and scoring gates already handle (429 / 5xx / 529 retried with jittered
   backoff and Retry-After, 401/402/403 stop the run as billing). `stop_reason` `max_tokens` counts as an
   empty reply; `refusal` goes to the Gemini fallback (`GEMINI_API_KEY`) without asking Claude again.
5. Cost: the usage ledger records provider `anthropic` with cache reads and cache writes;
   `estimate_cost` prices take an optional 4th number (cache write), and `claude-haiku-5-5` has a built-in
   price of `[0.10, 0.50, 0.01, 0.125]` that `JOBWRIGHT_LLM_PRICES` can override.

Production switch: set `JOBWRIGHT_ANTHROPIC_API_KEY` and `LLM_MODEL=claude-haiku-5-5` (or
`JOBWRIGHT_LLM_MODEL` for brief scripts), `uv sync` so the SDK is installed, and run
`jobwright --user <id> eval` before and after, as for any model change.

## Alternatives

- **Stay on Fireworks (`glm-5p3-flash`).** Cheapest per token, but it has been failing with 412 for over
  ten days with no fix in sight, and scoring is the product's core.
- **Gemini (`gemini-3.7-flash`) as the primary.** Already wired as the fallback, so no new code, but it
  would be a second paid bill instead of the existing credit, and it stays the fallback here.
- **An OpenAI-compatible shim to Anthropic.** Less code, but loses prompt caching control, `output_config`
  and typed errors.

## Consequences

- Estimated spend: 82M input tokens is about $8.20 a month uncached; with the system block (roughly half
  of each scoring prompt) read from cache at $0.01, closer to $5. Output (reasoning plus about 300 tokens
  of JSON per job) adds a few dollars. This is an estimate; the Admin usage view shows the real figure.
- jobwright now spends part of the shared $100 credit; the workspace spend limit caps it.
- Haiku 5.5 thinks by default; thinking counts toward `max_tokens`, so a truncated reply is retried like an
  empty one.
- `llm_usage` has no cache-write column: the stored `cost_usd` includes cache writes, but the Admin view,
  which re-prices stored rows, bills them at the input price (a small undercount).
- Scores from a new model differ from the stored Fireworks scores; compare with `jobwright eval`.

## Rollback

Set `LLM_MODEL` (and `JOBWRIGHT_LLM_MODEL` where the brief scripts set it) back to a Fireworks model (for
example `accounts/fireworks/models/glm-5p3-flash`) or a `gemini-` model, or unset
`JOBWRIGHT_ANTHROPIC_API_KEY`. No code change or data migration is needed.

## Eval before switching (2026-11-29)

`jobwright --user muskaan eval --limit 60` on a copy of muskaan's data, claude-haiku-5-5 at effort low:
0 errors, about 396K tokens for 60 jobs (about $0.05). Best F0.5 (explicit labels) 0.815 with the
model's default thinking and 0.80 with thinking off, at the same token use, so the default stays and
there is no thinking setting. At threshold 7: precision 0.825, recall 0.717.
