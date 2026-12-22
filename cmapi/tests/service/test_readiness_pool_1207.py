"""Readiness with a real PostgreSQL (#1207, reviewer 1): /readyz must answer within the kubelet's timeoutSeconds when the
API's shared connection pool is fully in use, and when the database server does not answer."""
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from cmapi.core import db
from conftest import build_world
from test_plain_manifests import workload

PROBE = workload("cmapi-api")["containers"][0]["readinessProbe"]
POOL_LIMIT = 10     # make_engine (core/db/__init__.py): pool_size 5 and max_overflow 5, as in test_pool_starvation_695.py


def test_readyz_answers_while_api_requests_hold_every_pooled_connection(test_config, fresh_db, keys, monkeypatch):
    with build_world(test_config, keys, monkeypatch) as (api, ctx, *_):
        pool = ctx.db.engine.pool
        held = [ctx.db.engine.connect() for _ in range(POOL_LIMIT)]
        try:
            assert pool.checkedout() == POOL_LIMIT, pool.status()
            with ThreadPoolExecutor(1) as client:
                ready = client.submit(api.get, PROBE["httpGet"]["path"])
                try:
                    response = ready.result(timeout=PROBE["timeoutSeconds"])
                finally:
                    for c in held:      # before leaving the executor, so a waiting probe is never left behind
                        c.close()
            assert response.status_code == 200
            assert response.json() == {"status": "ok", "database": "ok", "schema": "ok"}
        finally:
            for c in held:
                c.close()


def test_readyz_fails_fast_while_earlier_probes_hang(test_config, fresh_db, keys, monkeypatch):
    with build_world(test_config, keys, monkeypatch) as (api, ctx, *_):
        engine = ctx.db.probe_engine
        hung = [engine.connect() for _ in range(engine.pool.size() + 1)]     # pool_size 1, max_overflow 1
        try:
            started = time.monotonic()
            response = api.get(PROBE["httpGet"]["path"])
            assert time.monotonic() - started < PROBE["timeoutSeconds"]
            assert response.status_code == 503
            assert response.json() == {"status": "degraded", "database": "TimeoutError", "schema": "unavailable"}
        finally:
            for c in hung:
                c.close()
        assert api.get(PROBE["httpGet"]["path"]).status_code == 200


def test_ping_gives_up_within_probe_timeout_when_server_never_answers():
    # A TCP listener that never accepts: the kernel completes the handshake, and nothing answers the startup packet.
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(8)
        port = silent.getsockname()[1]
        database = db.Database(f"postgresql://cmapi:cmapi@127.0.0.1:{port}/none")
        answer, done = [], threading.Event()

        def ping():
            answer.append(database.ping())
            done.set()

        # A daemon thread: without a connect timeout psycopg waits 130 s, and the test must not wait with it.
        threading.Thread(target=ping, daemon=True).start()
        assert done.wait(PROBE["timeoutSeconds"]), f"no answer within {PROBE['timeoutSeconds']} s"
        assert answer == ["OperationalError"]
        database.dispose()
