"""The API: app factory (docs/02, main.py). Loads the instance, builds the adapters, mounts the
documented routers, refuses to start with an undocumented route, serves /docs, /redoc and the spec."""
from __future__ import annotations

import asyncio
import gc
import html
import json
import os
import threading
import traceback
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import unquote_to_bytes

import yaml
from fastapi import Depends, FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect
from starlette.routing import Match
from starlette.staticfiles import PathLike
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from cmapi import __version__
from cmapi.core.auth import caller_dependency, oauth2_scheme, unauthenticated_headers
from cmapi.core.bodylimit import RequestBodyLimitMiddleware
from cmapi.core.config import InstanceConfig
from cmapi.core.context import AppContext, build_context
from cmapi.core.db.repo import RequestRepo
from cmapi.core.identity.owners import check_at_start
from cmapi.core.changelog import changelog_html
from cmapi.core.cors import EXPOSED_HEADERS, MAX_AGE, REQUEST_HEADERS, OriginVaryCORSMiddleware, allowed_methods, allowed_origins
from cmapi.core.docs import PROBLEMS, URL_VARIABLE, InstanceFacts, api_routes, build_openapi, check_documented, plugin_routers
from cmapi.core.errors import Problem, type_base
from cmapi.core.etag import etag_of, not_modified
from cmapi.core.http_settings import too_large
from cmapi.core.component_samples import Sampler
from cmapi.core.kpi import cgroup_figures, register_collectors
from cmapi.core.loadshed import LoadSheddingMiddleware
from cmapi.core.models import NUL_REFUSED, SURROGATE_CODE
from cmapi.core.problem_docs import problem_html, problems_index_html
from cmapi.core.observability import api_metrics, configure_logging, instrument, log
from cmapi.core.pipeline import UNOWNED_DETAIL
from cmapi.core.reload import start_watch
from cmapi.core.tiers import TierError
from cmapi.routers import EXAMPLE_CLUSTER, admin, health, me, operations, rate_limit, requests, webhooks
from cmapi.settings import Settings, settings

STATIC = Path(os.environ.get("CMAPI_STATIC_DIR", "/opt/app-root/static"))
# The errors that a 422 validation-failed names, at most (#683). pydantic reports one for each item it refuses, so before the
# limit a 769 KB body of unknown members was answered with 5.5 MB; the request body limit bounds the work, this the answer.
# The same number as the places of one surrogate refusal (core/models.py MAX_PLACES, #353).
MAX_VALIDATION_ERRORS = 20


class ConditionalStaticFiles(StaticFiles):
    """The Swagger UI and ReDoc files, with the preconditions of every other read of cmapi (core/etag.py, not_modified):
    RFC 9110 section 13.2.2's order, If-Match and If-Unmodified-Since (412) before If-None-Match and If-Modified-Since
    (304). Starlette 0.41.3's is_not_modified reads only the last two, so a stale If-Match answered 304 or 200 (#604),
    If-Unmodified-Since was never read (#619), and If-Modified-Since beside If-None-Match or as a list of dates answered
    304 (#620).

    StaticFiles calls is_not_modified for an existing file only, from file_response, so a missing one stays 404 whatever
    the preconditions (section 13.2.1). The 412 that not_modified raises is the RFC 9457 problem of create_app's handler.

    Each file is sent whole, with 200 or 304 (#649). RFC 9110, section 14.2: "A server MAY ignore the Range header field."
    The browser fetches each bundle whole. Starlette 1.10.0's range code answers a unit other than bytes with a plain-text
    400, where section 14.2 says "An origin server MUST ignore a Range header field that contains a range unit it does not
    understand"; it applies Range to HEAD, where "GET is the only method for which range handling is defined"; and it answers
    a malformed or unsatisfiable Range in plain text, not as an RFC 9457 problem. Ignoring Range removes all three, and any
    later defect of that code, from a path that needs no token."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Starlette reads Range from the scope it is given; the copy leaves the request's own scope as it was received.
        scope = {**scope, "headers": [(k, v) for k, v in scope["headers"] if k.lower() != b"range"]}
        await super().__call__(scope, receive, send)

    def file_response(self, full_path: PathLike, stat_result: os.stat_result, scope: Scope,
                      status_code: int = 200) -> Response:
        """FileResponse says `Accept-Ranges: bytes`. Section 14.3: "A server that does not support any kind of range request
        for the target resource MAY send Accept-Ranges: none to advise the client not to attempt a range request". The 304
        says it too: a cache updates a stored 200 with each field of the 304 (RFC 9111, section 3.2), and a bundle keeps its
        ETag from image to image (the npm tarball fixes its mtime), so a 200 stored before #649 said `bytes`."""
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["accept-ranges"] = "none"
        return response

    def is_not_modified(self, response_headers: Headers, request_headers: Headers) -> bool:
        return not_modified(request_headers, response_headers["etag"], response_headers.get("last-modified"))


