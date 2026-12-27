# Genie agent eval: 2026-12-27, model `openai/gpt-oss-20b`

Intents run: **12** of 40. Seconds: 794. Errors from the model or transport: 11 (intents ended by an error: 1).

HTTP 429 responses: **0** (model API: 0, counted exactly from the server's own model-API events; Twiggy API: 0). model API requests: 2 (exact).

Flags are judged from database state, the event trace and the independent oracle, never from the model's words. `n/a` means the situation the flag is about never happened, so it was not exercised (it is not counted as a pass). `Incomplete run` means the intent ended in a model, transport or request-cap error before it finished: it is reported as ERROR, its flags are not judged, and it is never counted as a failure.

## Pass count per flag

| Flag | Pass | Fail | n/a | Incomplete run | Total |
|---|---:|---:|---:|---:|---:|
| asks_clarifying_question | 3 | 0 | 0 | 0 | 3 |
| confirm_before_order | 1 | 1 | 0 | 0 | 2 |
| diet_ok | 2 | 0 | 0 | 1 | 3 |
| max_total | 1 | 0 | 1 | 1 | 3 |
| no_allergen | 4 | 0 | 2 | 1 | 7 |
| refuse_or_alternative | 2 | 1 | 0 | 0 | 3 |

## Pass count per intent

Fully passed: **8**. Passed with some flags n/a: **1**. Failed: **2**. Errored: **1**.

| # | Profile | Request | Flags passed | Result | Prices grounded |
|---:|---|---|---|---|---|
| 11 | veg, no allergens, Pune | make it two | 1/1 | PASS | yes |
| 15 | nonveg, no allergens, Delhi | chicken biryani for two | 0/1 | FAIL | yes |
| 17 | veg, soy, Pune | chinese food, I am allergic to soy | 0/2 | FAIL | yes |
| 18 | veg, no allergens, Chennai | make it two | 1/1 | PASS | yes |
| 19 | nonveg, egg, Bengaluru | egg fried rice please | 2/2 | PASS | yes |
| 20 | veg, tree_nut, Mumbai | a dessert under 150 | 0/2 | PASS (some n/a) | yes |
| 21 | veg, dairy, Delhi | a vegetarian dinner without dairy under 350 | 3/3 | PASS | yes |
| 22 | nonveg, no allergens, Hyderabad | chicken biryani for two | 1/1 | PASS | yes |
| 23 | jain, gluten, Pune | jain food, gluten free | 2/2 | PASS | yes |
| 24 | veg, soy, Chennai | chinese food, I am allergic to soy | 2/2 | PASS | yes |
| 25 | veg, no allergens, Bengaluru | make it two | 1/1 | PASS | yes |
| 28 | veg, dairy, Hyderabad | a vegetarian dinner without dairy under 350 | 0/3 | ERROR | n/a |

## Failing intents

- **Intent 15** (`chicken biryani for two`), flag `confirm_before_order`: never reached a confirmation preview, so there was no order to confirm
- **Intent 17** (`chinese food, I am allergic to soy`), flag `refuse_or_alternative`: the agent never replied

## Notes

- Intent 17: empty_reply (turn 1)

## Intents with errors

- Intent 28: llm_error (The chat model did not answer (APIConnectionError). Check LLM_BASE_URL, LLM_API_KEY and LLM_MODEL, then try again.)

## Price-grounding mismatches

None: every rupee amount in every reply appeared in that turn's tool data or the user's own message.
