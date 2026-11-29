"""Securities account identity verification: API entry point.

Keep the ASGI entry point importable as `app.main:app` from q1_api/.

This module creates the FastAPI application, runs the startup steps, attaches
the endpoint groups from routers/, and turns our exceptions into HTTP status
codes. uvicorn (the web server) imports `app` from here:
    uvicorn app.main:app --app-dir q1_api
"""
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import db, repository
from .config import Settings, load_settings
from .csv_import import parse_applications
from .ocr import OcrProcessor
from .repository import NotFound
from .routers import batches, cases, exports
from .state_machine import InvalidTransition

# Log format shared by every module, for example:
#   2026-11-28 11:10:47,123 INFO app.ocr ocr batch=2 run started: 43 pending cases
logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)  # app.http_retry logs each failed attempt instead
log = logging.getLogger(__name__)


def seed_if_empty(settings: Settings) -> None:
    """Import SEED_CSV_PATH as the first batch, only when the database has no batches yet.

    Docker sets SEED_CSV_PATH so a fresh stack already has data to look at.
    The "no batches yet" check means restarting never imports the file a second time.
    """
    if not settings.seed_csv_path:
        return
    conn = db.connect(settings.database_path)
    try:
        if conn.execute("SELECT 1 FROM batches LIMIT 1").fetchone():
            return
        path = Path(settings.seed_csv_path)
        result = parse_applications(path.read_bytes())
        batch_id = repository.create_batch(conn, path.name, result)
        log.info("seeded batch=%d from %s: %d accepted, %d rejected",
                 batch_id, path, len(result.accepted), len(result.rejected))
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup work. Code before `yield` runs once when the server starts;
    code after it (none here) would run at shutdown."""
    settings = load_settings()
    db.init_db(settings.database_path)
    seed_if_empty(settings)
    # app.state is a place to keep objects that every request can reach
    # through request.app.state.
    app.state.settings = settings
    app.state.ocr = OcrProcessor(settings)
    app.state.http_transport = None  # httpx default; tests substitute httpx.MockTransport
    yield


app = FastAPI(title="Securities Account Identity Verification", lifespan=lifespan)
# Each router is a group of endpoints defined in its own file.
app.include_router(batches.router)  # /api/batches...
app.include_router(cases.router)  # /api/cases...
app.include_router(exports.router)  # /api/batches/{id}/export and /api/exports...


# Exception handlers: when an endpoint raises one of these exceptions anywhere
# (even deep inside repository.py), FastAPI calls the matching function to build
# the response. Endpoints therefore never need try/except for these cases.
@app.exception_handler(NotFound)
def not_found(request: Request, exc: NotFound):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(InvalidTransition)
def invalid_transition(request: Request, exc: InvalidTransition):
    # 409 Conflict: the request is well formed, but conflicts with the case's current status.
    return JSONResponse(
        status_code=409,
        content={"detail": exc.reason, "current_status": exc.current.value, "action": exc.action.value},
    )


@app.get("/api/health")
def health():
    """Liveness: the process is up and serving requests."""
    return {"status": "ok"}


@app.get("/api/ready", responses={503: {"description": "The database is not reachable"}})
def ready(request: Request):
    """Readiness: the database answers a query. Compose and nginx wait for this."""
    # Liveness vs readiness: a process can be alive (health OK) but unable to do
    # useful work, for example when its database volume is missing. Only "ready"
    # means traffic should be sent to it.
    error = db.readiness_error(request.app.state.settings.database_path)
    if error:
        return JSONResponse(status_code=503, content={"status": "not ready", "detail": f"database: {error}"})
    return {"status": "ready"}