class UnhandledToProblemMiddleware:
    """An exception that no handler takes becomes the problem internal-error (#216).

    Starlette's own 500 is sent outside each middleware, so it has no CORS header and no X-Request-Id. The answer here has no
    text of the exception; the log line `unhandled` has it, with the request ID that the answer carries. A plain ASGI
    middleware, not BaseHTTPMiddleware: that one runs the application in a task group, where a cancelled request or a client
    that went away turns into RuntimeError("No response returned.") and would be logged as a failure of the service (review
    finding F3). A cancellation goes on unchanged, a client that went away gets no answer, and an answer that has started
    is never replaced.
    """

    def __init__(self, app: ASGIApp, problem_response: Any):
        self.app = app
        self.problem_response = problem_response

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False
        disconnected = False

        async def receive_checked() -> Message:
            nonlocal disconnected
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnected = True
            return message

        async def send_checked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            try:
                await send(message)
            except OSError as exc:
                # ASGI servers signal a closed connection through send() this way.
                raise ClientDisconnect() from exc

        try:
            await self.app(scope, receive_checked, send_checked)
        except asyncio.CancelledError:
            raise
        except ClientDisconnect:
            return
        except Exception as exc:
            if disconnected:
                return
            request = Request(scope)
            # error_type: the exception's class as a field to filter on; `exception` holds the traceback (#648). Starlette
            # 0.41.3 wrapped a failure inside a StreamingResponse in a one-member ExceptionGroup (responses.py:252, an
            # anyio task group); 1.10.0 raises the failure itself (responses.py:278, create_collapsing_task_group,
            # _utils.py:101-112). A one-member group that the application raises is still named by its member here.
            cause: BaseException = exc
            while isinstance(cause, BaseExceptionGroup) and len(cause.exceptions) == 1:
                cause = cause.exceptions[0]
            log.exception("unhandled", method=request.method, route=getattr(scope.get("route"), "path_format", "unmatched"),
                          error_type=type(cause).__name__)
            if started:
                raise  # A stream/background failure cannot replace a status already sent.
            response = self.problem_response(Problem(500, "internal-error", PROBLEMS["internal-error"][1]))
            await response(scope, receive, send)


class RefuseNulMiddleware:
    """A path or a query that holds U+0000 (%00) is 422 validation-failed, before routing (#653).

    PostgreSQL stores no NUL, so before this a NUL in a request ID or a filter answered 500, and so did one in the path
    of a static file on Starlette 0.41.3, whose os.stat refused it (1.10.0 answers 404, staticfiles.py:132-134). A
    header cannot hold one: uvicorn's parsers, h11 and httptools, answer 400. A JSON
    body is checked by its model, core/models.py RequestBody."""

    def __init__(self, app: ASGIApp, problem_response: Any):
        self.app = app
        self.problem_response = problem_response

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and ("\x00" in scope["path"] or b"\x00" in unquote_to_bytes(scope["query_string"])):
            response = self.problem_response(Problem.unprocessable("validation-failed", NUL_REFUSED))
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def check_client_owners(ctx: AppContext) -> None:
    """The start's warnings about identity.clientOwners (#789): the service clients it knows of without an entry, and each
    username the directory does not know (core/identity/owners.py, check_at_start). A database that cannot be read leaves
    the clients that filed before out of the warning, and the start goes on."""
    known = set(ctx.cfg.approvals.requester_clients())
    try:
        with ctx.db.session() as s:
            known |= set(RequestRepo(s).clients_that_filed_for_others())
    except SQLAlchemyError as exc:
        log.warning("client_owners_unchecked", error=f"{type(exc).__name__}: {str(exc)[:200]}")
    found = check_at_start(ctx.cfg.client_owners, ctx.directory, known)
    if found.unowned:
        log.warning("client_without_owners", client_ids=found.unowned, detail=UNOWNED_DETAIL)
    for unknown in found.unknown:
        log.error("client_owner_unknown", client_id=unknown.client_id, username=unknown.username, directory=unknown.directory)
    if found.unchecked:
        log.warning("client_owners_unchecked", error=found.unchecked)


def instance_facts(cfg: InstanceConfig, cluster_environments: Mapping[str, str] | None = None) -> InstanceFacts:
    """The create example's target and the expiry rules of the API document (#479). cluster_environments: the writable
    clusters of clusters.yaml. The target is CRC when it is one of them, else the first of them, with its environment,
    so "Try it out" names a cluster that takes it; with none, CRC and the first served environment."""
    served = tuple(cfg.raw_instance["instance"]["allowedEnvironments"])
    clusters = cluster_environments or {}
    cluster = EXAMPLE_CLUSTER if EXAMPLE_CLUSTER in clusters else next(iter(clusters), EXAMPLE_CLUSTER)
    return InstanceFacts(cfg.name, cluster, clusters.get(cluster, served[0]), served, cfg.expiration)


