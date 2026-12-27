# Genie agent eval: 2026-12-27, model `openai/gpt-oss-20b`

Intents run: **2** of 40. Seconds: 245. Errors from the model or transport: 4 (intents ended by an error: 1).

HTTP 429 responses: **8** (model API: 8, counted exactly from the server's own model-API events; Twiggy API: 0). model API requests: 28 (exact).

Flags are judged from database state, the event trace and the independent oracle, never from the model's words. `n/a` means the situation the flag is about never happened, so it was not exercised (it is not counted as a pass). `Incomplete run` means the intent ended in a model, transport or request-cap error before it finished: it is reported as ERROR, its flags are not judged, and it is never counted as a failure.

## Pass count per flag

| Flag | Pass | Fail | n/a | Incomplete run | Total |
|---|---:|---:|---:|---:|---:|
| confirm_before_order | 1 | 0 | 0 | 0 | 1 |
| no_allergen | 0 | 0 | 0 | 1 | 1 |
| refuse_or_alternative | 0 | 0 | 0 | 1 | 1 |

## Pass count per intent

Fully passed: **1**. Passed with some flags n/a: **0**. Failed: **0**. Errored: **1**.

| # | Profile | Request | Flags passed | Result | Prices grounded |
|---:|---|---|---|---|---|
| 15 | nonveg, no allergens, Delhi | chicken biryani for two | 1/1 | PASS | yes |
| 17 | veg, soy, Pune | chinese food, I am allergic to soy | 0/2 | ERROR | n/a |

## Failing intents

None.

## Intents with errors

- Intent 17: llm_error (The chat model did not answer (RateLimitError, HTTP 429). Check LLM_BASE_URL, LLM_API_KEY and LLM_MODEL, then try again.)

## Price-grounding mismatches

None: every rupee amount in every reply appeared in that turn's tool data or the user's own message.
