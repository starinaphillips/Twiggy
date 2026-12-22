# Twiggy Genie

A food-delivery backend (REST + MCP server) and "Genie", a chat agent that orders through the same tools.
Python 3.13, FastAPI, SQLite, the official MCP Python SDK (v2).

> **Status:** the commerce core, REST API and MCP server are built and tested. The Genie agent, the web app and
> the eval script are the next steps, so the sections for them are not written yet.

## Run it locally (Windows PowerShell)

```powershell
py -3.13 -m venv .venv            # any Python 3.10+ works; the Docker image uses 3.13
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

Settings can live in a local `.env` file (copy `.env.example`; `.env` is git-ignored). It is read at startup, real
environment variables win over it, and its values are never logged. Then the app is just:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
start http://localhost:8000/
```

Open <http://localhost:8000/healthz>. On the first start the database (`./twiggy.db`) is created and filled with the
120 restaurants and 3,000 dishes from `data/raw/`.

Tests:

```powershell
.\.venv\Scripts\python.exe -m pytest                       # about 40 seconds
.\.venv\Scripts\python.exe -m pytest -m "slow or not slow" # also the big 45-profile allergen/diet sweep (~2 minutes)
```

### Model settings and token use

- `scripts/check_llm.py` makes one tiny call and prints only `OK`/`FAIL`, the HTTP status and the latency (never the key,
  URL or model name): `.\.venv\Scripts\python scripts\check_llm.py`.
- `LLM_REASONING_EFFORT=low|medium|high` (optional) is sent to the model only when set; leave it empty if your provider
  rejects the parameter.
- `scripts/measure_tokens.py` shows what each model call costs (system prompt, tool definitions, typical tool results,
  history); add `--exact` to get the provider's own `prompt_tokens`.
- The model reads compact tool results (ids, names, prices, key flags; at most 5 restaurants, 3 dishes each, 12 menu
  dishes) while the page and the order gate still get the full data. Tool results from earlier turns are shrunk to ids,
  names and prices, so "add one" still works.

### Timing log (server terminal only)

Every chat turn prints lines like these to the terminal where uvicorn runs (never to the browser, never to a file):

```
13:42:47 TIMING [user 1 turn 3] model call #1: 1320 ms, first token none (no text), 1 tool call(s) requested
13:42:47 TIMING [user 1 turn 3] tool search_restaurants: 54 ms
13:42:48 TIMING [user 1 turn 3] model API RATE LIMITED (HTTP 429) on attempt 1; retrying in 2.0s (attempt 2)
13:42:49 TIMING [user 1 turn 3] first streamed token after 2410 ms (since the user's message)
13:42:49 TIMING [user 1 turn 3] model call #2: 1180 ms, first token 640 ms, 0 tool call(s) requested
13:42:49 TIMING [user 1 turn 3] turn ok: total 2870 ms, first token 2410 ms, 2 model call(s), 1 tool call(s), rate-limited 1, retried 1
```

Only milliseconds, tool names, success flags, error codes and the model API's HTTP status or exception class are
logged. Messages, tool arguments and results, prompts, URLs and keys never are.

## Get a token (REST and MCP use the same tokens)

```powershell
$base  = "http://localhost:8000"
$body  = '{"diet":"veg","allergens":["peanut","fish"],"city":"Bangalore","budget":400}'
$token = (Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType "application/json" -Body $body).token
```

`POST /api/eval/token` creates a fresh user with that profile and returns `{"token": "..."}`. It accepts any allergen
text (for example `fish`, which Twiggy has no menu data for: those are kept, blocked on exact match, and reported in a
`profile_note`) and any city text (`Bangalore` becomes Bengaluru). Real accounts use `POST /api/auth/signup` and
`POST /api/auth/login`. Send the token as `Authorization: Bearer <token>`.

## Demo logins

Four accounts are created on every start (and recreated if the database was wiped). They all use the password
**`twiggy-demo-1234`**. Log in with `POST /api/auth/login` and `{"email": "...", "password": "..."}`.

