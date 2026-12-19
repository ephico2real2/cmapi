"""The problem of a request refused for load (#1126), apart from its middleware (core/loadshed.py).

core/docs.py registers it, and the tools and the reference code load core/docs.py with examples/local/requirements.txt,
without structlog or prometheus_client (#693). The middleware counts each refusal in a metric, so it cannot live here.
"""
from __future__ import annotations

from cmapi.core.errors import Problem

# Retry-After is delay-seconds, a whole number (RFC 9110, section 10.2.3), so 1 is the shortest wait it can name. It is
# enough: the slowest list took under 0.1 s of CPU at 5,000 namespaces, so a full pod is past its backlog within a second.
RETRY_AFTER_SECONDS = 1
# No count and no limit of the pod in the text (RFC 9457, section 5, as validator-busy).
DETAIL = "The service is answering as many requests as it takes at once. Try again after the delay in Retry-After."


def overloaded() -> Problem:
    return Problem(503, "overloaded", DETAIL, extra={"retryAfter": RETRY_AFTER_SECONDS})
