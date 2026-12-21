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

Open <http://localhost:8000/healthz>. On the first start the database (`./twiggy.db`) is created and filled with the
120 restaurants and 3,000 dishes from `data/raw/`.

Tests:

```powershell
.\.venv\Scripts\python.exe -m pytest                       # about 40 seconds
.\.venv\Scripts\python.exe -m pytest -m "slow or not slow" # also the big 45-profile allergen/diet sweep (~2 minutes)
```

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

### Check the deployment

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
| Health check fails and the deploy is rolled back | Open the deploy logs; the first error line explains it. `/healthz` returns 503 if the database is unreachable or empty. |
| Tokens stop working after every deploy | The volume is missing, so the database was recreated. Attach it (step 3). |
| `401` on `/mcp` | Missing `Authorization: Bearer ...`, or the token is from another deployment. |
| Want to reload the dataset | Set `TWIGGY_RESEED=1` for one deploy, then remove it. Users and orders are kept. |
| `421`/`403` on `/mcp` | You set `MCP_ALLOWED_HOSTS` and the domain is not in it. |

Run it with Docker locally (optional):
`docker build -t twiggy-genie .` then `docker run -p 8000:8000 -v twiggy-data:/data twiggy-genie`.

## Configuration

See [`.env.example`](.env.example) for every variable (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `SIM_SPEED`,
`TWIGGY_DB`, `PORT`, rate limits, `MCP_ALLOWED_HOSTS`). Never commit real values.

## AI usage log

_To be filled in by the author, honestly: which parts were written with AI help, what was changed by hand, and how the
output was checked._
