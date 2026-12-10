"""#1030: a cluster ID ends with a letter or a digit, because every cluster ID is also a Kubernetes label value.

docs/05, "Cluster ID on every object", requires that a cluster ID "stays valid as an env-var prefix and as a Kubernetes label
value", and cmapi stamps it as the label cmapi.net/cluster-id on every object it writes. A label value "must be 63 characters
or less (can be empty), unless empty, must begin and end with an alphanumeric character ([a-z0-9A-Z])" (Kubernetes, "Labels
and Selectors", https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/, fetched 2026-12-08). The pattern of
#891, ^[A-Z][A-Z0-9_]{1,62}$, took `OCP_` and `QA_`, which no label can carry: such an ID loaded from clusters.yaml, and the
API server would refuse every object labelled with it. The pattern is now ^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$: still 2 to 63
characters, and exactly #891's IDs that are also label values. Migration 0020 holds the stored requests to it.
"""
from __future__ import annotations

import itertools
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from conftest import AUDIENCE, DB_URL, ISSUER, UNLIMITED, FakeGit, FakeKube, FakeValidator
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from cmapi.core.auth import Authenticator, Jwks
from cmapi.core.config import ConfigError
from cmapi.core.context import build_context
from cmapi.core.db import REQUIRED_REVISION
from cmapi.core.errors import Problem
from cmapi.core.models import CLUSTER_ID_PATTERN, ClusterId, is_cluster_id
from cmapi.core.ratelimit import RateLimiter
from cmapi.core.registry import ClusterRegistry, ImportSource, load_policies
from cmapi.main import create_app
from cmapi.settings import Settings
from test_cluster_id_891 import ADMIN, FORM, NS, ROW, import_secret, repair_sql
from test_review_h_tools_migrate import empty_schema, migrate  # noqa: F401  (empty_schema is a fixture)

ROOT = Path(__file__).resolve().parents[3]
# IDs that #891's pattern took and that no label value can be: each ends in `_`. The last is 63 characters long.
TRAILING = ("OCP_", "QA_", "A_", "OCP_GF1_", "A" + "B" * 61 + "_")
# kubernetes/apimachinery, pkg/api/validate/content/kube.go (master, fetched 2026-12-08): labelValueFmt is
# "(" + labelKeyFmt + ")?" with labelKeyFmt "([A-Za-z0-9][-A-Za-z0-9_.]*)?[A-Za-z0-9]", and LabelValueMaxLength is 63.
LABEL_VALUE = re.compile(r"(([A-Za-z0-9][-A-Za-z0-9_.]*)?[A-Za-z0-9])?")
OLD_PATTERN = re.compile(r"[A-Z][A-Z0-9_]{1,62}")       # #891's, which migration 0019 checks


def is_label_value(value: str) -> bool:
    return len(value) <= 63 and LABEL_VALUE.fullmatch(value) is not None


def candidates():
    """Every string of 1 to 4 characters over a letter, a digit, `_` and three characters a cluster ID never holds, and the
    63- and 64-character edges."""
    for n in range(1, 5):
        yield from map("".join, itertools.product("A0_a-.", repeat=n))
    for middle in ("B", "_", "1"):
        for last in ("C", "9", "_"):
            yield "A" + middle * 61 + last                # 63 characters
            yield "A" + middle * 62 + last                # 64 characters


def test_a_cluster_id_is_exactly_a_891_cluster_id_that_is_also_a_label_value():
    """The new pattern takes what #891's took, less what the API server refuses as a label value: so every ID cmapi takes
    can be stamped as cmapi.net/cluster-id, and no ID that #891 took and that a label can carry is lost."""
    for value in candidates():
        expected = OLD_PATTERN.fullmatch(value) is not None and is_label_value(value)
        assert is_cluster_id(value) is expected, value


@pytest.mark.parametrize("value", TRAILING)
def test_an_id_that_ends_in_underscore_is_no_cluster_id(value):
    assert OLD_PATTERN.fullmatch(value), "#891's pattern took it"
    assert is_cluster_id(value) is False
    with pytest.raises(ValidationError):
        TypeAdapter(ClusterId).validate_python(value)