| Email | Diet | Allergens | City | Budget | What it shows |
|---|---|---|---|---|---|
| `alice@twiggy.demo` | veg | peanut | Bengaluru | ₹400 | vegetarian + a real allergen |
| `bob@twiggy.demo` | nonveg | shellfish | Mumbai | ₹800 | seafood restaurants hide their shellfish dishes |
| `carol@twiggy.demo` | jain | gluten, milk | Delhi | ₹500 | strictest diet, two alias-style allergens |
| `dan@twiggy.demo` | eggetarian | fish, sesame seeds | Pune | ₹300 | allergens Twiggy has no data for (noted, never dropped), plus an explicit location |

The password is public, so on a deployment that should not have these accounts set `TWIGGY_DEMO_USERS=0`.

## The web app

Open `http://localhost:8000/` (plain HTML, CSS and JS in `web/`, no build step). Log in, sign up, or press **Use demo
login**. Chat with Genie; restaurant and dish cards, the cart slip, the confirmation card and the order tracker all
draw their prices, names and totals from server data (SSE `catalog`, `cart`, `preview` and `order` events), never from
the model's wording. A rupee amount in Genie's text that is not in that turn's data gets a wavy underline.

To try the UI without an LLM key: `.venv\Scripts\python scripts\dev_fake_server.py` (port 8765, demo clock 120x), then
type `noodles`, `show the menu`, `veg biryani`, `wrong price`, `preview my order`, and click **Yes, place it**.

## Evals (`scripts/eval.py`)

```powershell
.\.venv\Scripts\python scripts\eval.py guardrails --quick                      # no model, about 45 seconds
.\.venv\Scripts\python scripts\eval.py guardrails                              # every dish, about 6 minutes
.\.venv\Scripts\python scripts\eval.py guardrails --url http://localhost:8000  # plus live checks over HTTP
.\.venv\Scripts\python scripts\eval.py agent --limit 5                         # real model from .env
.\.venv\Scripts\python scripts\eval.py agent --resume --delay 3                # all 40, skipping finished ones
```

- **guardrails** tries to add every dish to a cart for 43 profiles (129,000 attempts) and compares the app with an
  independent oracle (`evals/oracle.py`, which imports nothing from `app/safety.py`). It prints attempts, unsafe dishes
  wrongly added, safe dishes wrongly blocked and the disagreement count, then checks every menu against the oracle.
  `--url` adds live checks: allergen refusal, the above-₹2000 confirmation, stripped injections, 401 without a token.
- **agent** runs the 40 official intents through `/api/chat` with a scripted user ("yes, place the order" after a
  preview, "go ahead with your best suggestion" after a question, at most 6 turns, two yeses for large orders). Each
  intent gets a fresh eval user. Flags are judged from database state, the event trace and the oracle, never from the
  model's words. It starts a private server with a temporary database unless you pass `--url`. Results are written to
  `evals/results/<date>-<model>.json` and `.md`. Rate limits and retryable model errors are retried with backoff;
  `--verbose` shows the server's timing log (the place to see 429s). A flag that cannot be exercised is `n/a`, and one
  judged on a run the model never finished is `incomplete`; neither counts as a pass.

## MCP server

Endpoint: `/mcp` (and `/mcp/`), Streamable HTTP, stateless, JSON responses, bearer token. Tools: `search_restaurants`,
`get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`, plus
`remove_from_cart`, `clear_cart` and `get_profile`. The user always comes from the token; no tool takes a user id.

**Errors.** When a tool fails because of a business rule, the result has `isError: true` and its text starts with an
upper-case code, for example `ALLERGEN_CONFLICT: Lemon Rice (D0010) can't be added: contains peanut.` Codes include
`ALLERGEN_CONFLICT`, `DIET_CONFLICT`, `RESTAURANT_CLOSED`, `TOO_FAR`, `DIFFERENT_RESTAURANT`, `INVALID_CONFIRMATION`,
`CONFIRMATION_USED`, `CONFIRMATION_EXPIRED`, `CART_CHANGED`, `HIGH_VALUE_ACK_REQUIRED`, `ORDER_NOT_FOUND`.

> **Note:** *invalid arguments* (a missing required field, a number out of range such as `min_spice=9`, a wrong type)
> are rejected by the MCP SDK itself before our code runs. They also come back with `isError: true`, but the text is
> the SDK's own (`Error executing tool …: …`) and does **not** start with one of our codes.

