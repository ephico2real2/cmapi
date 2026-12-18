"""#1126: what one API pod costs and how it refuses what it cannot answer in time (the owner's decision 58).

- The suggestions are matched on the namespaces alone: no query, and no quota row built. The answer is what the quota
  rows gave.
- A list with a state chosen filters and sorts its rows once for the counts, not once for each count; the expiry list with
  no state filters once, not twice.
- Past CMAPI_MAX_CONCURRENT_REQUESTS requests under /api/ at once, the next is 503 overloaded with Retry-After, at once.
- The API process sets the garbage collector's first threshold from CMAPI_GC_YOUNG_THRESHOLD.

No test here asserts a time. The times are in docs/reviews/2026-12-18-issue-1126/README.md.
"""
from __future__ import annotations

import asyncio
import gc
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from prometheus_client import REGISTRY
from pydantic import ValidationError
from sqlalchemy import event

import cmapi.main as main_mod
import cmapi.plugins.namespaces.router as namespaces
import cmapi.plugins.quotas as quotas
from cmapi.core.listquery import Lister
from cmapi.core.loadshed import DETAIL, RETRY_AFTER_SECONDS, LoadSheddingMiddleware, overloaded
from cmapi.settings import GC_YOUNG_THRESHOLD_DEFAULT, MAX_CONCURRENT_REQUESTS_DEFAULT, Settings
from conftest import build_world
from test_flow import OLA, auth

QUOTAS = "/api/v1/quotas"
SUGGEST = "/api/v1/quotas:suggest"


def seed(kube, name: str, team: str, app: str | None = None, managed: bool = True, used: str = "1") -> None:
    labels = {"cmapi.net/env": "dev", "cmapi.net/team": team, **({"cmapi.net/managed": "true"} if managed else {}),
              **({"cmapi.net/app": app} if app else {})}
    kube.objects["Namespace", "", name] = {"metadata": {"name": name, "labels": labels}}
    kube.objects["ResourceQuota", name, "q"] = {"metadata": {"namespace": name, "name": "q", "labels": labels},
                                                "spec": {"hard": {"pods": "10"}}, "status": {"used": {"pods": used}}}


@pytest.fixture
def seeded(world):
    """The suite's world with namespaces that match a text by name, by team and by app, and one that is not managed."""
    client, ctx, _, kube, _, keys = world
    seed(kube, "pay-api", "billing")                     # the name starts with "pay"
    seed(kube, "repay-jobs", "billing", used="9")        # the name contains it; 90% of its pods
    seed(kube, "ledger", "payments")                     # the team matches
    seed(kube, "orders", "retail", app="paypoint")       # the app matches
    seed(kube, "search", "retail")                       # nothing matches
    seed(kube, "pay-unmanaged", "billing", managed=False)
    cache = ctx.registry.cache("CRC")
    cache._list("Namespace")
    cache._list("ResourceQuota")
    return client, ctx, auth(keys, "ola", **OLA)


@pytest.fixture
def statements(seeded):
    """Each SQL statement the app's engine runs, as it runs."""
    _, ctx, _ = seeded
    seen: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(ctx.db.engine, "before_cursor_execute", record)
    yield seen
    event.remove(ctx.db.engine, "before_cursor_execute", record)


# ---- the suggestions

def test_a_suggestion_reads_no_database_and_builds_no_quota_row(seeded, statements, monkeypatch):
    client, _, headers = seeded
    built = []
    rows = quotas.quota_rows
    monkeypatch.setattr(quotas, "quota_rows", lambda c, who: built.append(1) or rows(c, who))
    assert client.get(QUOTAS, headers=headers).status_code == 200
    assert built and any("change_requests" in s for s in statements), "the probes see nothing, so the test below proves nothing"
    del built[:], statements[:]
    r = client.get(SUGGEST, params={"q": "pay"}, headers=headers)
    assert r.status_code == 200 and len(r.json()["items"]) == 4
    assert statements == [], "a suggestion ran a query"
    assert built == [], "a suggestion built the quota rows"


@pytest.mark.parametrize("text", ["pay", "PAY", "ledger", "retail", "billing", "paypoint", "p", "", "  pa ", "zz", "e"])
def test_a_suggestion_is_what_the_quota_rows_gave(seeded, text):
    """The answer before #1126 was Lister.suggest over quota_rows. The same text over the light rows gives the same items in
    the same order: a name that starts with it, then one that contains it, then a team or app match, each with its reason."""
    client, ctx, headers = seeded
    r = client.get(SUGGEST, params={"q": text}, headers=headers)
    assert r.status_code == 200, r.text
    who = ctx.auth.authenticate(headers["Authorization"].removeprefix("Bearer "))
    assert r.json() == {"items": ctx.lister.suggest(quotas.quota_rows(ctx, who), text)}