@pytest.mark.parametrize("value", ["AB", "A1", "A_1", "A__B", "OCP_GF1", "A" + "_" * 61 + "B", "A" + "B" * 62])
def test_the_length_and_the_inner_underscores_stay(value):
    """2 to 63 characters, as before, and underscores anywhere but at the ends."""
    assert is_cluster_id(value) is True
    assert TypeAdapter(ClusterId).validate_python(value) == value


@pytest.mark.parametrize("cid", ["OCP_", "QA_"])
@pytest.mark.parametrize("form", ["mapping", "list"])
def test_clusters_yaml_stops_the_start_on_an_id_that_ends_in_underscore(tmp_path, cid, form):
    entry = {"environment": "dev"}
    clusters = {cid: entry} if form == "mapping" else [{"clusterId": cid, **entry}]
    f = tmp_path / "clusters.yaml"
    f.write_text(yaml.safe_dump({"clusters": clusters}))
    with pytest.raises(ConfigError) as e:
        load_policies(f, {"dev"})
    assert f"clusters.yaml: cluster {cid!r}: {FORM}" in str(e.value), str(e.value)


@pytest.mark.parametrize("cid", ["OCP_", "QA_"])
def test_an_import_labelled_with_an_id_that_ends_in_underscore_is_refused_before_any_client(cid):
    """A directory import is YAML that no API server has checked, so its label can end in `_`. It is refused as invalid-secret
    before any client is made, so its token is never sent, and the lookup of the ID finds no cluster."""
    built: list[str] = []

    def factory(c, *a, **k):
        built.append(c)
        return FakeKube(c)
    reg = ClusterRegistry({}, SimpleNamespace(list=lambda: [import_secret(cid)]), start_caches=False, client_factory=factory)
    reg.refresh()
    view = reg.clusters[cid].view()
    assert built == []
    assert (view["status"], view["findings"]) == ("invalid-secret", [f"label cmapi.net/cluster-id {cid!r} is no cluster ID: {FORM}"])
    assert "ending with a letter or digit" in view["findingDetails"][0]["fix"]
    with pytest.raises(Problem) as e:
        reg.get(cid)
    assert (e.value.status, e.value.code) == (404, "cluster-not-found")


class Imports(ImportSource):
    def list(self):
        return [import_secret("CRC"), import_secret("QA_")]


@pytest.fixture
def underscore_world(test_config: Path, fresh_db, keys, monkeypatch):
    """The suite's instance with CRC's import and one labelled `QA_`, which has a cluster that would answer and a folder in Git."""
    git = FakeGit()
    kubes = {cid: FakeKube(cid) for cid in ("CRC", "QA_")}
    kubes["QA_"].add_unmanaged_namespace("payments-dev")
    git.branches["main"]["clusters/QA_/namespaces/payments-dev/namespace.yaml"] = (
        "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: payments-dev\n  labels:\n    cmapi.net/managed: \"true\"\n")
    monkeypatch.setenv("CMAPI_DATABASE_URL", DB_URL)
    s = Settings(config_dir=test_config, database_url=DB_URL, git_provider="gitea", git_url="https://git.test/api/v1",
                 git_token="t", cursor_key="k", link_key="l", metrics_port=0, imports_dir=None,
                 kube_token_file=Path("/nonexistent"), kube_ca_file=Path("/nonexistent"))
    import cmapi.core.context as context_mod
    monkeypatch.setattr(context_mod, "make_provider", lambda *a, **k: git)
    monkeypatch.setattr(context_mod, "CliValidator", lambda *a, **k: FakeValidator())
    ctx = build_context(s, start_registry=False, import_source=Imports())
    built: list[str] = []

    def factory(cid, *a, **k):
        built.append(cid)
        return kubes[cid]
    ctx.registry.client_factory = factory
    ctx.registry.refresh()
    ctx.auth = Authenticator(ISSUER, AUDIENCE, Jwks(ISSUER, "https://keycloak.test/certs", fetch=lambda url: [keys.jwk]))
    ctx.limiter = RateLimiter(limits=dict(UNLIMITED))
    try:
        with TestClient(create_app(s, ctx), raise_server_exceptions=False) as client:
            yield client, built
    finally:
        ctx.registry.stop()


