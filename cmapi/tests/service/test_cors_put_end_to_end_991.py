"""A cross-origin PUT with If-Match and Idempotency-Key, end to end, and the instances that must
allow no PUT or add no CORS at all."""
from __future__ import annotations

import yaml

from cmapi.core.cors import OriginVaryCORSMiddleware
from conftest import build_world
from test_cors import PORTAL, preflight, with_instance
from test_flow import OLA, auth
from test_flow import NS
from test_namespace_subresources import LIMITS, ONE, SIZES, created

LR = f"{ONE}/limitrange"
ASKED = "authorization,content-type,idempotency-key,if-match"


def cors_world(test_config, tmp_path, keys, monkeypatch, *, write_burst: int | None = None, plugins=None, origins=(PORTAL,)):
    def change(i):
        if origins:
            i["cors"] = {"allowedOrigins": list(origins)}
        if write_burst is not None:
            i["http"] = {"rateLimits": {"write": {"perMinute": 1, "burst": write_burst}}}
    d = with_instance(test_config, tmp_path, change)
    if plugins is not None:
        (d / "plugins.yaml").write_text(yaml.safe_dump({"enabled": plugins}))
    return build_world(d, keys, monkeypatch, instance_rate_limits=write_burst is not None)


def readable(r, *exposed: str) -> None:
    """The browser hands the answer to the page: ACAO is the origin, no credentials, Vary Origin, ETag named for the page
    to read, and each header given here present and named. The contract sends the current etag of a 412 in its body
    (contract/openapi.json, PUT .../limitrange: no header on 200 or 412), which a page reads once ACAO is there."""
    assert r.headers.get("access-control-allow-origin") == PORTAL, (r.status_code, dict(r.headers))
    assert "access-control-allow-credentials" not in r.headers
    assert "origin" in {v.strip().lower() for v in r.headers.get("vary", "").split(",")}, r.headers.get("vary")
    named = {h.strip().lower() for h in r.headers["access-control-expose-headers"].split(",")}
    assert "etag" in named, named
    for h in exposed:
        assert h.lower() in named and h.lower() in r.headers, (h, r.status_code, dict(r.headers))


def test_r2_a_cross_origin_put_passes_its_preflight_and_reads_200_412_428(test_config, tmp_path, fresh_db, keys, monkeypatch):
    with cors_world(test_config, tmp_path, keys, monkeypatch) as world:
        client = world[0]
        pre = preflight(client, PORTAL, method="PUT", headers=ASKED, path=LR)
        assert pre.status_code == 200, pre.text
        assert pre.headers["access-control-allow-origin"] == PORTAL
        assert pre.headers["access-control-allow-methods"] == "DELETE, GET, HEAD, PATCH, POST, PUT"
        allowed_headers = {h.strip().lower() for h in pre.headers["access-control-allow-headers"].split(",")}
        assert set(ASKED.split(",")) <= allowed_headers, allowed_headers
        assert pre.headers["access-control-max-age"] == "600"
        assert "origin" in pre.headers["vary"].lower() and "access-control-allow-credentials" not in pre.headers
        etag = created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
        body = {"limitRange": {"container": {"max": {"memory": "6Gi"}}}}
        h = {**auth(keys, "ola", **OLA), "Origin": PORTAL}
        missing = client.put(LR + "?dryRun=true", json={"limitRange": LIMITS}, headers=h)
        assert (missing.status_code, missing.json()["code"]) == (428, "precondition-required"), missing.text
        readable(missing)
        stale = client.put(LR + "?dryRun=true", json={"limitRange": LIMITS}, headers={**h, "If-Match": '"0123456789abcdef"'})
        assert stale.status_code == 412 and stale.json()["etag"] == etag, stale.text
        readable(stale)
        ok = client.put(LR + "?dryRun=true", json=body, headers={**h, "If-Match": f'"{etag}"'})
        assert ok.status_code == 200, ok.text
        readable(ok)
        done = client.put(LR, json={**body, "justification": "r2"}, headers={**h, **auth(keys, "ola", **OLA), "If-Match": f'"{etag}"'})
        assert done.status_code == 202, done.text
        readable(done)


def test_r2_a_rate_limited_cross_origin_put_reads_429_and_retry_after(test_config, tmp_path, fresh_db, keys, monkeypatch):
    with cors_world(test_config, tmp_path, keys, monkeypatch, write_burst=1) as world:
        client = world[0]
        h = {**auth(keys, "ola", **OLA), "Origin": PORTAL, "If-Match": '"0123456789abcdef"'}
        first = client.put(LR + "?dryRun=true", json={"limitRange": LIMITS}, headers=h)
        assert first.status_code != 429, first.text
        second = client.put(LR + "?dryRun=true", json={"limitRange": LIMITS}, headers={**h, **auth(keys, "ola", **OLA)})
        assert (second.status_code, second.json()["code"]) == (429, "rate-limited"), second.text
        readable(second, "Retry-After")


def test_r2_no_put_plugin_means_no_put_anywhere(test_config, tmp_path, fresh_db, keys, monkeypatch):
    with cors_world(test_config, tmp_path, keys, monkeypatch, plugins=["namespaces", "tiers", "directory"]) as world:
        client = world[0]
        pre = preflight(client, PORTAL, method="GET", headers="authorization", path="/api/v1/capacity")
        assert pre.status_code == 200 and "PUT" not in pre.headers["access-control-allow-methods"].split(", "), pre.headers
        assert preflight(client, PORTAL, method="PUT", headers=ASKED, path=LR).status_code == 400


def test_r2_no_listed_origin_adds_no_cors_middleware(test_config, tmp_path, fresh_db, keys, monkeypatch):
    with cors_world(test_config, tmp_path, keys, monkeypatch, origins=()) as world:
        client = world[0]
        assert not [m for m in client.app.user_middleware if m.cls is OriginVaryCORSMiddleware]
        pre = preflight(client, PORTAL, method="PUT", headers=ASKED, path=LR)
        assert pre.status_code != 200 and not [k for k in pre.headers if k.startswith("access-control-")], pre.headers
