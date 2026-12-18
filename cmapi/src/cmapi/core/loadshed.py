"""Load shedding: past a number of API requests in this process at once, the next is answered 503 `overloaded` with
Retry-After at once, instead of waiting in line (#1126, the owner's decision 58).

Why a limit. One API process runs its handlers on one CPU at a time (Python's GIL), so requests past what that CPU does
in the time a caller waits only make every answer late. #92's run kpi4 showed it: at three times one pod's share of the
design load each request waited the client's whole 10 s, and none was answered in time. RFC 9110, section 15.6.4: 503
"indicates that the server is currently unable to handle the request due to a temporary overload ... The server MAY send a
Retry-After header field (Section 10.2.3) to suggest an appropriate amount of time for the client to wait before retrying".

Why here and not uvicorn's `limit_concurrency` (uvicorn 0.32.1, read 2026-12-17):
- its 503 is a fixed answer with three headers and no Retry-After (protocols/http/flow_control.py:42-54), and no setting
  changes it;
- it counts open connections as well as requests, `len(self.connections) >= self.limit_concurrency or len(self.tasks) >=
  self.limit_concurrency` (protocols/http/httptools_impl.py:265-267, h11_impl.py:221-223), so idle keep-alive connections
  use the limit up;
- it refuses every path, the kubelet's /readyz too, which would take an overloaded pod out of its Service.
This middleware counts requests under /api/ only, and answers with the API's own problem type and its headers.
"""
from __future__ import annotations

from typing import Callable

from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from cmapi.core.errors import Problem
from cmapi.core.observability import OVERLOADED

# Retry-After is delay-seconds, a whole number (RFC 9110, section 10.2.3), so 1 is the shortest wait it can name. It is
# enough: the slowest list took under 0.1 s of CPU at 5,000 namespaces, so a full pod is past its backlog within a second.
RETRY_AFTER_SECONDS = 1
# No count and no limit of the pod in the text (RFC 9457, section 5, as validator-busy).
DETAIL = "The service is answering as many requests as it takes at once. Try again after the delay in Retry-After."


def overloaded() -> Problem:
    return Problem(503, "overloaded", DETAIL, extra={"retryAfter": RETRY_AFTER_SECONDS})


class LoadSheddingMiddleware:
    """At most `limit` requests under /api/ are inside the application at once; 0 is no limit.

    The count needs no lock: every call of this middleware runs on the server's one event loop, and nothing is awaited
    between reading the count and raising it. A request counts until its answer is complete, a streamed answer too.
    """

    def __init__(self, app: ASGIApp, problem_response: Callable[[Problem], Response], limit: int):
        self.app = app
        self.problem_response = problem_response
        self.limit = limit
        self.in_flight = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.limit <= 0 or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        if self.in_flight >= self.limit:
            OVERLOADED.inc()
            await self.problem_response(overloaded())(scope, receive, send)
            return
        self.in_flight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.in_flight -= 1