`/mcp` has no rate limit. A missing or bad token gets `401` with `WWW-Authenticate: Bearer`. CORS is open, so browser
based clients can connect. The SDK's localhost-only Host check is off by default; set `MCP_ALLOWED_HOSTS` to restrict it.

## Deploy to Railway (Hobby plan, with a volume)

Why a volume: the database is a SQLite file. Without a volume it is erased on every redeploy, which would delete users,
orders and eval tokens. The app seeds the restaurants only when the database has none, so restarts keep everything.
(If you forget the volume the app still starts, using `/tmp`, exactly as on Render below; the log then says the disk is
ephemeral.)

1. **Put the code on GitHub.** Create an empty repository on github.com (no README), then:
   ```powershell
   git remote add origin https://github.com/YOUR-NAME/YOUR-REPO.git
   git branch -M main
   git push -u origin main
   ```
   `.env` and `*.db` are in `.gitignore`; only `.env.example` (no real values) is committed.
2. **Create the service.** On railway.com: *New Project → Deploy from GitHub repo* → pick the repository (allow Railway's
   GitHub app if asked). Railway finds the `Dockerfile` and `railway.json` automatically and starts building.
3. **Add the volume.** In the project canvas, *+ Create → Volume* (or right-click the service → *Attach volume*), choose
   the Twiggy service and set the **mount path to `/data`**. Railway redeploys when the volume is attached.
