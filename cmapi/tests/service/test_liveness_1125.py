"""Exercise both probe paths with the API's real lifespan and a held event loop."""
import asyncio
import threading
import time
from contextlib import closing
from http.client import HTTPConnection
from wsgiref.simple_server import WSGIServer

import anyio
import httpx
import pytest
from prometheus_client import REGISTRY

from cmapi.core import observability
from conftest import build_world
from test_plain_manifests import workload


@pytest.fixture
def listeners(monkeypatch):
    servers = []
    original_bind = WSGIServer.server_bind

    def bind_loopback(server):
        server.server_address = ("127.0.0.1", 0)
        original_bind(server)
        servers.append(server)

    with monkeypatch.context() as patch:
        patch.setattr(WSGIServer, "server_bind", bind_loopback)
        yield servers


@pytest.fixture
def probes(test_config, keys, monkeypatch, listeners):
    with build_world(test_config, keys, monkeypatch, metrics_port=9090) as (api, ctx, *_):
        server, = listeners
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False, timeout=5) as metrics:
            yield api, ctx, metrics


def test_first_request_to_livez_has_no_metrics_body(monkeypatch, listeners):
    response = None

    async def run():
        with monkeypatch.context() as patch:
            def start_and_probe(thread):
                nonlocal response
                server, = listeners
                patch.undo()  # Only intercept the listener, never a request thread.
                thread.start()
                try:
                    response = httpx.get(f"http://127.0.0.1:{server.server_port}/livez", trust_env=False, timeout=5)
                except BaseException:
                    # The caller sees start() raise even though the thread is running.
                    server.shutdown()
                    thread.join(timeout=5)
                    server.server_close()
                    raise

            patch.setattr(threading.Thread, "start", start_and_probe)
            with observability.api_metrics(9090, "test", "api"):
                pass

    asyncio.run(run())
    assert (response.status_code, response.content, response.headers["content-length"]) == (200, b"", "0")


def test_livez_is_served_while_a_metrics_request_is_blocked(probes):
    _, _, metrics = probes
    entered, release = threading.Event(), threading.Event()

    class HeldCollector:
        def describe(self):
            return ()

        def collect(self):
            entered.set()
            assert release.wait(15), "metrics scrape was never released"
            return ()

    collector = HeldCollector()
    REGISTRY.register(collector)
    try:
        with closing(HTTPConnection("127.0.0.1", metrics.base_url.port, timeout=5)) as scrape:
            try:
                scrape.request("GET", "/metrics")
                assert entered.wait(5)
                response = metrics.get("/livez")
                assert (response.status_code, response.content) == (200, b"")
            finally:
                release.set()
            with scrape.getresponse() as result:
                assert result.status == 200
                assert b"cmapi_build_info" in result.read()
    finally:
        REGISTRY.unregister(collector)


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
        assert release.wait(15), "busy request was never released"

    async def one_thread():
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1

    monkeypatch.setattr(ctx.db, "ping", lambda: "ok")
    monkeypatch.setattr(ctx.db, "schema_status", lambda: "ok")
    api.portal.call(one_thread)
    container = workload("cmapi-api")["containers"][0]
    probe = container["livenessProbe"]
    assert probe["httpGet"]["port"] == "metrics"

    async def get_api(path):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://testserver") as client:
            return await client.get(path)

    pending = []
    try:
        pending.append(api.portal.start_task_soon(get_api, "/busy"))
        assert full.wait(2)
        ready = api.portal.start_task_soon(get_api, "/readyz")
        pending.append(ready)
        with pytest.raises(TimeoutError):
            ready.result(timeout=container["readinessProbe"]["timeoutSeconds"])
        hold_loop(api, release)
        timeout = probe["timeoutSeconds"]
        started = time.monotonic()
        assert metrics.get(probe["httpGet"]["path"], timeout=timeout).status_code == 200
        assert time.monotonic() - started < timeout
    finally:
        release.set()
        for request in pending:
            assert request.result(timeout=5).status_code == 200


def test_liveness_refuses_stalled_loop_and_recovers(probes, monkeypatch):
    # Compress the heartbeat clock for this test while blocking the actual application loop.
    monkeypatch.setattr(observability, "STALL_SECONDS", 1, raising=False)
    api, _, metrics = probes
    release = threading.Event()
    try:
        hold_loop(api, release)
        time.sleep(1.1)
        response = metrics.get("/livez")
        assert (response.status_code, response.content, response.headers["content-length"]) == (503, b"", "0")
    finally:
        release.set()
    deadline = time.monotonic() + 2
    while metrics.get("/livez").status_code != 200:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert b"cmapi_build_info" in metrics.get("/metrics").content
