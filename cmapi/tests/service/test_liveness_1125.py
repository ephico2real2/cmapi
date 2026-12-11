"""Exercise both probe paths with the API's real lifespan and a held event loop."""
import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock
from wsgiref.simple_server import WSGIServer

import anyio
import httpx
import pytest
from prometheus_client import make_wsgi_app

from cmapi.core import observability
from conftest import build_world
from test_plain_manifests import workload


@pytest.fixture
def probes(test_config, keys, monkeypatch):
    # Drive the metrics listener's WSGI application in the probing thread without a TCP bind.
    server = WSGIServer(("127.0.0.1", 0), Mock(), bind_and_activate=False)
    server.set_app(make_wsgi_app())
    monkeypatch.setattr(server, "shutdown", lambda: None)
    monkeypatch.setattr(observability, "start_http_server", lambda port: (server, Mock()))
    try:
        with build_world(test_config, keys, monkeypatch, metrics_port=9090) as (api, ctx, *_):
            with httpx.Client(transport=httpx.WSGITransport(app=server.get_app()), base_url="http://metrics") as metrics:
                yield api, ctx, metrics
    finally:
        server.server_close()


def hold_loop(api, release):
    loop = api.portal.call(asyncio.get_running_loop)
    entered = threading.Event()

    def block():
        entered.set()
        release.wait(15)

    loop.call_soon_threadsafe(block)
    assert entered.wait(2)


def test_configured_liveness_answers_with_pool_and_loop_busy(probes, monkeypatch):
    api, ctx, metrics = probes
    full, release = threading.Event(), threading.Event()

    @api.app.get("/busy")
    def busy():
        full.set()
        release.wait(15)

    async def one_thread():
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1

    monkeypatch.setattr(ctx.db, "ping", lambda: "ok")
    monkeypatch.setattr(ctx.db, "schema_status", lambda: "ok")
    api.portal.call(one_thread)
    container = workload("cmapi-api")["containers"][0]
    probe = container["livenessProbe"]
    client = {"http": api, "metrics": metrics}[probe["httpGet"]["port"]]
    with ThreadPoolExecutor(3) as callers:
        try:
            user = callers.submit(api.get, "/busy")
            assert full.wait(2)
            ready = callers.submit(api.get, "/readyz")
            with pytest.raises(TimeoutError):
                ready.result(timeout=container["readinessProbe"]["timeoutSeconds"])
            hold_loop(api, release)
            live = callers.submit(client.get, probe["httpGet"]["path"])
            assert live.result(timeout=probe["timeoutSeconds"]).status_code == 200
        finally:
            release.set()
        assert user.result(timeout=2).status_code == ready.result(timeout=2).status_code == 200


def test_liveness_refuses_stalled_loop_and_recovers(probes, monkeypatch):
    # Compress the heartbeat clock for this test while blocking the actual application loop.
    monkeypatch.setattr(observability, "STALL_SECONDS", 1, raising=False)
    api, _, metrics = probes
    release = threading.Event()
    try:
        hold_loop(api, release)
        time.sleep(1.1)
        assert metrics.get("/livez").status_code == 503
    finally:
        release.set()
    deadline = time.monotonic() + 2
    while metrics.get("/livez").status_code != 200:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert b"cmapi_build_info" in metrics.get("/metrics").content
