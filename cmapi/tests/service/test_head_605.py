"""HEAD on every GET route (#605): main.py, _serve_head_with_get; core/docs.py, build_openapi; core/cors.py, allowed_methods.

RFC 9110 (https://www.rfc-editor.org/rfc/rfc9110.txt, read 2026-11-23), section 9.1: "All general-purpose servers MUST
support the methods GET and HEAD." Section 9.3.2: "The HEAD method is identical to GET except that the server MUST NOT send
content in the response", and "The server SHOULD send the same header fields in response to a HEAD request as it would
have sent if the request method had been GET." Section 13.2.1: conditional request header fields are "usable with the
HEAD method (to keep HEAD's semantics consistent with those of GET)". FastAPI 0.115.6's APIRoute takes only the methods
it is given (fastapi/routing.py:494), where Starlette's Route adds HEAD to a GET (starlette/routing.py:244-246), so every
GET of cmapi answered HEAD with 405.
"""
from __future__ import annotations

import re

import pytest

from cmapi.core.docs import api_routes
from conftest import build_world
from test_cors import PORTAL, preflight, with_instance
from test_flow import OLA, auth

CONDITIONAL = ["/openapi.json", "/openapi.yaml", "/api/v1/metadata-keys", "/api/v1/capacity"]
# What HEAD must repeat of GET: the status and these headers (section 9.3.2), with no content.
SAME = ("etag", "cache-control", "content-length", "content-type", "www-authenticate")


def _credentials(path: str, keys) -> dict[str, str]:
    return auth(keys, "ola", **OLA) if path.startswith("/api/") else {}


def _same_answer(client, path: str, headers) -> tuple[int, dict[str, str | None]]:
    """GET and HEAD of `path` with the same request headers: HEAD has GET's status and SAME headers, and no content."""
    get, head = client.get(path, headers=headers), client.head(path, headers=headers)
    assert head.status_code == get.status_code, (path, get.status_code, head.status_code)    # never the token
    assert head.content == b"", (path, head.content[:200])
    seen = {h: get.headers.get(h) for h in SAME}
    assert {h: head.headers.get(h) for h in SAME} == seen, (path, get.status_code)
    return get.status_code, seen


@pytest.mark.parametrize("path", CONDITIONAL)
def test_head_on_a_conditional_read_is_its_get_without_content(world, path):
    client, *_, keys = world
    credentials = _credentials(path, keys)
    status, headers = _same_answer(client, path, credentials)
    etag = headers["etag"]
    assert status == 200 and etag and headers["cache-control"] and int(headers["content-length"]) > 0
    assert _same_answer(client, path, {**credentials, "If-None-Match": etag})[0] == 304
    assert _same_answer(client, path, {**credentials, "If-None-Match": "*"})[0] == 304
    assert _same_answer(client, path, {**credentials, "If-Match": '"stale"'})[0] == 412      # a problem, on HEAD too
    assert _same_answer(client, path, {**credentials, "If-Match": '"stale"', "If-None-Match": etag})[0] == 412
    assert _same_answer(client, path, {**credentials, "If-Match": etag, "If-None-Match": etag})[0] == 304


@pytest.mark.parametrize("path", ["/api/v1/metadata-keys", "/api/v1/capacity"])
def test_head_is_authorized_exactly_as_get(world, path):
    """The same route answers both methods, so HEAD has GET's sign-in and permission: 401 with WWW-Authenticate without a
    token, 403 for a caller without the permission."""
    client, *_, keys = world
    assert _same_answer(client, path, {})[0] == 401
    assert _same_answer(client, path, {"Authorization": "Bearer not-a-token"})[0] == 401
    assert _same_answer(client, path, auth(keys, "nobody", roles=[], groups=[]))[0] == 403


def test_every_get_route_answers_head_as_its_get(world):
    """Every GET route of the app, with no token, a placeholder for each path parameter: HEAD has GET's status and headers.
    A route that HEAD answers with 405 fails here, whoever added it."""
    client, *_ = world
    paths = sorted({r.path for r in api_routes(client.app) if "GET" in r.methods})
    assert len(paths) > 30, paths
    for path in paths:
        url = re.sub(r"\{[^}]+\}", "x", path)
        status, _ = _same_answer(client, url, {})
        assert status != 405, url


