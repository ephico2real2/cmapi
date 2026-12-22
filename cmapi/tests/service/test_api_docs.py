"""The API documentation that docs/01 specifies ("API documentation: Swagger UI and ReDoc"), on the running app.

One section per defect: #127 (no CDN), #128 BUG-01 (tags and groups), #129 BUG-02 (curl samples), #130 BUG-03 (changelog),
#132 BUG-05 (ETag), #133 BUG-06 (parameters), #134 BUG-07 (docs.public). #131 BUG-04 is the CI job `api-contract`; its
part here is that the committed contract is the one the code serves.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shlex
import tarfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI, Query

import cmapi.main as main_mod
from cmapi import __version__
from cmapi.core.changelog import changelog_html, load_changelog
from cmapi.core.docs import TAG_GROUPS, DocumentedRouter, build_openapi, check_documented, plugin_routers
from cmapi.core.models import Health
from cmapi.tools.docs_assets import BUNDLES, main as docs_assets_main, pinned
from conftest import build_world

CMAPI = Path(__file__).resolve().parents[2]
CONTRACT = CMAPI / "contract" / "openapi.json"
# docs.enabled and docs.public govern each of these; /docs/redoc-start.js starts ReDoc (#235), /docs/swagger.css is
# Swagger UI's stylesheet (#556).
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json", "/openapi.yaml", "/docs/changelog", "/docs/redoc-start.js",
              "/docs/swagger.css")


@pytest.fixture
def bundles(tmp_path, monkeypatch) -> Path:
    """A static directory with the files the image holds, so /docs and /redoc have something to serve."""
    for name in ("swagger-ui/swagger-ui-bundle.js", "swagger-ui/swagger-ui.css", "swagger-ui/favicon-32x32.png",
                 "redoc/redoc.standalone.js"):
        f = tmp_path / "static" / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("/* test bundle */")
    monkeypatch.setattr(main_mod, "STATIC", tmp_path / "static")
    return tmp_path / "static"


def operations(spec: dict):
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            yield method, path, op


# ---------------------------------------------------------------- #127: the bundles of the image, never a CDN

def test_the_pages_load_only_from_this_server(bundles, test_config, fresh_db, keys, monkeypatch):
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        for page in ("/docs", "/redoc"):
            r = client.get(page)
            assert r.status_code == 200, page
            outside = re.findall(r"""(?:src|href)=["'](https?://[^"']+)""", r.text)
            assert outside == [], f"{page} loads from outside this server: {outside}"
        assert client.get("/static/swagger/swagger-ui-bundle.js").status_code == 200
        assert client.get("/static/redoc/redoc.standalone.js").status_code == 200


def test_without_the_bundles_the_pages_say_so_and_name_the_command(tmp_path, test_config, fresh_db, keys, monkeypatch):
    monkeypatch.setattr(main_mod, "STATIC", tmp_path / "absent")
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        for page in ("/docs", "/redoc"):
            r = client.get(page)
            assert r.status_code == 503 and r.headers["content-type"] == "application/problem+json", page
            assert r.json()["code"] == "docs-assets-missing" and "cmapi-tools docs-assets" in r.json()["detail"]
        assert client.get("/openapi.json").status_code == 200       # the document needs no bundle


def _npm_tarball(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@pytest.fixture
def registry():
    """A stand-in npm registry on 127.0.0.1 that serves the tarballs given to it."""
    files: dict[str, bytes] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = files.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            self.wfile.write(body or b"")

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", files
    server.shutdown()


def test_docs_assets_fetches_what_the_containerfile_pins_and_refuses_another_hash(tmp_path, registry):
    url, files = registry
    swagger = _npm_tarball({"package/swagger-ui-bundle.js": b"S", "package/swagger-ui.css": b"C", "package/favicon-32x32.png": b"F"})
    redoc = _npm_tarball({"package/bundles/redoc.standalone.js": b"R"})
    files["/swagger-ui-dist/-/swagger-ui-dist-9.9.9.tgz"] = swagger
    files["/redoc/-/redoc-8.8.8.tgz"] = redoc
    cf = tmp_path / "Containerfile"

    def write(redoc_sha: str) -> None:
        cf.write_text(f"ARG SWAGGER_UI_VERSION=9.9.9\nARG SWAGGER_UI_SHA256={hashlib.sha256(swagger).hexdigest()}\n"
                      f"ARG REDOC_VERSION=8.8.8\nARG REDOC_SHA256={redoc_sha}\n")

    write("0" * 64)
    with pytest.raises(SystemExit, match="Nothing was written"):
        docs_assets_main(["--static-dir", str(tmp_path / "s"), "--containerfile", str(cf), "--registry", url])
    assert not (tmp_path / "s").exists(), "a file was written although one hash did not match"
    write(hashlib.sha256(redoc).hexdigest())
    docs_assets_main(["--static-dir", str(tmp_path / "s"), "--containerfile", str(cf), "--registry", url])
    assert (tmp_path / "s/swagger-ui/swagger-ui-bundle.js").read_bytes() == b"S"
    assert (tmp_path / "s/redoc/redoc.standalone.js").read_bytes() == b"R"


def test_docs_assets_reads_the_real_containerfile_and_unpacks_what_it_unpacks():
    text = (CMAPI / "Containerfile").read_text()
    pins = pinned(CMAPI / "Containerfile")
    assert re.fullmatch(r"\d+\.\d+\.\d+", pins["SWAGGER_UI"][0]) and re.fullmatch(r"[0-9a-f]{64}", pins["SWAGGER_UI"][1])
    assert re.fullmatch(r"\d+\.\d+\.\d+", pins["REDOC"][0]) and re.fullmatch(r"[0-9a-f]{64}", pins["REDOC"][1])
    for _, _, _, members in BUNDLES:
        for member in members:
            assert member in text, f"the Containerfile does not unpack {member}"


# ---------------------------------------------------------------- #128 BUG-01: tags, groups, plugin versions

def test_each_tag_has_a_description_and_is_in_exactly_one_of_the_six_groups(world):
    client, *_ = world
    spec = client.get("/openapi.json").json()
    groups = spec["x-tagGroups"]
    assert [g["name"] for g in groups] == list(TAG_GROUPS) and len(TAG_GROUPS) == 6
    used = {t for _, _, op in operations(spec) for t in op["tags"]}
    described = {t["name"]: t for t in spec["tags"]}
    assert used == set(described), "a tag has operations and no description, or a description and no operation"
    for name, tag in described.items():
        assert len(tag["description"]) > 20 and tag["x-plugin-version"], name
        assert sum(name in g["tags"] for g in groups) == 1, f"{name} is not in exactly one group"
    for method, path, op in operations(spec):
        assert op.get("x-plugin-version") == described[op["x-cmapi-plugin"]]["x-plugin-version"], f"{method} {path}"


def test_a_plugin_that_is_not_included_is_not_in_the_spec():
    def router(plugin: str, group: str) -> DocumentedRouter:
        r = DocumentedRouter(plugin, prefix="/api/v1", version="1.2.3", description=f"What the {plugin} plugin does.", group=group)

        @r.read(f"/{plugin}", summary=f"Read {plugin}", permission=None, returns="The health.", response_model=Health)
        def read():
            """Reads it."""

        return r

    kept, left_out = router("alpha", "Access"), router("beta", "Admin")
    app = FastAPI(title="t", version="0")
    app.include_router(kept)
    spec = build_openapi(app, plugin_routers([kept]), "https://cmapi.test")
    assert [t["name"] for t in spec["tags"]] == ["alpha"] and spec["x-tagGroups"] == [{"name": "Access", "tags": ["alpha"]}]
    assert "/api/v1/beta" not in spec["paths"] and left_out.plugin not in json.dumps(spec)


def test_a_router_must_name_a_known_group_and_say_what_it_does():
    with pytest.raises(RuntimeError, match="group"):
        DocumentedRouter("x", version="1", description="Something that it does.", group="Miscellaneous")
    with pytest.raises(RuntimeError, match="no description"):
        DocumentedRouter("x", version="1", description=" ", group="Admin")


# ---------------------------------------------------------------- #129 BUG-02: one curl sample per operation

def _curl(source: str) -> tuple[str, str, dict[str, str], str | None]:
    """The method, URL, headers and body of a sample, read as a shell would read it ($TOKEN left as it is)."""
    words = shlex.split(source)
    assert words[0] == "curl" and words[1] == "-X", source
    method, url, headers, body, i = words[2], words[3], {}, None, 4
    while i < len(words):
        if words[i] == "-H":
            if words[i + 1] == "@$CMAPI_ARGOCD_HEADER_FILE":
                headers["Authorization"] = "Bearer sample-cluster"
            else:
                name, _, value = words[i + 1].partition(": ")
                headers[name] = value
        elif words[i] == "-d":
            body = words[i + 1]
        else:
            raise AssertionError(f"unexpected {words[i]} in {source}")
        i += 2
    return method, url, headers, body


def test_each_operation_has_one_curl_sample_that_the_app_accepts(world, tmp_path, monkeypatch):
    client, ctx, _, _, _, keys = world
    spec = client.get("/openapi.json").json()
    server = spec["servers"][0]["url"]
    token = keys.token("ada", roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-platform"])
    (tmp_path / "CRC").write_text("sample-cluster")
    monkeypatch.setattr(ctx.settings, "argocd_webhook_tokens_dir", tmp_path)
    count = 0
    for method, path, op in operations(spec):
        samples = op.get("x-codeSamples")
        assert samples and len(samples) == 1 and samples[0]["lang"] == "Shell" and samples[0]["label"] == "curl", f"{method} {path}"
        m, url, headers, body = _curl(samples[0]["source"])
        assert m == method.upper() and url.startswith(server + "/api/v1/") and "{" not in url, samples[0]["source"]
        assert ("Authorization" in headers) == bool(op.get("security")), f"{method} {path}"
        names = {p["name"] for p in op.get("parameters", [])}
        for header in ("Idempotency-Key", "If-Match"):
            # A write is refused without them; a read's If-Match is an optional condition (#590), not in its sample.
            assert (header in headers) == (header in names and method != "get"), f"{method} {path}: {header}"
        if op.get("security") == [{"ArgoClusterBearer": []}]:
            assert headers["Authorization"] == "Bearer sample-cluster"
        elif "Authorization" in headers:
            assert headers["Authorization"] == "Bearer $TOKEN"
            headers["Authorization"] = f"Bearer {token}"
        if "Idempotency-Key" in headers:
            headers["Idempotency-Key"] = str(uuid.uuid4())       # the sample's key is an example; a second run needs its own
        r = client.request(m, url[len(server):], headers=headers, content=body)
        code = r.json().get("code") if r.headers.get("content-type", "").startswith("application/problem+json") else None
        # The sample names objects that this empty world does not hold, so 404, 409 and 412 are what a real call would get.
        # What it must never get is a refusal for something the sample left out or wrote wrongly: a body that breaks a rule
        # of the instance is one (policy-violation, #349: limitRange with a named tier).
        assert r.status_code not in (400, 401, 405, 428) and code not in ("validation-failed", "idempotency-key-required",
                                                                         "precondition-required", "unauthenticated",
                                                                         "policy-violation"), \
            f"{samples[0]['source']} -> {r.status_code} {r.text[:300]}"
        count += 1
    assert count == len(list(operations(spec))) and count >= 31


def test_each_operation_shows_the_recorded_request_and_response(world):
    """The examples in the document are the samples of a run (contract/samples.json), not text written by hand."""
    from cmapi.core.docs import load_samples
    client, *_ = world
    spec = client.get("/openapi.json").json()
    samples = load_samples()
    by_id = {op["operationId"]: op for _, _, op in operations(spec)}
    assert len(samples["operations"]) >= 30
    for key, sample in samples["operations"].items():
        if ":" in key and not key.endswith(":dryRun"):
            # Another call of the operation, such as `requests_list_requests:decidedSince` (#304): docs/04 shows it, and the
            # document keeps the operation's first call as its example (add_recorded_examples).
            assert key.split(":")[0] in samples["operations"], key
            continue
        op, response = by_id[key.split(":")[0]], sample["response"]
        shown = op["responses"][str(response["status"])]["content"][response["contentType"]]["example"]
        assert shown == response["body"], key
        if "body" in sample["request"] and ":" not in key:
            media = op["requestBody"]["content"]["application/json"]
            shown = [media["example"]] if "example" in media else [e["value"] for e in media["examples"].values()]
            assert sample["request"]["body"] in shown, key
    for code, sample in samples["problems"].items():
        shown = by_id[sample["operationId"]]["responses"][str(sample["response"]["status"])]["content"]["application/problem+json"]["examples"][code]
        assert shown["value"] == sample["response"]["body"], code


# ---------------------------------------------------------------- #130 BUG-03: /docs/changelog

def test_the_changelog_page_is_served_and_says_what_is_released(world):
    client, *_ = world
    r = client.get("/docs/changelog")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert __version__ in r.text
    data = load_changelog()
    if not data["releases"]:
        assert 'id="no-release"' in r.text
    for rel in data["releases"]:
        assert f'id="v{rel["version"]}"' in r.text
    assert re.findall(r"""(?:src|href)=["'](https?://[^"']+)""", r.text) == []


def test_the_changelog_page_lists_each_change_of_each_release_and_escapes_it():
    page = changelog_html("cmapi (t)", "1.1.0", {"releases": [
        {"version": "1.0.0", "previous": None, "changes": []},
        {"version": "1.1.0", "previous": "1.0.0", "changes": [
            {"level": 3, "operation": "GET", "path": "/api/v1/requests", "text": "removed the required property 'items' <b>"},
            {"level": 1, "operation": "POST", "path": "/api/v1/x", "text": "endpoint added"}]}]})
    assert 'id="v1.0.0"' in page and "The first released contract." in page
    assert '<span class="breaking">breaking</span> <code>GET /api/v1/requests</code>' in page
    assert "&lt;b&gt;" in page and "<b>" not in page
    assert "endpoint added" in page


# ---------------------------------------------------------------- #132 BUG-05: the ETag of the documents

def test_each_document_has_a_strong_etag_and_answers_304_to_the_same_one(world):
    client, *_ = world
    tags = {}
    for path in ("/openapi.json", "/openapi.yaml"):
        r = client.get(path)
        etag = r.headers.get("etag")
        assert r.status_code == 200 and etag and re.fullmatch(r'"[0-9a-f]{32}"', etag), f"{path}: {etag}"
        assert etag == '"' + hashlib.sha256(r.content).hexdigest()[:32] + '"', "the tag is not a hash of the bytes served"
        same = client.get(path, headers={"If-None-Match": etag})
        assert same.status_code == 304 and same.content == b"" and same.headers["etag"] == etag
        assert client.get(path, headers={"If-None-Match": f'"other", W/{etag}'}).status_code == 304
        assert client.get(path, headers={"If-None-Match": "*"}).status_code == 304
        assert client.get(path, headers={"If-None-Match": '"other"'}).status_code == 200
        tags[path] = etag
    assert tags["/openapi.json"] != tags["/openapi.yaml"]
    assert yaml.safe_load(client.get("/openapi.yaml").text) == client.get("/openapi.json").json()


# ---------------------------------------------------------------- #133 BUG-06: parameters

def test_each_parameter_in_the_spec_has_a_description_and_an_example(world):
    client, *_ = world
    spec = client.get("/openapi.json").json()
    bad = [f"{method} {path}: {p['in']} {p['name']}" for method, path, op in operations(spec) for p in op.get("parameters", [])
           if not p.get("description") or not (p.get("schema", {}).get("examples") or p.get("examples") or "example" in p)]
    assert bad == []


def test_a_parameter_without_a_description_or_an_example_stops_startup():
    def app_with(**query) -> FastAPI:
        r = DocumentedRouter("x", prefix="/api/v1", version="1", description="What the x plugin does.", group="Admin")

        @r.read("/x/{thing}", summary="Read x", permission=None, returns="The health.", response_model=Health)
        def read(thing: str, limit: int = Query(default=5, **query)):
            """Reads it."""

        app = FastAPI()
        app.include_router(r)
        return app

    with pytest.raises(RuntimeError) as exc:
        check_documented(app_with(description="How many"))
    text = str(exc.value)
    assert "path parameter thing: no description" in text and "path parameter thing: no example" in text
    assert "query parameter limit: no example" in text and "query parameter limit: no description" not in text
    with pytest.raises(RuntimeError, match="query parameter limit: no description"):
        check_documented(app_with(examples=[5]))


# ---------------------------------------------------------------- #134 BUG-07: docs.public

def _config(test_config: Path, tmp_path: Path, docs: dict) -> Path:
    d = tmp_path / "config"
    d.mkdir()
    for f in test_config.iterdir():
        (d / f.name).write_text(f.read_text())
    inst = yaml.safe_load((d / "instance.yaml").read_text())
    inst["instance"]["docs"] = docs
    (d / "instance.yaml").write_text(yaml.safe_dump(inst))
    return d


def test_docs_public_false_puts_the_docs_paths_behind_a_token(bundles, test_config, tmp_path, fresh_db, keys, monkeypatch):
    with build_world(_config(test_config, tmp_path, {"public": False}), keys, monkeypatch) as (client, *_):
        token = {"Authorization": f"Bearer {keys.token('ada', roles=['cmapi-viewer'])}"}
        for path in DOCS_PATHS:
            r = client.get(path)
            assert r.status_code == 401 and r.headers.get("www-authenticate", "").startswith("Bearer"), f"{path}: {r.status_code}"
            assert r.json()["code"] == "unauthenticated"
            assert client.get(path, headers={"Authorization": "Bearer not-a-token"}).status_code == 401, path
            assert client.get(path, headers=token).status_code == 200, path
        assert client.get("/api/v1/version").status_code == 200       # the API's own public route stays public


def test_docs_are_public_by_default_and_when_public_is_true(bundles, test_config, tmp_path, fresh_db, keys, monkeypatch):
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        assert [client.get(p).status_code for p in DOCS_PATHS] == [200] * len(DOCS_PATHS)
    with build_world(_config(test_config, tmp_path, {"public": True}), keys, monkeypatch) as (client, *_):
        assert [client.get(p).status_code for p in DOCS_PATHS] == [200] * len(DOCS_PATHS)


def test_docs_enabled_false_serves_none_of_them(bundles, test_config, tmp_path, fresh_db, keys, monkeypatch):
    with build_world(_config(test_config, tmp_path, {"enabled": False}), keys, monkeypatch) as (client, *_):
        assert [client.get(p).status_code for p in DOCS_PATHS] == [404] * len(DOCS_PATHS)
        assert client.get("/api/v1/version").status_code == 200


# ---------------------------------------------------------------- #131 BUG-04: the committed contract is the served one

def test_the_committed_contract_is_the_document_this_code_serves(world):
    """cmapi/contract/openapi.json is what the CI job `api-contract` compares with the base branch, so it must be current.
    To write it again after a change to the API: CMAPI_WRITE_CONTRACT=1 with this test."""
    client, *_ = world
    served = json.dumps(client.get("/openapi.json").json(), indent=2, sort_keys=True) + "\n"
    if os.environ.get("CMAPI_WRITE_CONTRACT") == "1":
        CONTRACT.write_text(served)
    assert CONTRACT.exists(), "cmapi/contract/openapi.json is missing: run this test with CMAPI_WRITE_CONTRACT=1"
    assert CONTRACT.read_text() == served, "the API changed: run this test with CMAPI_WRITE_CONTRACT=1 and commit the file"


# ---------------------------------------------------------------- #229 BUG-57 and #230 SEC-11: ReDoc 3

def test_redoc_loads_its_bundle_as_a_module(bundles, test_config, fresh_db, keys, monkeypatch):
    """ReDoc 3's standalone bundle is an ES module (its 3.0.0 release notes). Loaded by a classic <script src>, it stops
    at import.meta and the page stays empty (#229). The page loads cmapi's start module as a module script, and the start
    module imports the bundle. No test in this repository renders the page in a browser yet: the render was done by hand
    and is in docs/reviews/2026-11-14-issue-229/, and the front door's browser check (#226) adds one."""
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        page = client.get("/redoc").text
        start = client.get("/docs/redoc-start.js")
    assert re.findall(r"<script\b[^>]*>", page) == ['<script type="module" src="/docs/redoc-start.js">']
    assert '<div id="redoc"></div>' in page
    assert "<title>cmapi (" in page and ") - reference</title>" in page
    assert start.status_code == 200 and start.headers["content-type"].startswith("text/javascript")
    assert 'import { init } from "/static/redoc/redoc.standalone.js";' in start.text


def test_redoc_starts_with_its_telemetry_off(bundles, test_config, fresh_db, keys, monkeypatch):
    """ReDoc 3 starts itself on <redoc spec-url> with no options, and its telemetry then sends each use of the page to
    https://otel.cloud.redocly.com/v1/traces (#235, measured in Chromium). The page has no such element, and cmapi's
    start module passes disableTelemetry, the option that the bundle reads as options?.disableTelemetry."""
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        page = client.get("/redoc").text
        start = client.get("/docs/redoc-start.js").text
    assert "<redoc" not in page and "spec-url" not in page
    assert redoc_options(start)["disableTelemetry"] is True


def test_the_redoc_pin_carries_the_dompurify_fix():
    """ReDoc 3.0.1 bundles DOMPurify 3.4.16, in the range of GHSA-cg2g-xh64-v4q7 (>= 3.4.4, <= 3.4.16). ReDoc 3.1.0
    bundles 3.4.17, the fix (#230). The pin is the image's and cmapi-tools docs-assets'."""
    version, sha = pinned(CMAPI / "Containerfile")["REDOC"]
    assert tuple(int(p) for p in version.split(".")) >= (3, 1, 0), f"ReDoc {version} bundles a DOMPurify with GHSA-cg2g-xh64-v4q7"
    assert re.fullmatch(r"[0-9a-f]{64}", sha)


def test_the_redoc_page_asks_no_other_host(bundles, test_config, fresh_db, keys, monkeypatch):
    """ReDoc 3 sends usage telemetry to otel.cloud.redocly.com by default and loads its logo from cdn.redoc.ly (measured
    in Chromium on the 3.1.0 bundle). docs/01: a network-limited zone may not reach another host. The start module turns
    the telemetry off (#235), and the page's policy lets the browser fetch from this server only, also when the API is
    reached without the front door. Fable's test from the review of PR #231; its telemetry line reads the start module,
    which is how this page turns the telemetry off, instead of a tag attribute."""
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        r = client.get("/redoc")
        start = client.get("/docs/redoc-start.js").text
    assert redoc_options(start).get("disableTelemetry") is True, "ReDoc's telemetry is on"
    policy = {d.split()[0]: d.split()[1:] for d in r.headers.get("content-security-policy", "").split(";") if d.strip()}
    assert policy.get("default-src") == ["'none'"], policy
    assert policy.get("connect-src") == ["'self'"], "the page may send data to another host"
    assert policy.get("script-src") == ["'self'", "'unsafe-eval'"] and policy.get("worker-src") == ["'self'", "blob:"]
    for directive, sources in policy.items():
        assert not [s for s in sources if "//" in s or s in ("*", "https:", "http:")], f"{directive} lets in another host"


def test_the_front_doors_redoc_policy_is_the_apis_own():
    """Fable's review of #231 (N1): the API sends REDOC_CSP on /redoc, and the front door sets its own policy there. A
    browser enforces both, so a front door string that differs (one more directive, one less source) could stop ReDoc's
    search workers. The nginx template's $cmapi_csp_redoc must be REDOC_CSP, character for character."""
    template = (Path(__file__).resolve().parents[3] / "cmapi-portal-ui/nginx/templates/cmapi.conf.template").read_text()
    found = re.findall(r'map \$host \$cmapi_csp_redoc \{\s*default "([^"]*)";', template)
    assert found == [main_mod.REDOC_CSP]


# ---------------------------------------------------------------- #480: the renderers' settings (the standard's S9)

def redoc_options(start: str) -> dict:
    """The options object that the start module passes to ReDoc's init (one JSON object)."""
    found = re.findall(r'^init\("/openapi\.json", (\{.*\}), document\.getElementById\("redoc"\)\);$', start, flags=re.M)
    assert len(found) == 1, start
    return json.loads(found[0])


def swagger_parameters(page: str) -> dict:
    """The "key": value lines that the /docs page passes to SwaggerUIBundle (FastAPI writes one per line)."""
    block = page.split("SwaggerUIBundle({", 1)[1].split("presets:", 1)[0]
    return {k: json.loads(v) for k, v in re.findall(r'^\s*"(\w+)": (.+),$', block, flags=re.M)}


def test_swagger_ui_is_served_with_the_settings_of_the_standard(bundles, test_config, fresh_db, keys, monkeypatch):
    """docs/reviews/2026-11-20-issue-479/implementation_plan.md, 3.1: the x- fields and the rule keywords shown, the request
    time shown, tags open and operations closed, the models one level deep and a model three, and Try it out off until
    chosen. Each is the documented option of https://swagger.io/docs/open-source-tools/swagger-ui/usage/configuration/."""
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        params = swagger_parameters(client.get("/docs").text)
    expected = {"persistAuthorization": True, "showExtensions": True, "showCommonExtensions": True,
                "displayRequestDuration": True, "docExpansion": "list", "defaultModelsExpandDepth": 1,
                "defaultModelExpandDepth": 3, "tryItOutEnabled": False,
                "requestSnippetsEnabled": True, "requestSnippets": {"defaultExpanded": False}}
    assert {k: params.get(k) for k in expected} == expected


def test_redoc_starts_with_the_options_of_the_standard(bundles, test_config, fresh_db, keys, monkeypatch):
    """Plan 3.2, in ReDoc 3's names (https://redocly.com/docs/redoc/config-migration): showExtensions, sortRequiredPropsFirst
    (2.x's requiredPropsFirst), hideDownloadButtons (2.x's hideDownloadButton), and the telemetry off. expandResponses and
    sortPropsAlphabetically were removed in ReDoc 3, so passing them would do nothing."""
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        options = redoc_options(client.get("/docs/redoc-start.js").text)
    assert options == {"disableTelemetry": True, "showExtensions": True, "sortRequiredPropsFirst": True,
                       "hideDownloadButtons": False}


# ---------------------------------------------------------------- #556 and #558: Swagger UI at phone width

def test_swagger_ui_loads_the_bundles_stylesheet_through_cmapis(bundles, test_config, fresh_db, keys, monkeypatch):
    """/docs links one stylesheet, cmapi's, which imports the bundle's first, then wraps the Extensions values (#556) and
    lets the Responses table scroll in its box (#558). The browser check of the layout is
    cmapi-portal-ui/tests/front-door.test.mjs (390 and 1440 px, every operation open); this one holds the order, since a
    rule placed before the @import would make the browser drop the import."""
    with build_world(test_config, keys, monkeypatch) as (client, *_):
        page = client.get("/docs").text
        css = client.get("/docs/swagger.css")
    assert re.findall(r'<link[^>]*rel="stylesheet"[^>]*>', page) == ['<link type="text/css" rel="stylesheet" href="/docs/swagger.css">']
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert css.text.startswith('@import url("/static/swagger/swagger-ui.css");\n')
    assert ".opblock-section > .table-container > table > tbody > tr > td:last-child {\n  overflow-wrap: anywhere;\n}" in css.text
    assert ".responses-inner {\n  overflow-x: auto;\n}" in css.text


# ---------------------------------------------------------------- #1227: `exceeded` is not a refusal by itself

def test_exceeded_is_not_an_unconditional_plan_refusal(world):
    """Since #1223 a plan on a cluster over its limit is refused only for a resource that it raises: the contract says so."""
    spec = world[0].get("/openapi.json").json()
    status = spec["components"]["schemas"]["CapacityCheck"]["properties"]["status"]
    operation = spec["paths"]["/api/v1/capacity:check"]["post"]
    for description in (status["description"], operation["description"]):
        assert "only when it raises that resource" in description, description
