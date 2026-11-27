"""Securities account identity verification: API entry point.

Keep the ASGI entry point importable as `app.main:app` from q1_api/.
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

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)  # app.http_retry logs each failed attempt instead
log = logging.getLogger(__name__)


def seed_if_empty(settings: Settings) -> None:
    """Import SEED_CSV_PATH as the first batch, only when the database has no batches yet."""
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
    settings = load_settings()
    db.init_db(settings.database_path)
    seed_if_empty(settings)
    app.state.settings = settings
    app.state.ocr = OcrProcessor(settings)
    app.state.http_transport = None  # httpx default; tests substitute httpx.MockTransport
    yield


app = FastAPI(title="Securities Account Identity Verification", lifespan=lifespan)
app.include_router(batches.router)
app.include_router(cases.router)
app.include_router(exports.router)


@app.exception_handler(NotFound)
def not_found(request: Request, exc: NotFound):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(InvalidTransition)
def invalid_transition(request: Request, exc: InvalidTransition):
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
    error = db.readiness_error(request.app.state.settings.database_path)
    if error:
        return JSONResponse(status_code=503, content={"status": "not ready", "detail": f"database: {error}"})
    return {"status": "ready"}