def test_a_suggestion_lists_only_what_the_caller_may_read(seeded, monkeypatch):
    """The light rows keep the quota rows' rule: a namespace of an environment the caller holds no objects:read in is not
    suggested, and one that is not managed never is."""
    client, ctx, headers = seeded
    names = [i["name"] for i in client.get(SUGGEST, params={"q": "pay"}, headers=headers).json()["items"]]
    assert names == ["pay-api", "repay-jobs", "ledger", "orders"]
    who = ctx.auth.authenticate(headers["Authorization"].removeprefix("Bearer "))
    assert len(list(quotas.suggest_rows(ctx, who))) == len(quotas.quota_rows(ctx, who)) == 5
    monkeypatch.setattr(type(ctx.cfg.roles), "allowed", lambda self, who, permission, env=None: False)
    assert list(quotas.suggest_rows(ctx, who)) == [] and quotas.quota_rows(ctx, who) == []


# ---- the counts of a list

@pytest.fixture
def filter_calls(monkeypatch):
    calls: list[int] = []
    filtered = Lister.filtered

    def counted(self, rows, query):
        calls.append(1)
        return filtered(self, rows, query)

    monkeypatch.setattr(Lister, "filtered", counted)
    return calls


def test_a_quota_list_with_a_state_filters_its_rows_twice_not_eight_times(seeded, filter_calls):
    """Once for the page of the state and once for the counts over the other filters. Before #1126: once for the page and
    once more for each of the seven counts."""
    client, _, headers = seeded
    everything = client.get(QUOTAS, headers=headers)
    assert everything.status_code == 200 and len(filter_calls) == 1
    del filter_calls[:]
    near = client.get(QUOTAS, params={"state": "near-limit"}, headers=headers)
    assert near.status_code == 200 and len(filter_calls) == 2
    assert [i["name"] for i in near.json()["items"]] == ["repay-jobs"]
    assert near.json()["facets"] == everything.json()["facets"], "a chosen state changed the other chips' counts"
    assert near.json()["facets"]["near-limit"] == 1 and list(near.json()) == list(everything.json())


def test_the_expiry_list_filters_its_rows_once_with_no_state_and_twice_with_one(seeded, filter_calls):
    client, _, headers = seeded
    everything = client.get("/api/v1/expirations", headers=headers)
    assert everything.status_code == 200 and len(filter_calls) == 1
    del filter_calls[:]
    active = client.get("/api/v1/expirations", params={"state": "active"}, headers=headers)
    assert active.status_code == 200 and len(filter_calls) == 2
    body = everything.json()
    assert active.json()["facets"] == body["facets"] and sum(body["facets"][s] for s in ("permanent", "active", "expiring",
                                                             "grace", "pending_delete")) == body["page"]["total"] == 5
    assert list(active.json()) == list(body)


# ---- the namespace lookup

NAMESPACES = "/api/v1/clusters/CRC/namespaces"


def _lookup_before_1126(c, cluster_id, q, mnemonic, limit):
    """The lookup as it was computed before #1126: the full view of every managed namespace, then the match, the order,
    the counts and the cut (plugins/namespaces/router.py at c2d8bb98, list_namespaces and _namespace_page)."""
    from cmapi.core.db.repo import RequestRepo
    from cmapi.core.listquery import ListQuery
    cache = c.registry.cache(cluster_id)
    live_fresh = not cache.kind_stale("Namespace")[0]
    with c.db.session() as s:
        holders = RequestRepo(s).open_holders(cluster_id)
    views = [namespaces._namespace_view(c, cluster_id, o, holders, live_fresh=live_fresh) for o in cache.all("Namespace")
             if (o["metadata"].get("labels") or {}).get("cmapi.net/managed") == "true"]
    rows = [{**view, "app": view["labels"].get("cmapi.net/app")} for view in views]
    searching = q is not None or mnemonic is not None or limit is not None
    matched = c.lister.ranked(rows, ListQuery(q=q or ""))
    counts = namespaces._mnemonic_counts(matched)
    if mnemonic is not None:
        matched = [row for row in matched if row["mnemonic"] == mnemonic]
    shown = matched[:limit or namespaces.SEARCH_LIMIT] if searching else matched
    items = [{k: v for k, v in row.items() if k != "app"} for row in shown]
    return {"clusterId": cluster_id, "items": items, "total": len(matched), "facets": {"mnemonics": counts}}