def test_head_is_not_an_operation_of_the_document(world):
    """HEAD is GET without content, not an operation of its own: the document lists the GETs only, and the committed
    contract is unchanged (test_api_docs.py holds the served document equal to cmapi/contract/openapi.json)."""
    client, *_ = world
    spec = client.get("/openapi.json").json()
    assert not [path for path, methods in spec["paths"].items() if "head" in methods]
    gets = [r for r in api_routes(client.app) if "GET" in r.methods]
    assert len(gets) > 30 and all("HEAD" in r.methods and "HEAD" in r.original_route.methods for r in gets)


def test_a_head_from_the_listed_portal_passes_its_preflight(test_config, tmp_path, fresh_db, keys, monkeypatch):
    """A HEAD with Authorization from another origin is preflighted (Fetch: Authorization is not a CORS-safelisted request
    header). Starlette's CORSMiddleware refuses a preflight whose method is not in allow_methods with 400."""
    d = with_instance(test_config, tmp_path, lambda i: i.update({"cors": {"allowedOrigins": [PORTAL]}}))
    with build_world(d, keys, monkeypatch) as (client, *_):
        r = preflight(client, PORTAL, method="HEAD", headers="authorization,if-none-match", path="/api/v1/capacity")
        assert r.status_code == 200, r.text
        assert "HEAD" in r.headers["access-control-allow-methods"].split(", ")
        h = client.head("/api/v1/capacity", headers={"Origin": PORTAL, **auth(keys, "ola", **OLA)})
        assert h.status_code == 200 and h.headers["access-control-allow-origin"] == PORTAL


def test_status_mismatch_keeps_authorization_out_of_failure():
    """A failed comparison names the path and the two statuses, never the request headers: they hold the bearer token."""
    from types import SimpleNamespace

    client = SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(status_code=401),
                             head=lambda *a, **kw: SimpleNamespace(status_code=405))
    with pytest.raises(AssertionError) as error:
        _same_answer(client, "/api/v1/tiers", {"Authorization": "Bearer test-marker"})
    assert "test-marker" not in str(error.value)


def test_head_enforces_each_documented_read_permission(world):
    """A signed-in caller with no role gets 403 from HEAD on every GET that declares a permission, as from the GET. An
    anonymous HEAD stops at the sign-in (test_every_get_route_answers_head_as_its_get), before most permission checks."""
    client, *_, keys = world
    headers = auth(keys, "nobody", roles=[], groups=[])
    routes = [r for r in api_routes(client.app) if "GET" in r.methods and (r.openapi_extra or {}).get("x-cmapi-permission")]
    assert len(routes) > 20, [r.path for r in routes]
    for route in routes:
        path = re.sub(r"\{[^}]+\}", "x", route.path)
        for method in ("GET", "HEAD"):
            response = client.request(method, path, headers=headers)
            assert response.status_code == 403, (method, path, response.status_code)


def test_a_head_of_the_export_exports_nothing(world, monkeypatch):
    """docs/01, "Audit": the audit log records exports. A HEAD sends no rows (RFC 9110, section 9.3.2), so it is not an
    export: no quotas.export event, and no CSV made to be dropped (9.3.2: "preferable to generating and discarding the
    content"). Its headers are the GET's, with no Content-Length: the GET streams (section 8.6). The GET still writes one."""
    import cmapi.plugins.quotas as quotas
    from cmapi.core.db.repo import AuditRepo

    client, ctx, *_, keys = world
    sorts, filtered = [], ctx.lister.filtered

    def counted(*args):
        sorts.append(args)      # at the call: the export filters and sorts every matching row there, before its 200
        return filtered(*args)

    monkeypatch.setattr(ctx.lister, "filtered", counted)
    monkeypatch.setattr(quotas, "quota_rows", lambda c, who: [])

    def exports() -> int:
        with ctx.db.session() as s:
            return sum(1 for e in AuditRepo(s).recent() if e.action == "quotas.export")

    path, headers = "/api/v1/quotas:export?sort=severity", auth(keys, "ola", **OLA)
    head = client.head(path, headers=headers)
    assert (head.status_code, head.content, exports(), sorts) == (200, b"", 0, [])
    get = client.get(path, headers=headers)
    assert get.status_code == 200 and get.text.startswith("name,") and exports() == 1 and len(sorts) == 1
    seen = ("content-type", "content-disposition", "content-length", "etag", "cache-control")
    assert {h: head.headers.get(h) for h in seen} == {h: get.headers.get(h) for h in seen}
    assert head.headers.get("content-length") is None


