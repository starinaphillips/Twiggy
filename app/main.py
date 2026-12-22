"""FastAPI entry point: seeds the catalog, mounts the REST API, and turns every failure into clear JSON.
Later steps mount the MCP server, the agent and the web app here."""
import logging
import os
import sqlite3
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import api, catalog, chat, config, db, demo, mcp_server
from .errors import TwiggyError, http_status

mcp_gateway = mcp_server.McpGateway()


log = logging.getLogger("uvicorn.error")


def prepare_database() -> tuple[int, int, bool, list[str]]:
    """On every start: make sure the folder and schema exist, seed the catalogue only if it is empty, and
    (re)create the demo logins from the README. Nothing here deletes or overwrites users, carts or orders."""
    try:
        db.ensure_parent_dir()
        conn = db.connect()
        try:
            db.init_db(conn)
            restaurants, dishes, seeded = catalog.seed_if_empty(conn, force=os.environ.get("TWIGGY_RESEED") == "1")
            created = demo.ensure_demo_users(conn) if demo.enabled() else []
            return restaurants, dishes, seeded, created
        finally:
            conn.close()
    except (sqlite3.OperationalError, OSError) as e:
        raise RuntimeError(
            f"Cannot open the database at {config.DB_PATH!r}: {e}. If this is a hosted volume, check the mount "
            "path matches TWIGGY_DB and that the app may write to it (on Railway see README: RAILWAY_RUN_UID=0).") from e


@asynccontextmanager
async def lifespan(app: FastAPI):
    restaurants, dishes, seeded, demo_created = prepare_database()
    log.info("Database %s: %d restaurants, %d dishes (%s); demo logins created: %d", config.DB_PATH, restaurants,
             dishes, "seeded now" if seeded else "kept as it was", len(demo_created))
    # A fresh MCP server per app start (its session manager can only be started once).
    mcp_app = mcp_server.make_inner_app(mcp_server.build_server())
    async with mcp_app.router.lifespan_context(mcp_app):
        mcp_gateway.inner = mcp_app
        try:
            yield
        finally:
            mcp_gateway.inner = None


app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
app.include_router(api.router)
app.include_router(chat.router)
app.add_route("/mcp", mcp_gateway)     # both spellings reach the same endpoint, with no redirect
app.add_route("/mcp/", mcp_gateway)


WEB_DIR = config.ROOT / "web"
app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/healthz")
@app.get("/health")
def healthz():
    """For the hosting platform's health check: 200 only if the database answers right now."""
    try:
        conn = db.connect()
        try:
            restaurants = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
            dishes = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
        finally:
            conn.close()
    except Exception:
        return JSONResponse({"status": "error", "message": "database unavailable"}, status_code=503)
    if restaurants == 0:
        return JSONResponse({"status": "error", "message": "catalogue is empty", "restaurants": 0, "dishes": dishes},
                            status_code=503)
    return {"status": "ok", "restaurants": restaurants, "dishes": dishes}


# ---- errors: always {"error": <code>, "message": <sentence>} ----

@app.exception_handler(TwiggyError)
async def twiggy_error(request: Request, exc: TwiggyError):
    status = http_status(exc.code)
    headers = {}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if exc.retry_after:
        headers["Retry-After"] = str(exc.retry_after)
    return JSONResponse(exc.to_dict(), status_code=status, headers=headers)


@app.exception_handler(RequestValidationError)
async def bad_request(request: Request, exc: RequestValidationError):
    details = [{"field": ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path")),
                "problem": e["msg"]} for e in exc.errors()]
    first = details[0] if details else {"field": "", "problem": "invalid request"}
    where = f"{first['field']}: " if first["field"] else ""
    return JSONResponse({"error": "invalid_request", "message": f"{where}{first['problem']}", "details": details},
                        status_code=422)


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    names = {404: "not_found", 405: "method_not_allowed"}
    return JSONResponse({"error": names.get(exc.status_code, "http_error"), "message": str(exc.detail)},
                        status_code=exc.status_code)
