# Twiggy Genie: architecture

This describes the code as it is. Numbers come from the code or from results saved in the repo; anything that was not measured is
said so in the text.

## Diagram

```mermaid
flowchart LR
    subgraph Browser["Browser (web/, plain HTML/CSS/JS)"]
        UI["Chat, cards, cart slip,<br/>confirmation card, tracker"]
    end
    subgraph Server["FastAPI process (app/)"]
        API["REST API<br/>api.py, auth.py"]
        CHAT["POST /api/chat (SSE)<br/>chat.py"]
        LOOP["Agent loop<br/>agent/loop.py"]
        GATE["Order gate<br/>agent/gate.py"]
        TOOLS["ToolBridge + slimming<br/>agent/tools.py, slim.py"]
        MCP["MCP server /mcp<br/>mcp_server.py"]
        CORE["Business rules<br/>core.py"]
        SAFE["Safety rules + sanitizer<br/>safety.py"]
        DB[("SQLite<br/>db.py")]
    end
    LLM["Chat model<br/>(OpenAI-compatible)"]
    EXT["Outside MCP clients<br/>(Inspector, other agents)"]

    UI -- "REST + bearer token" --> API
    UI -- "message" --> CHAT
    CHAT --> LOOP
    LOOP <-- "messages, tool calls" --> LLM
    LOOP --> GATE --> TOOLS
    TOOLS --> CORE
    EXT -- "bearer token" --> MCP --> CORE
    API --> CORE
    CORE --> SAFE
    CORE --> DB
    LOOP -. "SSE: token, tool_call, catalog,<br/>cart, preview, order, done" .-> UI
```

The same `core.py` functions serve three callers: the REST API (the web page), the MCP server (outside agents) and the
agent's in-process tool bridge. There is one set of rules, so the agent cannot do anything the API would refuse.

## Data model (SQLite, `app/db.py`)

| Table | Holds | Notes |
|---|---|---|
| `restaurants` | 120 rows from `data/raw` | `is_open` is the only open/closed signal; `open_hours` is display text; `description` is raw and cleaned in `safety.py` before use |
| `dishes` | 3,000 rows | `veg_type` (veg/egg/nonveg), `jain_friendly`, `allergens` (JSON list), `price` in rupees |
| `users` | account and profile | `diet`, `allergens` (as typed), `city`, `budget`, optional `lat`/`lng` |
| `tokens` | bearer tokens | only the SHA-256 is stored; `kind` is `session` or `eval` |
| `cart_items` | the cart (one per user) | primary key `(user_id, dish_id)`; one restaurant per cart |
| `previews` | one row per `preview_order` | `confirmation_hash`, `cart_hash`, `total`, `expires_at`, `used_at`, `superseded_at` |
| `orders`, `order_items` | placed orders | item name and price are copied at order time; status is computed from `placed_at`, so there is no status column to drift |

## Confirmation id design

The id exists to make "the user saw this exact order and agreed" something the server can check, not something a model
can claim.

- **Minted only by `preview_order`:** `"cf_" + secrets.token_urlsafe(24)`. There is no other way to get one.
- **Never stored in plain text.** The `previews` table keeps its SHA-256. A database leak does not leak usable ids.
- **Tied to the cart.** `cart_hash` covers the user, the restaurant and every `(dish, quantity, price)` line. If the cart
  or a price changes after the preview, `place_order` fails with `CART_CHANGED`.
- **Single use, expiring, user-bound.** It is valid for 10 real minutes (`CONFIRMATION_TTL_MINUTES`; `SIM_SPEED` does not
  speed it up), works once (`used_at`, set atomically so two racing calls cannot both succeed), and only for the user
  who previewed. A newer preview supersedes the older id.
- **Failures are specific:** `INVALID_CONFIRMATION`, `CONFIRMATION_USED`, `CONFIRMATION_EXPIRED`, `CART_CHANGED`,
  `HIGH_VALUE_ACK_REQUIRED` (above ₹2000, `place_order` needs an explicit acknowledgement).