@pytest.mark.parametrize("params", [{}, {"limit": 2}, {"q": "pay"}, {"q": "pay", "limit": 1}, {"q": ""}, {"q": "retail"},
                                    {"mnemonic": "pay"}, {"q": "e", "mnemonic": "nope"}, {"q": "zz"}])
def test_the_namespace_lookup_answers_what_the_full_views_gave(seeded, params):
    client, ctx, headers = seeded
    r = client.get(NAMESPACES, params=params, headers=headers)
    assert r.status_code == 200, r.text
    who = ctx.auth.authenticate(headers["Authorization"].removeprefix("Bearer "))
    now = namespaces.list_namespaces("CRC", params.get("q"), params.get("mnemonic"), params.get("limit"), who, ctx)
    before = _lookup_before_1126(ctx, "CRC", params.get("q"), params.get("mnemonic"), params.get("limit"))
    assert now == before and [list(i) for i in now["items"]] == [list(i) for i in before["items"]], "the items or their key order differ"
    assert r.json()["total"] == before["total"] and [i["name"] for i in r.json()["items"]] == [i["name"] for i in before["items"]]


def test_the_namespace_lookup_builds_the_view_of_each_row_it_shows_and_of_no_other(seeded, monkeypatch):
    client, _, headers = seeded
    built: list[str] = []
    view = namespaces._namespace_view

    def counted(c, cluster_id, obj, holders, **kw):
        built.append(obj["metadata"]["name"])
        return view(c, cluster_id, obj, holders, **kw)

    monkeypatch.setattr(namespaces, "_namespace_view", counted)
    body = client.get(NAMESPACES, params={"limit": 2}, headers=headers).json()
    assert body["total"] == 5 and [i["name"] for i in body["items"]] == built == ["ledger", "orders"]
    del built[:]
    body = client.get(NAMESPACES, params={"q": "pay", "limit": 1}, headers=headers).json()
    assert body["total"] == 4 and built == ["pay-api"]
    del built[:]
    assert len(client.get(NAMESPACES, headers=headers).json()["items"]) == len(built) == 5     # with no parameter, every row


# ---- load shedding

@pytest.fixture
def limited(test_config, fresh_db, keys, monkeypatch):
    """The app with room for two API requests at once, and a suggestion that waits until the test lets it go."""
    monkeypatch.setenv("CMAPI_MAX_CONCURRENT_REQUESTS", "2")
    inside, release = threading.Semaphore(0), threading.Event()

    def held(c, who):
        inside.release()
        assert release.wait(30)
        return iter(())

    monkeypatch.setattr(quotas, "suggest_rows", held)
    with build_world(test_config, keys, monkeypatch) as world:
        try:
            yield world[0], auth(keys, "ola", **OLA), inside, release
        finally:
            release.set()


def test_past_the_limit_the_next_request_is_503_overloaded_with_retry_after_and_under_it_a_normal_answer(limited):
    client, headers, inside, release = limited
    refusals = REGISTRY.get_sample_value("cmapi_overloaded_total") or 0
    with ThreadPoolExecutor(2) as pool:
        waiting = [pool.submit(client.get, SUGGEST, params={"q": "pay"}, headers=headers) for _ in range(2)]
        assert inside.acquire(timeout=30) and inside.acquire(timeout=30), "the two requests did not reach their handler"
        refused = client.get(QUOTAS, headers=headers)
        assert refused.status_code == 503 and refused.headers["Retry-After"] == str(RETRY_AFTER_SECONDS) == "1"
        assert refused.headers["content-type"] == "application/problem+json" and refused.headers["X-Request-Id"]
        body = refused.json()
        assert (body["code"], body["status"], body["retryAfter"], body["detail"]) == ("overloaded", 503, 1, DETAIL)
        assert body["type"].endswith("/problems/overloaded")
        # A refusal takes no token and no handler: a call with no token is refused for load too, before the sign-in.
        assert client.get(QUOTAS).status_code == 503
        assert REGISTRY.get_sample_value("cmapi_overloaded_total") == refusals + 2
        # The kubelet's probe and the pages outside /api/ are not counted and not refused.
        assert client.get("/readyz").status_code == 200
        assert client.get("/problems/overloaded").status_code == 200
        release.set()
        assert [w.result(30).status_code for w in waiting] == [200, 200]
    # The two are done, so there is room again: each of three calls in a row is answered.
    assert [client.get(QUOTAS, headers=headers).status_code for _ in range(3)] == [200, 200, 200]
    assert REGISTRY.get_sample_value("cmapi_overloaded_total") == refusals + 2