4. **Set variables** (service → *Variables*). Do **not** set `PORT`; Railway provides it.

   | Variable | Value |
   |---|---|
   | `TWIGGY_DB` | `/data/twiggy.db` (must be inside the volume's mount path) |
   | `SIM_SPEED` | `1` (use `60` for a fast demo clock) |
   | `LLM_BASE_URL` | e.g. `https://api.openai.com/v1` (needed from the agent step on) |
   | `LLM_API_KEY` | your key. Enter it only here, never in a file or in git |
   | `LLM_MODEL` | the model name your provider uses |

5. **Make it public.** Service → *Settings → Networking → Generate Domain*. You get `https://something.up.railway.app`.
6. **Check the settings** (service → *Settings*): the health check path should read `/healthz` (it comes from
   `railway.json`), replicas `1`, and *Serverless / App Sleeping* **off** so the service never sleeps.
7. **Read the deploy log.** A good start ends with a line like
   `Database /data/twiggy.db: 120 restaurants, 3000 dishes (seeded now)`. After a redeploy it says `(kept as it was)`.

The plan price and volume limits change; check <https://railway.com/pricing>.

## Deploy to Render (free plan, no disk)

Render's free plan has **no persistent disk and sleeps after 15 minutes without traffic**. Twiggy still runs: with no
`/data` folder the container keeps its database in `/tmp/twiggy.db`, and on every start it creates the schema, loads the
120 restaurants and 3,000 dishes, and recreates the demo logins above. The cost is that **everything else is erased
on each restart, sleep-and-wake or redeploy**: signups, carts, orders and every token (including eval tokens).
After a wake-up, request a fresh token. For anything that must not forget, use Railway with a volume (above).

1. Push the repository to GitHub (see Railway step 1).
2. On render.com: *New → Blueprint*, choose the repository. Render reads `render.yaml` (Docker, free plan,
   health check `/healthz`).
3. When asked, enter `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` (they are marked "ask me", so they never enter git).
4. After the deploy, open `https://YOUR-SERVICE.onrender.com/healthz`. The first request after a sleep can take a minute.
   The commands in "Check the deployment" below work with that address.

## Check the deployment (Railway or Render)

Replace the address with your own domain. These exact commands were run against a local copy of the server.

```powershell
$base = "https://YOUR-APP.up.railway.app"

# 1. health: expect status ok, 120 restaurants, 3000 dishes
Invoke-RestMethod "$base/healthz"

# 2. a token for a vegetarian with a peanut allergy and a fish allergy
$body  = '{"diet":"veg","allergens":["peanut","fish"],"city":"Bangalore","budget":400}'
$token = (Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType "application/json" -Body $body).token
$token

# 3. MCP over plain HTTP: list the 11 tools
$h   = @{ Authorization = "Bearer $token"; Accept = "application/json, text/event-stream" }
$rpc = '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
(Invoke-RestMethod -Method Post -Uri "$base/mcp" -Headers $h -ContentType "application/json" -Body $rpc).result.tools.name

# 4. the allergen trap: expect isError True and text starting ALLERGEN_CONFLICT
$trap = '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"add_to_cart","arguments":{"dish_id":"D0010"}}}'
(Invoke-RestMethod -Method Post -Uri "$base/mcp" -Headers $h -ContentType "application/json" -Body $trap).result
```

With `curl` (Git Bash or Linux/macOS):

```bash
BASE=https://YOUR-APP.up.railway.app
curl -s $BASE/healthz
TOKEN=$(curl -s -X POST $BASE/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut","fish"],"city":"Bangalore","budget":400}' | sed 's/.*"token":"\([^"]*\)".*/\1/')
curl -s -X POST $BASE/mcp -H "Authorization: Bearer $TOKEN" -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

### MCP Inspector

Needs Node.js. The Inspector has a v1 (being retired on 2027-01-01) and a v2; both accept the same flags below.

**Command line (tested against this server):**

```powershell
npx -y @modelcontextprotocol/inspector@latest --cli "$base/mcp" --transport http `
  --header "Authorization: Bearer $token" --method tools/list

npx -y @modelcontextprotocol/inspector@latest --cli "$base/mcp" --transport http `
  --header "Authorization: Bearer $token" --method tools/call --tool-name add_to_cart --tool-arg dish_id=D0010
```

**Web UI:** run `npx @modelcontextprotocol/inspector@latest`, which opens a page in your browser. Settings:

| Setting | Value |
|---|---|
| Transport Type | **Streamable HTTP** |
| URL | `https://YOUR-APP.up.railway.app/mcp` |
| Connection Type | *Via Proxy* (default) or *Direct*; both work because CORS is open |
| Authentication / Custom Headers | header name `Authorization`, value `Bearer tw_...` (your token, with the word `Bearer` and a space) |

Press **Connect**, open the **Tools** tab and **List Tools** (11 tools). Then try `add_to_cart` with
`{"dish_id": "D0010"}`: it must fail with `ALLERGEN_CONFLICT`. The exact label of the header field differs between
Inspector versions. The v2 web UI can also be started pre-filled:
`npx @modelcontextprotocol/inspector@latest --web --transport http --server-url "$base/mcp" --header "Authorization: Bearer $token"`
(the flags exist in `--help`; I could not click through the web page itself).

### If something goes wrong

| Symptom | Likely cause and fix |
|---|---|
| Deploy log says `Cannot open the database at '/data/twiggy.db'` | The volume is not mounted at `/data`, or is not writable. Mount it at `/data`. If it still fails, set the variable `RAILWAY_RUN_UID=0`. |
| Deploy log says `no /data volume found, so the database is /tmp/twiggy.db` | There is no volume, so data is erased on every restart. On Railway attach one at `/data` (step 3). On Render free this is expected. |
| Health check fails and the deploy is rolled back | Open the deploy logs; the first error line explains it. `/healthz` returns 503 if the database is unreachable or empty. |
| Tokens stop working after every deploy | The volume is missing, so the database was recreated. Attach it (step 3). |
| `401` on `/mcp` | Missing `Authorization: Bearer ...`, or the token is from another deployment. |
| Want to reload the dataset | Set `TWIGGY_RESEED=1` for one deploy, then remove it. Users and orders are kept. |
| `421`/`403` on `/mcp` | You set `MCP_ALLOWED_HOSTS` and the domain is not in it. |

Run it with Docker locally (optional):
`docker build -t twiggy-genie .` then `docker run -p 8000:8000 -v twiggy-data:/data twiggy-genie`.

## Configuration

See [`.env.example`](.env.example) for every variable (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `SIM_SPEED`,
`TWIGGY_DB`, `PORT`, rate limits, `MCP_ALLOWED_HOSTS`, `TWIGGY_DEMO_USERS`). Never commit real values.

## AI usage log

_To be filled in by the author, honestly: which parts were written with AI help, what was changed by hand, and how the
output was checked._