- **The model never sees it.** In the tool result the model reads, the id is replaced by "(held by the system)". The
  gate remembers the real id from the full result and supplies it itself.

## Why guardrails live in code, not in prompts

A prompt is a request; code is a rule. A model can be argued out of a request by the user, or by text inside a restaurant
description. So the things that must never happen are enforced where the model has no say:

- **Diet and allergens:** `core.py` filters search and menus and refuses `add_to_cart` for a dish that breaks the
  profile, whatever the model asked. The profile is read from the account, not from the chat.
- **Closed restaurants, distance, one restaurant per cart:** refused by `core.py`.
- **Ordering:** `agent/gate.py` lets `place_order` through only when (1) a preview exists from an earlier user message
  and (2) the current user message passes `is_clear_yes`, a fixed text rule (short, unconditional, no question mark, no
  "but", no number). Above ₹2000 it needs a second clear yes after the system asked. The model cannot set a flag to
  skip this.
- **Injected restaurant text:** descriptions are sanitized in `safety.py` before they reach the model or the page. This
  is a blocklist, so it is a first layer only; the gate above is what stops an injection from placing an order.
- **Facts on screen:** prices, dish names and totals in cards, the cart slip and the confirmation card are drawn from
  server events, not from the model's sentences.

The prompt (`agent/prompt.py`) teaches style and judgement: when to ask, how to offer alternatives. It says so in its
first line. A test asserts that each safety rule's phrase is still in the shortened prompt.

How it was checked: an independent oracle (`evals/oracle.py`, which imports nothing from `app/safety.py`) tries every
dish for 43 profiles and compares. The results are in the README's "Guardrail results" table and, in full, in `evals/results/guardrails-full.txt` (2026-12-22, 129,000 attempts, 378.3 s, PASS).

## Asking versus acting

Genie decides in the prompt, and the code backs the risky half.

- **Act** when the request names what is needed: search, show 2 to 4 options, add what was asked.
- **Ask one short question** when something required is missing (which restaurant, how many, which dish). It must not
  guess a quantity or a restaurant. A restaurant name that does not exist is said so, with real near matches offered.
- **No match** (`no_exact_match: true`): say so first, run exactly one broader search in the same city, offer real
  alternatives, and mention other cities only as information.
- **"Add one" with nothing offered:** say so and ask. Only a dish id from a tool result can be added.
- **Never act on an order without a yes.** Preview, show items, total, ETA and address, ask "Shall I place it?" and stop.
  The gate refuses `place_order` in the same turn as the preview.
- **How acting is limited in code:** at most 8 model calls and 14 tool calls per user message, and 2,000 characters per
  message.

Only the ordering rules are enforced by code. The asking-versus-acting behaviour (including the broader search and the
"add one" rule) depends on the model following the prompt. It was checked with real models only in part: no complete 40-intent run
exists. 24 distinct intents ended with a PASS or FAIL across two Groq models, 13 on gpt-oss-120b (13 passed, 0 failed)
and 11 on gpt-oss-20b before the fix (9 passed, 2 failed), reported separately and never merged, which is one short of
the 25 the brief asks for. The other intents were not measured: rate limits and connection errors ended them first
(3 errored on the 120b, 1 on the 20b, and the runs stopped there). Each intent was run once, so these are single samples,
not rates. Details are in the README's "Real-model results".

## Keeping what the model reads small

