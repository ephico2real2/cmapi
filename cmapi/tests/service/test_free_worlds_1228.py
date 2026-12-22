"""Each test's app is freed when it ends, so the suite's heap stays small and a full collection stays short (#1228).

In CI, service-shard 6/6 of PR #1226 answered the first /readyz of a fresh world with 503 after 5861 ms, and again after
4669 ms on the rerun. FastAPI kept every app of the run alive, about 8 million objects by then, and CPython's full
collection pauses the whole process for a time in proportion to them (4.0 s measured locally at that point of the shard).
A pause inside /readyz spends its deadline."""
import gc
import time
import weakref

from cmapi.routers import health
from conftest import build_world


def test_a_world_that_ended_is_freed(test_config, fresh_db, keys, monkeypatch):
    """Two worlds, one after the other: cmapi_namespaces reads the last world's cluster registry (core/kpi.py,
    register_collectors), so the first is the one that nothing may hold."""
    ended = []
    for _ in range(2):
        with build_world(test_config, keys, monkeypatch) as (client, ctx, *_):
            assert client.get("/readyz").status_code == 200
            ended.append(weakref.ref(ctx))
        del client, ctx
    gc.collect()
    assert ended[0]() is None, "the first world is still referenced after it ended"


def test_a_pause_longer_than_the_deadline_answers_503(world, monkeypatch):
    """The 503 itself is right: the deadline counts wall-clock time, a pause of the whole process too, so /readyz answers
    before the kubelet's timeoutSeconds. A sleep on the event loop stands in for the collection."""
    client, *_ = world
    real_ctx = health.ctx

    def paused(request):
        time.sleep(0.3)
        return real_ctx(request)

    # The short deadline is for the paused probe only: the next probe runs at the real one (Codex's review).
    with monkeypatch.context() as patch:
        patch.setattr(health, "READY_DEADLINE_SECONDS", 0.2)
        patch.setattr(health, "ctx", paused)
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "TimeoutError", "schema": "unavailable"}
    assert client.get("/readyz").status_code == 200


def test_recovery_allows_normal_database_latency(world, monkeypatch):
    """Codex's finding on #1228: the probe after the pause runs at the real deadline, so a healthy database that takes
    350 ms still answers 200."""
    def healthy_database(ctx):
        time.sleep(0.35)
        return "ok", "ok"

    monkeypatch.setattr(health, "_database_status", healthy_database)
    test_a_pause_longer_than_the_deadline_answers_503(world, monkeypatch)