def api_app(cfg: InstanceConfig, issuer: str, lifespan: Any = None,
            cluster_environments: Mapping[str, str] | None = None) -> tuple[FastAPI, Any]:
    """The routes of an instance and its API document, from its configuration alone (#337): (app, the sign-in dependency).

    create_app adds what serving needs (middleware, error handlers, the docs pages, the context). `cmapi-tools openapi
    render` calls this alone, with no database, identity provider, cluster, Git host or Kyverno, so the document that CI
    reports on is built by the code that serves it."""
    authed = caller_dependency(oauth2_scheme(issuer))
    limited = rate_limit(authed)
    # FastAPI's own /openapi.json is off: the route below serves the document with an ETag, and behind sign-in when docs.public is false.
    app = FastAPI(title=f"cmapi ({cfg.name})", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url=None,
                  description=f"The {cfg.name} instance serves {sorted(cfg.allowed_environments)}. "
                              "Every write is approved in cmapi, then becomes a bot pull request to cluster-configs.",
                  swagger_ui_init_oauth={"clientId": "cmapi-docs", "usePkceWithAuthorizationCodeGrant": True,
                                         "scopes": "openid"})
    app.include_router(health.router)
    app.include_router(health.version_router)
    # The Git host's webhook takes no token: its HMAC signature is its authentication (routers/webhooks.py, #783).
    app.include_router(webhooks.router)
    # The core routers always, then the router of each plugin that plugins.yaml enables (core/plugins.py).
    authed_routers = (me.router, requests.router, operations.router, admin.router, *cfg.plugins.routers())
    # Each route that takes a token takes one from its caller's bucket, after the sign-in (routers/__init__.py, rate_limit;
    # #689). The routes with no token (the version, health, the problem pages, the docs) have no caller to count.
    for r in authed_routers:
        app.include_router(r, dependencies=[Depends(authed), Depends(limited)])
    check_documented(app)
    _add_servers(app, cfg)
    plugins = plugin_routers((health.version_router, webhooks.router, *authed_routers))
    app.state.plugins = plugins
    public_url = cfg.raw_instance["instance"].get("publicUrl") or URL_VARIABLE
    problem_base = type_base(cfg.raw_instance["instance"])

    schema_lock = threading.Lock()
    expiration_hash = None

    def openapi() -> dict[str, Any]:
        nonlocal expiration_hash
        with schema_lock:
            context = getattr(app.state, "ctx", None)
            current = context.cfg if context else cfg
            version = current.hashes.get("expiration.yaml")
            if app.openapi_schema is None or version != expiration_hash:
                app.openapi_schema = build_openapi(app, plugins, public_url, problem_base, current.metadata,
                                                   instance_facts(current, cluster_environments))
                expiration_hash = version
            return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
    return app, authed


