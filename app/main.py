"""FastAPI entry point. In step 1 it only boots, seeds the catalog and answers /health.
Later steps mount the REST API, the MCP server, the agent and the web app here."""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import catalog, db


@asynccontextmanager
async def lifespan(app: FastAPI):
    conn = db.connect()
    db.init_db(conn)
    app.state.catalog_counts = catalog.load_catalog(conn)
    conn.close()
    yield


app = FastAPI(title="Twiggy Genie", lifespan=lifespan)


@app.get("/health")
def health():
    restaurants, dishes = app.state.catalog_counts
    return {"status": "ok", "restaurants": restaurants, "dishes": dishes}