def test_a_path_that_names_an_id_ending_in_underscore_finds_no_cluster(underscore_world, keys):
    """Before #1030 `QA_` connected, and each of these paths answered about it. Now it is listed refused, and is 404."""
    client, built = underscore_world
    head = {"Authorization": f"Bearer {keys.token('ada', **ADMIN)}"}
    views = {v["clusterId"]: v for v in client.get("/api/v1/clusters", headers=head).json()["items"]}
    assert views["CRC"]["status"] == "connected" and views["QA_"]["status"] == "invalid-secret", views
    assert built == ["CRC"]
    for method, path, body in (("GET", "/api/v1/clusters/QA_", None),
                               ("GET", "/api/v1/clusters/QA_/namespaces/payments-dev", None),
                               ("POST", "/api/v1/clusters/QA_/namespaces?dryRun=true", NS)):
        r = client.request(method, path, headers=head, json=body)
        assert (r.status_code, r.json().get("code")) == (404, "cluster-not-found"), (method, path, r.status_code, r.text)


# --------------------------------------------------------------------------- the copies of the pattern


def test_the_kind_import_writer_takes_the_one_pattern():
    """deploy/kind-import/import-secret.py runs on the host's python3, without pydantic, so it keeps a copy of the pattern."""
    script = ROOT / "deploy/kind-import/import-secret.py"
    assert re.search(r'^CLUSTER_ID_PATTERN = r"([^"]+)"', script.read_text(), re.M)[1] == CLUSTER_ID_PATTERN
    proc = subprocess.run([sys.executable, str(script), "QA_", "https://qa.example:6443", "/nonexistent"], input="",
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode != 0 and "'QA_' is not a cluster ID" in proc.stderr, proc.stderr
    assert proc.stdout == ""


@pytest.mark.parametrize("relative", ["docs/02-technical-design-v2.md", "docs/05-requirements-baseline.md",
                                      "docs/18-configuration.md"])
def test_the_design_names_the_one_pattern(relative):
    text = (ROOT / relative).read_text()
    assert f"`{CLUSTER_ID_PATTERN}`" in text, relative
    assert "{1,62}" not in text, relative


# --------------------------------------------------------------------------- stored requests: migration 0020


def check_of(c) -> str | None:
    row = c.execute("SELECT pg_get_constraintdef(k.oid) FROM pg_constraint k JOIN pg_class t ON t.oid = k.conrelid "
                    "JOIN pg_namespace n ON n.oid = t.relnamespace WHERE n.nspname = 'mig' AND k.conname = 'ck_cr_cluster_id'"
                    ).fetchone()
    return row[0] if row else None


def test_0020_refuses_while_a_stored_request_ends_in_underscore_and_then_holds_every_row_to_the_new_form(empty_schema):  # noqa: F811
    """0019 took `QA_`. 0020 refuses, names each such ID with its count and changes nothing; 0019's check stays. Once the
    operator has moved the requests, it replaces the check, which refuses another such row. The downgrade puts 0019's back."""
    import psycopg

    def run_ok(*args):
        proc = migrate(empty_schema, *args)
        output = proc.communicate()[0]
        assert proc.returncode == 0, output[-1500:]

    run_ok("0019")
    with psycopg.connect(empty_schema, autocommit=True) as c:
        before = check_of(c)
        assert "{1,62}" in before, before
        for rid, cid in (("req-a", "QA_"), ("req-b", "QA_"), ("req-c", "OCP_"), ("req-d", "CRC")):
            c.execute(ROW, (rid, cid, f"{rid}-dev"))
        proc = migrate(empty_schema, "head")
        out = proc.communicate()[0]
        assert proc.returncode != 0 and "0020 refused, nothing changed" in out, out[-1500:]
        assert "'OCP_' (1), 'QA_' (2)" in out and "'CRC'" not in out, out[-1500:]
        assert c.execute("SELECT version_num FROM alembic_version").fetchone() == ("0019",)
        assert check_of(c) == before, "0019's check stays while 0020 refuses"

        c.execute("UPDATE change_requests SET cluster_id = rtrim(cluster_id, '_') WHERE cluster_id LIKE '%\\_'")
        run_ok("head")
        assert c.execute("SELECT version_num FROM alembic_version").fetchone() == (REQUIRED_REVISION,)
        after = check_of(c)
        assert "{0,61}[A-Z0-9]$" in after, after
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(ROW, ("req-e", "QA_", "req-e-dev"))
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("UPDATE change_requests SET cluster_id = 'CRC_' WHERE request_id = 'req-d'")
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(ROW, ("req-f", "ocp-gf1", "req-f-dev"))                  # 0019's refusals stand
        c.execute("UPDATE change_requests SET status = 'merged' WHERE request_id = 'req-d'")

        run_ok("0019", "--downgrade")
        assert c.execute("SELECT version_num FROM alembic_version").fetchone() == ("0019",)
        assert check_of(c) == before
        c.execute(ROW, ("req-e", "QA_", "req-e-dev"))                           # 0019's check takes it
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(ROW, ("req-f", "ocp-gf1", "req-f-dev"))


def test_a_run_from_0018_that_0020_refuses_stays_at_0018_and_the_guide_says_so(empty_schema):  # noqa: F811
    """Second review of PR #1045: cmapi-migrate applies every revision of a run in one transaction (migrations/env.py), so
    a run from 0018 that 0020 refuses keeps neither 0019's check nor its revision. From 0018, 0019 names only an ID of
    another form; `QA_` passes 0019, so 0020 names it only on the next run, and docs/12's query names both before the
    upgrade. The published repair refuses a new ID that ends in `_`, and the run then reaches 0020."""
    import psycopg

    def run(*args):
        proc = migrate(empty_schema, *args)
        return proc.communicate()[0], proc.returncode

    def state(c):
        return c.execute("SELECT version_num FROM alembic_version").fetchone()[0], check_of(c)

    section = " ".join((ROOT / "docs/12-existing-postgresql.md").read_text().split("- **`0020`", 1)[1]
                       .split("**Back to 0019:**", 1)[0].split())
    notes = " ".join((ROOT / "cmapi/src/cmapi/core/db/migrations/versions/0020_cluster_id_ends_alphanumeric.py")
                     .read_text().split())
    for text in (section.replace("`", ""), notes):
        assert "leaves the schema at 0019" not in text and "keeping 0019's check" not in text
        assert "0018 or earlier" in text and "without it" in text, text
    [query] = re.findall(r"```sql (.*?) ```", section)

    out, code = run("0018")
    assert code == 0, out[-1500:]
    with psycopg.connect(empty_schema, autocommit=True) as c:
        for rid, cid in (("req-a", "QA_"), ("req-b", "ocp-gf1"), ("req-c", "CRC")):
            c.execute(ROW, (rid, cid, f"{rid}-dev"))
        assert dict(c.execute(query).fetchall()) == {"QA_": 1, "ocp-gf1": 1}

        out, code = run("head")
        assert code != 0 and "0019 refused, nothing changed" in out and "'ocp-gf1' (1)" in out, out[-1500:]
        assert "'QA_'" not in out and state(c) == ("0018", None)

        c.execute("UPDATE change_requests SET cluster_id = 'OCP_GF1' WHERE cluster_id = 'ocp-gf1'")
        out, code = run("head")
        assert code != 0 and "0020 refused, nothing changed" in out and "'QA_' (1)" in out, out[-1500:]
        assert state(c) == ("0018", None), "0019's check and revision went with 0020's refusal"

        repair = repair_sql()
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(repair.replace("('ocp-gf1', 'OCP_GF1')", "('QA_', 'QB_')"))
        # The repair's BEGIN left a failed transaction: "Another ROLLBACK will be needed" (PostgreSQL 16, section 55.2.2.1).
        c.execute("ROLLBACK")
        assert c.execute("SELECT cluster_id FROM change_requests WHERE request_id = 'req-a'").fetchone() == ("QA_",)
        c.execute(repair.replace("('ocp-gf1', 'OCP_GF1')", "('QA_', 'QA')"))
        assert c.execute(query).fetchall() == []

        out, code = run("head")
        assert code == 0, out[-1500:]
        version, check = state(c)
        assert version == REQUIRED_REVISION and "{0,61}[A-Z0-9]$" in check, check
