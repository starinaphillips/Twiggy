"""FastAPI entry point: seeds the catalog, mounts the REST API, and turns every failure into clear JSON.
Later steps mount the MCP server, the agent and the web app here."""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import api, catalog, db
from .errors import TwiggyError, http_status


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = db.connect()
    db.init_db(conn)
    app.state.catalog_counts = catalog.load_catalog(conn)
    conn.close()
    yield


app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
app.include_router(api.router)


@app.get("/health")
def health():
    restaurants, dishes = app.state.catalog_counts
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