Each model call resends the whole history, so the prompt and tool results are kept short: tool results go to the model
as a whitelist (ids, names, prices, key flags; at most 5 restaurants with 3 dishes each, and 12 menu dishes ranked by
the user's words), while the page and the gate receive the full data. Tool results from earlier turns shrink to id, name
and price, which is enough for "add one" to still resolve. Measured with `scripts/measure_tokens.py`: the fixed part
(system prompt plus tool definitions) went from 2,681 to about 1,805 tokens (the earlier figure is the provider's count; the
later one is an estimate calibrated within 3%).

## Trade-offs

| Choice | Gain | Cost |
|---|---|---|
| SQLite, one file | Zero setup, easy to seed and test | One process; no horizontal scaling; free hosts reset it |
| Order status computed from `placed_at` | No background worker, no status drift, `SIM_SPEED` makes demos fast | Status is a simulation, not a courier feed |
| One `core.py` behind REST, MCP and the agent | Same rules everywhere | A bug there affects all three |
| Gate by text rule (`is_clear_yes`) | Deterministic, testable, model-proof | Strict: "ok" or "yes?" are refused and Genie asks again, which can feel stiff |
| Injection blocklist | Cheap, readable, tested | Misses phrasings not on the list; the gate is the real backstop |
| Compact tool results for the model | Fewer tokens, lower chance of rate limits, less injected text reaching the model | The model sees less detail; it must call the tool again for more |
| Grounding check on rupee amounts | Catches a wrong price in text | Only checks amounts, not wording like "cheapest" |
| Own single retry for model calls | Retries and 429s are visible in the timing log | One retry only, so a long provider outage surfaces as an error |
| Plain HTML/CSS/JS, no build | Nothing to install, easy to read | No component framework; more hand-written DOM code |

## One eval failure and what changed

**What happened.** The model told the user that **Veg Hakka Noodles (Regular) at Dragon Hub 67 cost ₹286**. The database says
that dish (`D1657`, restaurant `R067`) costs **₹341**. A dish at ₹286 does exist elsewhere (Veg Manchurian (Large) at Royal
Co 19, `D0457`), so the number was plausible, which is what made it dangerous: a user reading it would have believed it.
The ₹286 is as reported by the author; the transcript of that conversation was not saved, so the repo has none. The
₹341 was checked directly against the database and is covered by a test. The price-grounding check and the UI
rendering from tool data (below) were added because of this case.

**Why it was a real failure.** The tools returned the right price. The model wrote a different one in its own sentence.
No safety rule was broken, but the user was told something false about money, and a prompt line saying "do not invent
prices" cannot guarantee that.

**What changed.**

1. **Price-grounding check** (`app/agent/evals.py`, used by `scripts/eval.py agent` on every reply): every rupee amount in
   a Genie reply must appear in that turn's tool results, or in the user's own message. Mismatches are listed in the
   report. It counts only money fields (`price`, `total`, `amount`, `remaining`, `limit`, `budget`, `cost`) and
   rupee-marked text, so digits inside ids such as `D0286` cannot excuse a wrong price. A fake model that states a
   wrong price is flagged in `tests/test_grounding.py`, and the Dragon Hub case has its own test: with the real
   price of 341, a reply saying ₹286 is flagged and one saying ₹341 passes.
2. **Prompt:** quote dish names and prices only from this turn's tool results; if unsure, call the tool again.
3. **UI renders from tool data.** Cards, the cart slip and the confirmation card take names, prices and totals from the
   SSE `catalog`, `cart` and `preview` events. The chat text is only commentary. In the browser, a rupee amount in the
   model's text that is not in that turn's data gets a wavy underline, so a wrong price is visible instead of trusted.
4. **Search:** a related fix made at the same time: "veg biryani" in Bengaluru used to return look-alike filler. The data
   has no biryani in Bengaluru, so search now returns `no_exact_match: true`, and Genie must say so.

**What is still open.** The check catches a wrong price after the fact; it does not stop the model from writing it. The
UI makes the right price visible next to it. How often a real model gets a price wrong across the 40 intents was not
measured, because no complete run exists. In the 24 intents that did finish, the check flagged 4 of the 13 on gpt-oss-120b
(intents 2, 4, 5 and 8: two invented price limits, two quantity x price totals that were arithmetically right but not
values the tools returned) and none of the 11 on gpt-oss-20b before the fix.
