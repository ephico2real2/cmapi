"""Health, readiness and version: no token needed, nothing sensitive in the body."""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from cmapi import __version__
from cmapi.core.context import AppContext
from cmapi.core.db.repo import JobRepo
from cmapi.core.docs import CORE, DocumentedRouter
from cmapi.core.models import Api, Health
from cmapi.routers import ctx
from pydantic import Field

# Its GETs declare HEAD, as DocumentedRouter's do (core/docs.py, _register): each app that includes a router serves
# its route objects (FastAPI 0.137.0), and main.py's _serve_head_with_get adds HEAD to the app's own routes only (#654).
router = APIRouter(tags=["health"])
version_router = DocumentedRouter("core", prefix="/api/v1", **CORE)

# Under the readiness probe's timeoutSeconds of 3 (#1207): past it, /readyz answers 503 itself, so the kubelet gets an answer.
READY_DEADLINE_SECONDS = 2.5


class Version(Api):
    version: str = Field(description="cmapi version", examples=["0.2.0"])
    commit: str = Field(description="Git commit the image was built from", examples=["72d082b4c1"])
    component: str = Field(description="api, worker or capacity", examples=["api"])


@router.api_route("/healthz", methods=["GET", "HEAD"], summary="Liveness", response_model=Health, include_in_schema=False)
def healthz(c: AppContext = Depends(ctx)) -> dict:
    """Which issuer, audience, repository and clusters this instance is wired to."""
    return _health(c)


@router.api_route("/readyz", methods=["GET", "HEAD"], summary="Readiness", include_in_schema=False)
async def readyz(request: Request, response: Response) -> dict:
    """Ready when the database answers and its schema is at or past the revision this code needs; a cluster
    being down does not make the API unready. During a rolling upgrade an older pod stays ready on a newer schema."""
    # A sync route or Depends(ctx) would queue behind API requests in AnyIO's worker pool.
    # Use asyncio's executor for the blocking database checks (#1207).
    # The deadline ends the wait, not the thread: a stalled database call keeps running until the driver returns.
    try:
        async with asyncio.timeout(READY_DEADLINE_SECONDS):
            db, schema = await asyncio.to_thread(_database_status, ctx(request))
    except TimeoutError:
        db, schema = "TimeoutError", "unavailable"
    ready = db == "ok" and schema == "ok"
    if not ready:
        response.status_code = 503
    return {"status": "ok" if ready else "degraded", "database": db, "schema": schema}


def _database_status(c: AppContext) -> tuple[str, str]:
    db = c.db.ping()
    return db, c.db.schema_status() if db == "ok" else "unavailable"


@version_router.read("/version", summary="Get the running build's version and commit",
                     returns="The version, the commit and the component of the running build.",
                     permission=None, response_model=Version)
async def version() -> dict:
    """The commit the image was built from, so a deployment can be checked against its source."""
    return {"version": __version__, "commit": os.environ.get("CMAPI_GIT_COMMIT", "unknown"),
            "component": os.environ.get("CMAPI_COMPONENT", "api")}


def _health(c: AppContext) -> dict:
    db = c.db.ping()
    due = None
    if db == "ok":
        # The ping uses the probes' pool and this read the API's (#1207): a busy pool is degraded, not a 500.
        try:
            with c.db.session() as s:
                due = JobRepo(s).oldest_due_seconds()
        except SQLAlchemyError as exc:
            db = type(exc).__name__
    return {"status": "ok" if db == "ok" else "degraded", "instance": c.cfg.name, "version": __version__, "issuer": c.issuer,
            "audience": c.audience, "database": db, "git": c.git.repository, "clusters": c.registry.status_map(),
            "oldestDueJobSeconds": due}
