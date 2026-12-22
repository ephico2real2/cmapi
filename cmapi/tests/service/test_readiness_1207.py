"""Readiness under load, without a live database or a listening socket."""
import threading
from concurrent.futures import ThreadPoolExecutor

import anyio

from cmapi.core import db
from conftest import build_world
from test_plain_manifests import workload


def test_readyz_answers_while_api_and_workers_are_full(test_config, keys, monkeypatch):
    monkeypatch.setenv("CMAPI_MAX_CONCURRENT_REQUESTS", "1")
    probe = workload("cmapi-api")["containers"][0]["readinessProbe"]
    entered, release = threading.Event(), threading.Event()

    with build_world(test_config, keys, monkeypatch) as (api, ctx, *_):
        @api.app.get("/api/busy")
        def busy():
            entered.set()
            assert release.wait(15)

        async def one_worker():
            anyio.to_thread.current_default_thread_limiter().total_tokens = 1
            return threading.get_ident()

        loop_thread = api.portal.call(one_worker)

        def ping():
            assert threading.get_ident() != loop_thread, "database I/O would block the API loop"
            return "ok"

        monkeypatch.setattr(ctx.db, "ping", ping)
        monkeypatch.setattr(ctx.db, "schema_version", lambda: db.REQUIRED_REVISION)
        with ThreadPoolExecutor(2) as clients:
            held = clients.submit(api.get, "/api/busy")
            try:
                assert entered.wait(5)
                refused = api.get("/api/v1/version")
                assert refused.status_code == 503 and refused.json()["code"] == "overloaded"
                assert refused.headers["Retry-After"] == "1"
                ready = clients.submit(api.get, probe["httpGet"]["path"]).result(timeout=probe["timeoutSeconds"])
                assert ready.status_code == 200
                assert ready.json() == {"status": "ok", "database": "ok", "schema": "ok"}
            finally:
                release.set()
            assert held.result(timeout=5).status_code == 200


def test_readyz_checks_database_each_time_without_loading_migrations_at_required_revision(test_config, keys, monkeypatch):
    def load_history():
        raise AssertionError("an exact revision match needs no migration history")

    def unreachable():
        raise ConnectionError

    with build_world(test_config, keys, monkeypatch) as (api, ctx, *_):
        monkeypatch.setattr(db, "script_directory", load_history)
        monkeypatch.setattr(ctx.db, "schema_version", lambda: db.REQUIRED_REVISION)
        with monkeypatch.context() as patch:
            patch.setattr(ctx.db, "ping", lambda: "ok")
            assert api.get("/readyz").status_code == 200
        monkeypatch.setattr(ctx.db.probe_engine, "connect", unreachable)
        response = api.get("/readyz")
        assert response.status_code == 503
        assert response.json() == {"status": "degraded", "database": "ConnectionError", "schema": "unavailable"}