def openapi_document(cfg: InstanceConfig, cluster_environments: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The OpenAPI document that an instance with this configuration serves at /openapi.json (#337). cluster_environments:
    {cluster ID: environment} of its clusters.yaml, as the served document reads them."""
    return api_app(cfg, cfg.raw_instance["instance"]["auth"]["issuer"], cluster_environments=cluster_environments)[0].openapi()


def release_frames(exc: BaseException) -> None:
    """Free now what a refusal of FastAPI keeps of its request: the request's body and its decoded document.

    FastAPI raises a body's refusal from a frame that holds it (FastAPI 0.162.2 routing.py:476-499, `validation_error` and
    `http_error`), so the exception, its traceback and that frame's body form a cycle, which only the garbage collector
    frees. With its first threshold at CMAPI_GC_YOUNG_THRESHOLD (#1126) that is hundreds of requests later: 800 requests of
    1 MB that JSON could not read, with no token, held 1.5 GB (docs/reviews/2026-12-18-issue-1126, review F2). Clearing the
    finished frames of the traceback breaks the cycle; the frame still running is left as it is (traceback.clear_frames)."""
    traceback.clear_frames(exc.__traceback__)


def create_app(s: Settings | None = None, ctx: AppContext | None = None) -> FastAPI:
    s = s or settings()
    configure_logging(s.log_level)
    ctx = ctx or build_context(s)
    issuer = ctx.issuer

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        register_collectors(ctx.registry, ctx.pipeline.reserved)
        log.info("startup", instance=ctx.cfg.name, issuer=issuer, audience=ctx.audience, version=__version__,
                 commit=os.environ.get("CMAPI_GIT_COMMIT", "unknown"), clusters=ctx.registry.status_map(),
                 plugins=list(ctx.cfg.plugins.enabled), plugins_file=ctx.cfg.plugins.configured)
        check_client_owners(ctx)
        sampler = Sampler(ctx.db, s.component, cgroup_figures, s.component_sample_seconds) \
            if s.component_sample_seconds > 0 else None
        if sampler is not None:
            sampler.start()
        # The watch of the config files (core/reload.py): this process reloads the rules when its mounted files change.
        watch_stop = threading.Event()
        if ctx.reloader is not None and s.config_watch:
            start_watch(ctx.reloader, watch_stop)
        try:
            with api_metrics(s.metrics_port, ctx.cfg.name, s.component):
                yield
        finally:
            if sampler is not None:
                sampler.stop()
            watch_stop.set()
            ctx.shutdown()

    docs_cfg = (ctx.cfg.raw_instance["instance"].get("docs") or {})
    docs_enabled = docs_cfg.get("enabled", True)
    app, authed = api_app(ctx.cfg, issuer, lifespan,
                          {cid: p.environment for cid, p in ctx.registry.policies.items() if p.writes})
    app.state.ctx = ctx
    app.state.auth = ctx.auth
    problem_base = type_base(ctx.cfg.raw_instance["instance"])

    def problem_response(p: Problem, headers: dict[str, str] | None = None) -> Response:
        # A problem that says when to try again says it in Retry-After too (RFC 9110, section 10.2.3): the 429
        # rate-limited (RFC 6585, section 4) and the 503s with retryAfter, as docs/02 says (#689, #694).
        retry_after = p.extra.get("retryAfter")
        if isinstance(retry_after, int) and not isinstance(retry_after, bool):
            headers = {**(headers or {}), "Retry-After": str(retry_after)}
        return JSONResponse(p.body(problem_base), status_code=p.status, media_type="application/problem+json", headers=headers)

    # The innermost, so nothing reads the body before it counts, and a refusal is answered by it before
    # UnhandledToProblemMiddleware could call it a failure; its answer still gets the request ID and CORS (#683).
    app.add_middleware(RequestBodyLimitMiddleware, problem_response=problem_response,
                       max_bytes=ctx.cfg.max_request_body_bytes)
    app.add_middleware(UnhandledToProblemMiddleware, problem_response=problem_response)
    app.add_middleware(RefuseNulMiddleware, problem_response=problem_response)
    # Outside the three above, so a request refused for load costs nothing more; inside the request ID, the access log and
    # CORS (instrument and the CORS middleware, added below), so its 503 has them as every other answer has (#1126).
    app.add_middleware(LoadSheddingMiddleware, problem_response=problem_response, limit=s.max_concurrent_requests)

    instrument(app)
    # A value of cors.allowedOrigins that is not an origin stops the start here. The CORS middleware is added at the end, when
    # every route is in place, so that it allows the methods that they answer (#970).
    origins = allowed_origins(ctx.cfg.raw_instance["instance"])
    app.state.cors_origins = origins

    def validation_failed(errors: list[dict[str, Any]]) -> Problem:
        return Problem(422, "validation-failed",
                       "The request is not valid: " + "; ".join(f"{e['field']}: {e['message']}" for e in errors)[:400], errors)

    @app.exception_handler(Problem)
    async def problem_handler(_: Request, exc: Problem) -> Response:
        return problem_response(exc, dict(unauthenticated_headers(exc)))

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(_: Request, exc: RequestValidationError) -> Response:
        # FastAPI's own refusal of a parameter or a body, as the same RFC 9457 problem as every other refusal. The input value is
        # left out: it can hold what the caller did not mean to send back, and the field names it. A string_surrogate error of
        # RequestBody stands for each place its context names, below its own location (#353), so each field is named.
        # The first MAX_VALIDATION_ERRORS errors, in pydantic's order (#683).
        errors = []
        for e in exc.errors():
            loc = tuple(e.get("loc", ()))
            places = e["ctx"]["places"] if e.get("type") == SURROGATE_CODE else [((), e.get("msg", ""))]
            errors += [{"field": ".".join(str(part) for part in (*loc, *place)), "message": message, "code": e.get("type", "")}
                       for place, message in places]
            if len(errors) >= MAX_VALIDATION_ERRORS:
                break
        release_frames(exc)
        return problem_response(validation_failed(errors[:MAX_VALIDATION_ERRORS]))

    @app.exception_handler(413)
    async def content_too_large(_: Request, exc: HTTPException) -> Response:
        """Content over the limit, read by the application (core/bodylimit.py, ContentTooLarge, #683); the middleware drops
        this answer and sends the same 413 itself. Looked up before framework_refusal (_exception_handler.py:46-50)."""
        return problem_response(too_large(ctx.cfg.max_request_body_bytes))

    @app.exception_handler(TierError)
    async def tier_error_handler(_: Request, exc: TierError) -> Response:
        return problem_response(Problem.policy_violation(exc.detail, [{"code": exc.code, **exc.data}]))

    # No handler for ValueError (#648). The one before answered each ValueError that escaped a route as 422 validation-failed
    # with its text, so a codec error of the Git layer blamed the caller and showed an implementation message (RFC 9457,
    # sections 3.1.4 and 5). A refusal that means the request is not valid is a Problem raised where it is decided
    # (tiers.requested_qty, the username check of Pipeline._plan_namespace); a request model's ValueError reaches
    # request_validation_handler as RequestValidationError; TierError keeps its own handler, which Starlette finds first in
    # the class's MRO. Any other ValueError is the service's fault: UnhandledToProblemMiddleware answers 500 internal-error.

    # The 404 and 405 that no route makes (#644): Starlette's router (Starlette 1.10.0 routing.py:639, no route matches
    # the path; :284, a route matches it with another method; FastAPI 0.162.2 routing.py:1316-1321 for a route of an
    # included router) and StaticFiles under /static (staticfiles.py:120, :129, :134, :158) raise HTTPException, and
    # FastAPI's default handler answered {"detail": ...} as application/json. Starlette looks a status handler up before
    # the class handler (_exception_handler.py:46-50, in 0.41.3 and 1.10.0), so these two take every HTTPException of
    # their status and no other; a Problem is not an HTTPException and keeps problem_handler. Each is a problem type of
    # the registry, as every other refusal is (docs/02, "Problem type URIs"), so its type resolves to /problems/<code>.
    @app.exception_handler(404)
    async def not_found(_: Request, exc: HTTPException) -> Response:
        return problem_response(Problem(404, "not-found", PROBLEMS["not-found"][1]), dict(exc.headers or {}))

    @app.exception_handler(405)
    async def method_not_allowed(request: Request, exc: HTTPException) -> Response:
        """RFC 9110, section 15.5.6: a 405's Allow lists "the target resource's currently supported methods". The router
        names the methods of the first route that matches the path only (Starlette 0.41.3, routing.py:737 and :281;
        FastAPI 0.162.2, routing.py:1316-1321), and cmapi gives each method of a path its own route, so PUT on a namespace
        said "GET, HEAD" without PATCH and DELETE. StaticFiles serves GET and HEAD (Starlette 0.41.3 sent no Allow,
        staticfiles.py:113; 1.10.0 sends "GET, HEAD", staticfiles.py:120)."""
        headers = dict(exc.headers or {})
        allow = None
        if isinstance(request.scope.get("endpoint"), StaticFiles):
            allow = "GET, HEAD"
        else:
            methods = {m for r in api_routes(app) if r.matches(request.scope)[0] == Match.PARTIAL for m in r.methods}
            if methods:
                allow = ", ".join(sorted(methods))
        if allow:   # one Allow field: Starlette's, whatever its case, gives way to the whole list
            headers = {k: v for k, v in headers.items() if k.lower() != "allow"} | {"Allow": allow}
        return problem_response(Problem(405, "method-not-allowed", PROBLEMS["method-not-allowed"][1]), headers)

    @app.exception_handler(HTTPException)
    async def framework_refusal(request: Request, exc: HTTPException) -> Response:
        """Every other HTTPException, which only FastAPI and Starlette raise: cmapi's own refusals are Problems (#646).

        FastAPI raises its 400 "There was an error parsing the body" from whatever reading the body raised
        (FastAPI 0.162.2 routing.py:495-499), so the cause says what happened:
        - ClientDisconnect: the client went away while it sent the body. No answer is sent: UnhandledToProblemMiddleware
          ends the request, as for every other disconnect.
        - ValueError or RecursionError: the JSON decoder could not read the bytes (not Unicode text, nested deeper than it
          goes, an integer longer than 4300 digits). Only the decoder raises these there: a Form body needs
          python-multipart, which cmapi does not install, and FastAPI refuses such a route at startup. It is the 422
          validation-failed with json_invalid that a body JSON cannot parse gets (#164), so a client gets one answer
          for a body that is not JSON.
        A 400 with no cause is one that the framework chose (Starlette's form parser, Starlette 1.10.0 requests.py:297 and
        :311): a client error, bad-request, with the framework's detail. Any other cause, and any other status, is the
        service's fault: StaticFiles' 401 (staticfiles.py:125) is a file of the image that the process cannot read, which
        no credential changes. It is internal-error, with the status and the cause in the log line. An HTTPException below
        400 is no refusal and keeps FastAPI's answer."""
        if exc.status_code < 400:
            return await http_exception_handler(request, exc)
        cause = exc.__cause__
        if exc.status_code == 400:
            if isinstance(cause, ClientDisconnect):
                raise cause
            if isinstance(cause, (ValueError, RecursionError)):
                release_frames(exc)
                return problem_response(validation_failed([{"field": "body", "message": "the body cannot be read as JSON",
                                                            "code": "json_invalid"}]))
            if cause is None:
                return problem_response(Problem(400, "bad-request", str(exc.detail)[:300]), dict(exc.headers or {}))
        log.error("framework_refusal", method=request.method, status=exc.status_code, detail=str(exc.detail)[:200],
                  cause=type(cause).__name__ if cause else None,
                  route=getattr(request.scope.get("route"), "path_format", "unmatched"))
        return problem_response(Problem(500, "internal-error", PROBLEMS["internal-error"][1]))

    _add_problem_pages(app, ctx, problem_base)
    if docs_enabled:
        _add_docs(app, ctx, docs_cfg, authed, problem_response)
    _serve_head_with_get(app)
    # CORS is added after the request middleware, so it is the outer one: each answer that the application makes has the
    # headers, a problem and a rate limit refusal too. Without them a browser hides the status and the body from the portal.
    # It is added after every route and its HEAD too, so its methods are exactly the ones that the routes answer (#970).
    if origins:
        app.add_middleware(OriginVaryCORSMiddleware, allow_origins=origins, allow_methods=allowed_methods(app),
                           allow_headers=REQUEST_HEADERS, expose_headers=EXPOSED_HEADERS, allow_credentials=False,
                           max_age=MAX_AGE)
    return app


def _serve_head_with_get(app: FastAPI) -> None:
    """HEAD on every GET route of the app (#605). Called last in create_app, when every route is added.

    RFC 9110 section 9.1: "All general-purpose servers MUST support the methods GET and HEAD", and 9.3.2: "The HEAD method
    is identical to GET except that the server MUST NOT send content in the response". Starlette's Route adds HEAD to a GET
    (Starlette 1.10.0 routing.py:244-247); FastAPI's APIRoute takes only the methods it is given (FastAPI 0.162.2
    routing.py:1074), so each GET answered HEAD with 405. HEAD joins the methods of the GET's own route, as in Starlette:
    one route answers both, with the same dependencies (the sign-in, the permission), the same preconditions and headers,
    and no side effect that the GET does not have, and a 405 lists HEAD in Allow. uvicorn sends no content for a HEAD
    (h11_impl.py and httptools_impl.py drop the body). build_openapi documents each GET only (core/docs.py, _without_head).

    Here HEAD goes on the app's own routes (the docs pages, the document, the problem pages), which create_app makes for
    each app. An included router's GET declares HEAD where it is made (core/docs.py, DocumentedRouter._register;
    routers/health.py): since FastAPI 0.137.0 include_router no longer copies a router's routes, so each app of the process
    serves the same route objects. HEAD added to them here was already there for each app after the first, so the service
    suite, which builds many apps in one process, did not test the first app's case, which is production's (#654 review)."""
    for route in app.routes:
        if isinstance(route, APIRoute) and "GET" in route.methods:
            route.methods.add("HEAD")


def _add_problem_pages(app: FastAPI, ctx: AppContext, problem_base: str) -> None:
    """/problems and /problems/{code}: what the `type` of a problem resolves to (RFC 9457, section 4; #182).

    Public always, also with docs.public false or docs.enabled false: a caller with no token gets the problem unauthenticated,
    and its type must resolve for that caller. The pages hold the registry of core/docs.py and nothing of the instance's data.
    """
    @app.get("/problems", include_in_schema=False)
    def problems_index() -> Response:
        return HTMLResponse(problems_index_html(problem_base, ctx.cfg.name))

    @app.get("/problems/{code}", include_in_schema=False)
    def problem_page(code: str) -> Response:
        if code not in PROBLEMS:
            raise Problem(404, "object-not-found", "No such problem type. /problems lists each one")
        return HTMLResponse(problem_html(code, problem_base, ctx.cfg.name))


def _add_docs(app: FastAPI, ctx: AppContext, docs_cfg: dict[str, Any], authed: Any, problem_response: Any) -> None:
    """/docs, /redoc, /openapi.json, /openapi.yaml and /docs/changelog (docs/01, "API documentation"), with the files of the
    two pages: /docs/redoc-start.js and /docs/swagger.css.

    Public unless instance.yaml says docs.public: false; then each of the seven needs a valid bearer token and answers
    401 with WWW-Authenticate without one, and takes a token from the caller's read bucket as every route that takes a
    token does (#689; #695 review): /openapi.json is 877 KB. Swagger UI and ReDoc come from the image's bundles only, never a CDN: without
    the bundles the two pages answer 503 and name the command that fetches them (cmapi-tools docs-assets).
    """
    guard = [] if docs_cfg.get("public", True) else [Depends(authed), Depends(rate_limit(authed))]
    swagger_dir, redoc_dir = STATIC / "swagger-ui", STATIC / "redoc"
    if swagger_dir.exists():
        app.mount("/static/swagger", ConditionalStaticFiles(directory=str(swagger_dir)), name="swagger")
    if redoc_dir.exists():
        app.mount("/static/redoc", ConditionalStaticFiles(directory=str(redoc_dir)), name="redoc")
    documents: dict[str, tuple[dict, bytes, str]] = {}
    document_lock = threading.Lock()

    def document(kind: str) -> tuple[bytes, str]:
        """The document's bytes and its strong ETag (RFC 9110, 8.8.3): a hash of exactly the bytes served."""
        with document_lock:
            spec = app.openapi()
            previous = documents.get(kind)
            if previous is None or previous[0] is not spec:
                body = (json.dumps(spec, separators=(",", ":")) if kind == "json" else yaml.safe_dump(spec, sort_keys=False)).encode()
                documents[kind] = (spec, body, etag_of(body))
            _, body, etag = documents[kind]
            return body, etag

    def serve(kind: str, media_type: str, request: Request) -> Response:
        body, etag = document(kind)
        headers = {"ETag": etag, "Cache-Control": "no-cache"}
        if not_modified(request.headers, etag):
            return Response(status_code=304, headers=headers)
        return Response(body, media_type=media_type, headers=headers)

    @app.get("/openapi.json", include_in_schema=False, dependencies=guard)
    def openapi_json(request: Request) -> Response:
        return serve("json", "application/json", request)

    @app.get("/openapi.yaml", include_in_schema=False, dependencies=guard)
    def openapi_yaml(request: Request) -> Response:
        return serve("yaml", "application/yaml", request)

    def missing(what: str) -> Response:
        p = Problem(503, "docs-assets-missing", f"The {what} bundle is not in {STATIC}. The image holds it; in a source checkout, "
                                                 "run `cmapi-tools docs-assets` once, which fetches the versions the Containerfile pins.")
        return problem_response(p)

    @app.get("/docs", include_in_schema=False, dependencies=guard)
    def docs() -> Response:
        if not swagger_dir.exists():
            return missing("Swagger UI")
        return get_swagger_ui_html(
            openapi_url="/openapi.json", title=f"cmapi ({ctx.cfg.name}) - API docs", oauth2_redirect_url="/docs/oauth2-redirect",
            swagger_js_url="/static/swagger/swagger-ui-bundle.js", swagger_css_url=SWAGGER_CSS,
            swagger_favicon_url="/static/swagger/favicon-32x32.png",
            init_oauth=app.swagger_ui_init_oauth, swagger_ui_parameters=SWAGGER_UI_PARAMETERS)

    @app.get(SWAGGER_CSS, include_in_schema=False, dependencies=guard)
    def docs_css() -> Response:
        return Response(SWAGGER_CSS_TEXT, media_type="text/css", headers={"Cache-Control": "no-cache"})

    @app.get("/docs/oauth2-redirect", include_in_schema=False)
    def docs_redirect() -> Response:
        return get_swagger_ui_oauth2_redirect_html()

    @app.get("/redoc", include_in_schema=False, dependencies=guard)
    def redoc() -> Response:
        if not redoc_dir.exists():
            return missing("ReDoc")
        return HTMLResponse(_redoc_html(f"cmapi ({ctx.cfg.name}) - reference", REDOC_START,
                                        "/static/swagger/favicon-32x32.png"),
                            headers={"Content-Security-Policy": REDOC_CSP})

    @app.get(REDOC_START, include_in_schema=False, dependencies=guard)
    def redoc_start() -> Response:
        return Response(REDOC_START_JS, media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/docs/changelog", include_in_schema=False, dependencies=guard)
    def changelog() -> Response:
        return HTMLResponse(changelog_html(f"cmapi ({ctx.cfg.name})", __version__))


# ReDoc 3 starts itself on <redoc spec-url> with no options (init(specUrl, {}, element)), and its telemetry then sends
# each use of the page to https://otel.cloud.redocly.com/v1/traces, its default collector (#235). cmapi starts it
# through this module instead, with disableTelemetry, from a file of its own: the docs' CSP allows no inline script.
REDOC_START = "/docs/redoc-start.js"
# The ReDoc page fetches from this server only (docs/01: the bundles come from the image, never a CDN), also when the API
# is reached without the front door (#226). ReDoc 3.1.0 asks two other hosts by itself: the telemetry, which the start
# module turns off, and the "API docs by Redocly" logo from cdn.redoc.ly, which no option removes; this policy refuses
# both, and whatever a later bundle adds. 'unsafe-eval' and blob: workers are for the bundle's search index, and
# 'unsafe-inline' styles for its styled components: without them the search workers do not start (measured in Fable's
# review of PR #231). The front door's policy for /redoc is the same string ($cmapi_csp_redoc in
# cmapi-portal-ui/nginx/templates/cmapi.conf.template): a browser enforces both, so two different strings could stop the
# search workers. tests/service/test_api_docs.py holds them equal.
REDOC_CSP = ("default-src 'none'; script-src 'self' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
             "font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; "
             "form-action 'none'")
# Swagger UI's settings for /docs (#480, S9), from https://swagger.io/docs/open-source-tools/swagger-ui/usage/configuration/
# (read 2026-11-20, Swagger UI 5.34.1 in the image). FastAPI 0.115.6 already passes showExtensions, showCommonExtensions and
# deepLinking (fastapi.openapi.docs.swagger_ui_default_parameters); they are named here too, so the page does not depend on
# FastAPI's defaults. showExtensions shows each x- field (x-cmapi-permission, x-cmapi-plugin, x-codeSamples, the x-cmapi-*
# rules of the namespace's fields) in an Extensions section; showCommonExtensions shows pattern, maxLength, minLength,
# maximum and minimum on parameters. docExpansion "list" opens the tags and not the operations; tryItOutEnabled false keeps
# "Try it out" a choice, so nobody sends a write by accident.
SWAGGER_UI_PARAMETERS: dict[str, Any] = {
    "persistAuthorization": True,
    "showExtensions": True,
    "showCommonExtensions": True,
    "displayRequestDuration": True,
    "docExpansion": "list",
    "defaultModelsExpandDepth": 1,
    "defaultModelExpandDepth": 3,
    "tryItOutEnabled": False,
    # The legacy Curl box prints the authorization header. Render commands only when the reader expands Snippets.
    "requestSnippetsEnabled": True,
    "requestSnippets": {"defaultExpanded": False},
}
# /docs's stylesheet (#556): Swagger UI's own, then cmapi's rules. get_swagger_ui_html takes one stylesheet URL, so this
# one imports the bundle's first; an imported sheet's rules count "as if they were written literally into the stylesheet
# at the point of the import" (https://developer.mozilla.org/en-US/docs/Web/CSS/@import), so the rules after it win a tie.
# Swagger UI 5.34.1 shows an operation's x- fields in a table of its own (OperationExt, the only .table-container that is
# a direct child of .opblock-section) and each value as one JSON.stringify string. The x-codeSamples value has no break
# narrower than its longest run, so at 390 px the table grew past the page and the page scrolled sideways (539 px on CRC).
# overflow-wrap: anywhere lets the Value cell break that run, and its break points count in the cell's min-content
# width (https://www.w3.org/TR/css-text-3/#overflow-wrap-property), which is what lets an auto-layout table shrink to
# its container; break-word would wrap the text but leave the column as wide. Only the Value cells get the rule; the
# Field cells keep Swagger UI's wrapping, which at 390 px still breaks an x- name at its hyphens. Because the Value
# column's min-content is now small, the auto layout also moves the Field/Value split at 1440 px, by 1 to 5 px
# (docs/reviews/2026-11-22-issue-556/outputs/layout-1440-before-after.txt).
# The Responses table (#558) is a table, not one long string: its Code and Links columns are held at min-width 6em by
# Swagger UI, and an operation that documents a response header nests a three-column headers table in Description, so in
# a 332 px box it needs 349 px. Breaking its words would not make it readable, so its box scrolls sideways instead, the
# usual pattern for a wide table on a phone (https://getbootstrap.com/docs/5.3/content/tables/#responsive-tables). A
# box with overflow-x auto that fits "looks the same as with visible, but still establishes a new block-formatting
# context" (https://developer.mozilla.org/en-US/docs/Web/CSS/overflow-x), and its overflow-y computes to auto; it has
# no height limit, and the 1440 px screenshots of a Responses section are byte-identical before and after.
SWAGGER_CSS = "/docs/swagger.css"
SWAGGER_CSS_TEXT = """@import url("/static/swagger/swagger-ui.css");

.opblock-section > .table-container > table > tbody > tr > td:last-child {
  overflow-wrap: anywhere;
}

.responses-inner {
  overflow-x: auto;
}
"""
# ReDoc's options for /redoc (#480, S9), from https://redocly.com/docs/redoc/v3.x/config and the 2.x-to-3.x table at
# https://redocly.com/docs/redoc/config-migration (read 2026-11-20; the image pins ReDoc 3.1.0). showExtensions lists the x-
# fields beside each operation and field; sortRequiredPropsFirst (2.x's requiredPropsFirst, renamed) puts required fields
# first; hideDownloadButtons false keeps the download of the document. ReDoc 3 removed expandResponses and
# sortPropsAlphabetically, so they are not passed: a field keeps the document's order, which is the model's.
REDOC_OPTIONS: dict[str, Any] = {
    "disableTelemetry": True,
    "showExtensions": True,
    "sortRequiredPropsFirst": True,
    "hideDownloadButtons": False,
}
REDOC_START_JS = f"""// cmapi: starts ReDoc with its options and its telemetry off (#235, #480). The bundle is an ES module (#229).
import {{ init }} from "/static/redoc/redoc.standalone.js";
init("/openapi.json", {json.dumps(REDOC_OPTIONS)}, document.getElementById("redoc"));
"""


def _redoc_html(title: str, start_url: str, favicon_url: str) -> str:
    """The ReDoc page. With REDOC_CSP on its response it makes no request to another host.

    ReDoc 3's standalone bundle is an ES module: its 3.0.0 release notes say to load it with a module script and to
    import init from it, and the bundle reads import.meta.url. A classic script stops at the first import.meta with a SyntaxError, which is what FastAPI's
    get_redoc_html gave (#229). The page loads cmapi's start module (REDOC_START) as a module script, which imports init;
    the HTML standard evaluates a module script "when the page has finished parsing", so the element exists then.
    """
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<link rel="icon" href="{html.escape(favicon_url)}">
<style>body {{ margin: 0; padding: 0; }}</style>
</head>
<body>
<noscript>ReDoc needs JavaScript to show the reference.</noscript>
<div id="redoc"></div>
<script type="module" src="{html.escape(start_url)}"></script>
</body>
</html>
"""


def _add_servers(app: FastAPI, cfg: InstanceConfig) -> None:
    public = cfg.raw_instance["instance"].get("publicUrl")
    if public:
        app.servers = [{"url": public, "description": f"the {cfg.name} instance"}]


def run() -> None:
    import uvicorn
    s = settings()
    # Python's default of 700 new objects made the collector walk the whole watch cache every few list pages (#1126). Why
    # 100,000 is beside the default in settings.py. Only the first threshold changes; the other two stay Python's.
    gc.set_threshold(s.gc_young_threshold, *gc.get_threshold()[1:])
    uvicorn.run("cmapi.main:create_app", factory=True, host="0.0.0.0", port=s.bind_port, log_level=s.log_level.lower(),
                proxy_headers=True, forwarded_allow_ips="*", timeout_graceful_shutdown=20)


if __name__ == "__main__":
    run()