def _drive(middleware: LoadSheddingMiddleware, path: str = "/api/v1/x", kind: str = "http") -> list[dict]:
    sent: list[dict] = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    asyncio.run(middleware({"type": kind, "path": path, "method": "GET", "headers": []}, receive, send))
    return sent


def _status(problem):
    async def response(scope, receive, send):
        await send({"type": "http.response.start", "status": problem.status, "headers": []})
    return response


def test_a_request_that_fails_gives_its_place_back():
    async def failing(scope, receive, send):
        raise RuntimeError("the handler failed")

    middleware = LoadSheddingMiddleware(failing, _status, limit=1)
    for _ in range(3):                      # with a place lost at each failure, the second call would be refused
        with pytest.raises(RuntimeError):
            _drive(middleware)
    assert middleware.in_flight == 0


def test_a_limit_of_zero_refuses_nothing_and_only_api_paths_count():
    seen: list[int] = []
    middleware: LoadSheddingMiddleware

    async def app(scope, receive, send):
        seen.append(middleware.in_flight)
        await send({"type": "http.response.start", "status": 200, "headers": []})

    middleware = LoadSheddingMiddleware(app, _status, limit=0)
    middleware.in_flight = 99
    assert _drive(middleware)[0]["status"] == 200 and middleware.in_flight == 99
    middleware = LoadSheddingMiddleware(app, _status, limit=1)
    middleware.in_flight = 1                # full
    assert _drive(middleware)[0]["status"] == 503
    assert _drive(middleware, "/readyz")[0]["status"] == 200 and _drive(middleware, "/apix")[0]["status"] == 200
    assert _drive(middleware, kind="lifespan")[0]["status"] == 200
    middleware.in_flight = 0
    assert _drive(middleware)[0]["status"] == 200 and seen[-1] == 1 and middleware.in_flight == 0


def test_the_problem_is_in_the_registry_with_its_page():
    from cmapi.core.docs import PROBLEM_EXTRAS, PROBLEMS, RETRY_AFTER_CODES
    from cmapi.core.problem_docs import ACTIONS
    p = overloaded()
    assert PROBLEMS["overloaded"] == (p.status, p.detail) == (503, DETAIL)
    assert PROBLEM_EXTRAS["overloaded"] == p.extra == {"retryAfter": 1} and "overloaded" in RETRY_AFTER_CODES
    assert "Retry-After" in ACTIONS["overloaded"]


# ---- the settings and the process

def test_the_two_settings_have_their_measured_defaults_and_their_bounds(monkeypatch):
    for name in ("CMAPI_MAX_CONCURRENT_REQUESTS", "CMAPI_GC_YOUNG_THRESHOLD"):
        monkeypatch.delenv(name, raising=False)
    s = Settings(_env_file=None)
    assert (s.max_concurrent_requests, s.gc_young_threshold) == (MAX_CONCURRENT_REQUESTS_DEFAULT, GC_YOUNG_THRESHOLD_DEFAULT)
    monkeypatch.setenv("CMAPI_MAX_CONCURRENT_REQUESTS", "0")
    monkeypatch.setenv("CMAPI_GC_YOUNG_THRESHOLD", "700")
    s = Settings(_env_file=None)
    assert (s.max_concurrent_requests, s.gc_young_threshold) == (0, 700)
    for name, value in (("CMAPI_MAX_CONCURRENT_REQUESTS", "-1"), ("CMAPI_MAX_CONCURRENT_REQUESTS", "41"),
                        ("CMAPI_GC_YOUNG_THRESHOLD", "699")):
        with monkeypatch.context() as m:
            m.setenv(name, value)
            with pytest.raises(ValidationError):
                Settings(_env_file=None)


def test_the_api_process_sets_the_collectors_first_threshold_and_keeps_the_other_two(monkeypatch):
    import uvicorn
    before = gc.get_threshold()
    started: list[dict] = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: started.append(kwargs))
    monkeypatch.setenv("CMAPI_GC_YOUNG_THRESHOLD", "54321")
    main_mod.settings.cache_clear()
    try:
        main_mod.run()
        assert gc.get_threshold() == (54321, *before[1:])
        assert len(started) == 1 and "limit_concurrency" not in started[0], "uvicorn's own limit has no Retry-After"
    finally:
        gc.set_threshold(*before)
        main_mod.settings.cache_clear()