def test_405_lists_the_methods_of_the_resource(world):
    """RFC 9110, section 15.5.6: the Allow of a 405 lists "the target resource's currently supported methods", every route
    of the path, not the first one only (Starlette 0.41.3)."""
    client, *_ = world
    cases = [("PUT", "/api/v1/version", {"GET", "HEAD"}),
             ("HEAD", "/api/v1/clusters/CRC:probe", {"POST"}),
             ("PUT", "/api/v1/clusters/CRC/namespaces", {"GET", "HEAD", "POST"}),
             ("PUT", "/api/v1/clusters/CRC/namespaces/demo", {"GET", "HEAD", "PATCH", "DELETE"})]
    for method, path, allowed in cases:
        response = client.request(method, path)
        assert response.status_code == 405, (method, path, response.status_code)
        assert set(response.headers["allow"].split(", ")) == allowed, (method, path, response.headers["allow"])


@pytest.mark.parametrize("action", ["approve", "reject", "cancel", "retry", "revert"])
def test_a_request_action_is_post_only(world, action):
    """GET and HEAD on a request's action are 405 with Allow: POST, not a read of a request named "x:approve"; the read of
    a request still needs the sign-in, and its metric label is still the document's path."""
    from cmapi.core.observability import HTTP_REQUESTS

    client, *_ = world
    for method in ("GET", "HEAD"):
        response = client.request(method, f"/api/v1/requests/req-x:{action}")
        assert (response.status_code, response.headers.get("allow")) == (405, "POST"), (method, action)
    counted = HTTP_REQUESTS.labels("HEAD", "/api/v1/requests/{request_id}", "401")
    before = counted._value.get()
    assert client.head("/api/v1/requests/req-x").status_code == 401
    assert counted._value.get() == before + 1
    assert "/api/v1/requests/{request_id}" in client.app.openapi()["paths"]


def test_a_refused_export_is_refused_before_its_audit_and_its_200(world, monkeypatch):
    """An unknown state (422) or sort (400) is refused before the export is audited, and the sort before the stream's 200:
    it was read only while the CSV was written, after the status had gone. `newest` is the request list's order, not one of
    the quota list's (docs/01, Lists). HEAD refuses what GET refuses, the sign-in and the permission first."""
    import cmapi.plugins.quotas as quotas
    from cmapi.core.db.repo import AuditRepo
    from fastapi.testclient import TestClient

    client, ctx, *_, keys = world
    monkeypatch.setattr(quotas, "quota_rows", lambda c, who: [])
    c = TestClient(client.app, raise_server_exceptions=False)
    ola, nobody = auth(keys, "ola", **OLA), auth(keys, "nobody", roles=[], groups=[])
    cases = [("state=bogus", ola, 422), ("sort=bogus", ola, 400), ("sort=newest", ola, 400),
             ("sort=bogus", {}, 401), ("sort=bogus", nobody, 403)]
    for query, headers, status in cases:
        for method in ("GET", "HEAD"):
            response = c.request(method, f"/api/v1/quotas:export?{query}", headers=headers)
            assert response.status_code == status, (method, query, status, response.status_code)
    assert client.get("/api/v1/quotas?sort=newest", headers=ola).status_code == 400
    responses = client.get("/openapi.json").json()["paths"]["/api/v1/quotas:export"]["get"]["responses"]
    documented = {s: sorted(responses[s]["content"]["application/problem+json"]["examples"]) for s in ("400", "422")}
    assert documented == {"400": ["invalid-sort"], "422": ["validation-failed"]}, documented     # each refusal, documented
    with ctx.db.session() as s:
        assert not [e for e in AuditRepo(s).recent() if e.action == "quotas.export"]


def test_an_unhandled_failure_of_the_request_read_logs_the_documented_route(world, capsys):
    """The `unhandled` log names the route as the document and the metrics do (`{request_id}`), not with its convertor."""
    from cmapi.routers import ctx as context

    client, *_, keys = world

    def fail():
        raise RuntimeError("the request read failed")

    client.app.dependency_overrides[context] = fail
    try:
        response = client.get("/api/v1/requests/req-20261124-0001", headers=auth(keys, "ola", **OLA))
    finally:
        del client.app.dependency_overrides[context]
    assert response.status_code == 500
    logged = [line for line in capsys.readouterr().out.splitlines() if '"event": "unhandled"' in line]
    assert len(logged) == 1 and '"route": "/api/v1/requests/{request_id}"' in logged[0], logged
