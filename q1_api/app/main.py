"""Securities account identity verification: API entry point.

Keep the ASGI entry point importable as `app.main:app` from q1_api/.
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .config import load_settings
from .db import init_db
from .repository import NotFound
from .routers import batches, cases
from .state_machine import InvalidTransition


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    init_db(settings.database_path)
    app.state.settings = settings
    yield


app = FastAPI(title="Securities Account Identity Verification", lifespan=lifespan)
app.include_router(batches.router)
app.include_router(cases.router)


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
    return {"status": "ok"}
