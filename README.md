## AI usage log

Dated from `git log`. Claude Code wrote most of the code in this repository. I used Claude in the chat app to plan the steps, write the prompts I pasted into Claude Code, and review its reports and the eval results. I ran the commands, decided what to keep, and checked the results. This log was drafted with Claude's help from the history of the work, and I corrected it.

### 2026-12-21

- **4281ad9, 247a53d, b9abd3f:** scaffold and schema; core cart and orders; safety rules and injection stripper.
  - I asked Claude Code to build the data loader, one module for all cart and order logic, and the diet and allergen rules in code instead of in prompts. I read its reports and checked the results with Claude in the chat. I kept the rule that the REST API, the MCP tools and the agent only call that one module.
- **0a3bf80, b8cd9f2:** REST API; MCP server.
  - Claude Code built the REST API and then the MCP server with the official SDK. I ran the checks myself in PowerShell against the running server: the tool list returned 11 tools, and a request without a token was refused.
- **878eff4, 42a92ad:** Railway and Render deploy preparation.
  - I could not pay for Railway, so I moved to Render's free plan. Claude Code added a fallback that keeps the database in `/tmp` and reloads the catalogue and demo logins on every start. I deployed it on Render and set the health check path myself.
- **adb8de8, ca4152b, 9a4342e:** Genie agent core, its tests, the chat smoke script.
  - Claude Code built the agent loop, the order gate and its tests. The gate only allows `place_order` after a preview from an earlier turn and a clear yes, and the model never sets the confirmation flag. I ran the smoke script against a real model to see how it behaved.

### 2026-12-22

- **75b897b, 64be5bd:** search diet filters and `no_exact_match`; price-grounding eval; Genie prompt changes.
  - I saw Genie quote Veg Hakka Noodles at Dragon Hub 67 for ₹286 when the database says ₹341. That led to the price-grounding check and rendering prices from tool data. I also thought search was ignoring dish names, and Claude Code showed that Bengaluru simply has no biryani dishes, so I dropped that idea. The real search fixes followed.
- **7f8dc5d:** the web app.
  - I asked for a good chat UI. Claude Code built the plain HTML, CSS and JS app. When I tested it I asked how an order can be placed without a payment method, so it is shown as simulated cash on delivery.
- **5bec27f, 972e00c:** `.env` loading; timing logs.
  - These came after the model was slow and I hit errors. A stray space after `LLM_MODEL=` in my `.env` caused a 404 until I found and removed it. The timing log prints only milliseconds and status codes, never messages or keys.
- **b0af97e:** `scripts/eval.py` (guardrails and agent modes).
  - Claude Code built the guardrail sweep with an independent oracle and the 40-intent agent eval. I ran the guardrail sweep and the live checks myself.
- **71c1de8:** fewer tokens per model call; `LLM_REASONING_EFFORT`; `check_llm.py`.
  - This fixed 413 and 429 errors on Groq's free tier. The model now reads shorter tool results, while the page and the order gate still get the full data.
- **5ad8c02:** eval circuit breaker, ERROR status, real 429 count, `--max-requests`.
  - My first full run with Gemini was almost all HTTP 429, and the report counted them as failures. I noticed it was not a real result, and we changed the harness so errors are ERROR and never a failure. I deleted the invalid result files.
- **The docs commit (README.md, ARCHITECTURE.md).**
  - Claude Code wrote the first drafts and left placeholders where it did not have facts. I filled them later from real results. I also fixed a BOM and Windows line endings in the saved guardrail output that a test caught.

### 2026-12-27

- **2a662fc:** the agent never ends a turn with no text (one retry, then a fixed fallback); three new prompt rules against stalled turns.
  - From the eval I picked two real failures. Claude Code read the saved transcripts and found the causes: an empty reply (intent 17) and a stalled turn (intent 15). It added the fix and four unit tests, and I reran intent 15, which passed. The intent 17 rerun was blocked by rate limits, so the unit tests are the evidence.
- **08d4496:** saved real-model eval results (Groq gpt-oss-120b and gpt-oss-20b, before and after the fix).
  - I cleaned the results folder before committing, because some files were duplicates and one was mislabelled as an after-fix result. I kept the two models in separate files.
- **7a1d0b2:** README: real eval results, failures and fixes, live link.
  - Claude Code computed the numbers from the saved result files. I told it to use the files and not my figures, and it reported where they differed.
- **6938474:** README: AI usage log skeleton for 22-27 Dec.
  - Claude Code listed the commits. The text under each is mine.
- **546b312, 012424f:** ARCHITECTURE.md: remaining placeholders replaced with real eval facts.
  - I asked for no invented numbers: anything not measured is said to be not measured. I checked that the tests for the ₹341 price exist.

### Overall

- Which parts were written with AI help: almost all of the code was written by Claude Code from prompts, and Claude in the chat app helped me plan, write prompts and review. I was not typing the code myself.
- What you changed or rejected by hand: I moved from Railway to Render because I could not pay, dropped a wrong idea about search, rejected the first eval run because it was only rate-limit errors, kept errors visible in the results, and removed duplicate and mislabelled result files.
- How the output was checked (tests, the oracle sweep, the browser run): the test suite (543 pass by default), the 129,000-attempt guardrail sweep against an independent oracle, 10 live checks and a live MCP walkthrough on the deployed server, real-model evals on 24 intents, and my own login and chat tests in the browser.