"""#891: a cluster ID is checked where it enters cmapi, so no answer about a cluster is a 500 because of its ID.

Every answer about one cluster inherits ClusterScoped, whose cluster_id is CLUSTER_ID_PATTERN (core/models.py; docs/05,
"Cluster ID on every object": "It stays valid as an env-var prefix and as a Kubernetes label value; hyphens are rejected").
Before the fix no entry point checked that pattern. An import Secret's label cmapi.net/cluster-id was taken as any text that is
not empty (ClusterRegistry._refresh), and so was a clusters.yaml ID (_entries). A label value may hold lower case, '-' and '.'
("could contain dashes (-), underscores (_), dots (.), and alphanumerics between",
https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/, read 2026-12-07). So a cluster labelled `ocp-gf1`
was imported and connected, and each answer that a ClusterScoped model describes failed FastAPI's response validation with a
500 internal-error.

The one pattern now holds at each place an ID enters. clusters.yaml stops the start with a ConfigError that names the ID. An
import Secret whose label is no cluster ID is refused before any client is made: its status is invalid-secret, and
GET /api/v1/clusters shows its finding and fix. A path that names such an ID is 404 cluster-not-found, as for an unknown
cluster. The review of PR #1031 added the rest: token renewal skips such an import (test_token_renew_398.py), cluster-onboard
refuses such an ID at its start (test_operations_26.py), the Argo CD webhook reads no token under such a name
(test_argocd_webhook_26.py), and migration 0019 holds every stored request to the form (below).
"""
from __future__ import annotations

import re
from enum import Enum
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
from cmapi.core.models import ClusterId
from cmapi.core.ratelimit import RateLimiter
from cmapi.core.registry import ClusterRegistry, ImportSource, load_policies
from cmapi.main import create_app
from cmapi.settings import Settings
from test_review_h_tools_migrate import empty_schema, migrate  # noqa: F401  (empty_schema is a fixture)

ADMIN = dict(roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-admin"])     # unlimited: reads a cluster with no environment
NS = {"namespace": "payments-dev", "tier": "small", "labels": {"cmapi.net/team": "payments", "cmapi.net/cost-center": "cc-4410"},
      "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}, "justification": "Payments service dev namespace"}
# Label values that the API server takes and that are no cluster ID: lower case, a hyphen, and a dot.
REFUSED = ("ocp-gf1", "OCP-GF1", "OCP.GF1")
# What the refusal says of the form, in the import's finding and in clusters.yaml's ConfigError.
FORM = ("a cluster ID is 2 to 63 upper-case letters, digits or underscores, starting with a letter and ending with a letter or "
        "digit (^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$), such as OCP_GF1")


def import_secret(cid: str, name: str | None = None) -> dict:
    slug = cid.lower().replace("_", "-").replace(".", "-")
    return {"name": name or f"cmapi-cluster-{slug}", "annotations": {},
            "labels": {"cmapi.net/secret-type": "cluster", "cmapi.net/cluster-id": cid},
            "data": {"apiUrl": f"https://{slug}.example:6443", "token": f"eyJhbGciOiJSUzI1NiJ9.reader-of-{slug}.0123456789"}}


EDGES = [
    "OCP_GF1", "CRC", "KIND_CMAPI_TEST", "A1", "AB", "A__B", "A" + "B" * 62, "A" + "_" * 61 + "B",   # the form, 2 to 63
    "A", "A" + "B" * 63, "", "ocp-gf1", "OCP-GF1", "ocp_gf1", "OCP.GF1", "1OCP", "_OCP", "OCP GF1",
    "OCP_", "A_", "A" + "B" * 61 + "_",          # #1030: no label value ends in `_`
    "OCP_GF1\n",            # Python's $ matches before a final newline; the registry's check must not
    "ÖCP",             # a letter that is not ASCII
    "OCP١",            # ARABIC-INDIC DIGIT ONE, a Unicode digit
]


@pytest.mark.parametrize("value", EDGES)
def test_the_registry_checks_the_contracts_one_pattern(value):
    """The check at the entry points and ClusterScoped's pattern are one rule: each value is taken by both or by neither."""
    from cmapi.core.models import is_cluster_id         # here, so that the other tests run, and fail, on the code before #891

    try:
        TypeAdapter(ClusterId).validate_python(value)
        contract = True
    except ValidationError:
        contract = False
    assert is_cluster_id(value) is contract, value


class NotText(Enum):
    canonical = "OCP_GF1"


@pytest.mark.parametrize("value", [None, 42, ["OCP_GF1"], b"OCP_GF1", bytearray(b"OCP_GF1"), NotText.canonical])
def test_a_value_that_is_not_text_is_no_cluster_id(value):
    """Neither the registry's check nor the contract's type takes it: pydantic's lax mode decodes bytes and takes an Enum's
    value, so ClusterId is strict (review of PR #1031)."""
    from cmapi.core.models import is_cluster_id

    assert is_cluster_id(value) is False
    with pytest.raises(ValidationError):
        TypeAdapter(ClusterId).validate_python(value)


@pytest.mark.parametrize("cid", [*REFUSED, "A", "OCP_GF1\n"])
@pytest.mark.parametrize("form", ["mapping", "list"])
def test_clusters_yaml_stops_the_start_on_an_id_that_is_no_cluster_id(tmp_path, cid, form):
    entry = {"environment": "dev"}
    clusters = {cid: entry} if form == "mapping" else [{"clusterId": cid, **entry}]
    f = tmp_path / "clusters.yaml"
    f.write_text(yaml.safe_dump({"clusters": clusters}))
    with pytest.raises(ConfigError) as e:
        load_policies(f, {"dev"})
    assert f"clusters.yaml: cluster {cid!r}: {FORM}" in str(e.value), str(e.value)


def test_clusters_yaml_names_every_bad_id_with_the_other_problems(tmp_path):
    f = tmp_path / "clusters.yaml"
    f.write_text("clusters:\n  ocp-gf1: {environment: dev}\n  OCP_GF2: {environment: prod}\n  OCP_GF3: {environment: dev}\n")
    with pytest.raises(ConfigError) as e:
        load_policies(f, {"dev"})
    assert f"cluster 'ocp-gf1': {FORM}" in str(e.value)
    assert "cluster OCP_GF2: environment 'prod' is not served by this instance" in str(e.value)
    assert "OCP_GF3" not in str(e.value)


@pytest.mark.parametrize("copies", [1, 2])
def test_an_import_whose_label_is_no_cluster_id_is_refused_before_any_client(copies):
    """The refusal comes before the duplicate check and before any client: the token is never sent. One Secret is named in
    secretName; two claiming the label are named by neither, as for a duplicate cluster ID."""
    built: list[str] = []
    secrets = [import_secret("ocp-gf1", f"cmapi-cluster-ocp-gf1-{i}") for i in range(copies)]

    def factory(cid, *a, **k):
        built.append(cid)
        return FakeKube(cid)
    reg = ClusterRegistry({}, SimpleNamespace(list=lambda: secrets), start_caches=False, client_factory=factory)
    reg.refresh()
    view = reg.clusters["ocp-gf1"].view()
    assert built == []
    assert (view["status"], view["findings"]) == ("invalid-secret", [f"label cmapi.net/cluster-id 'ocp-gf1' is no cluster ID: {FORM}"])
    assert view["secretName"] == ("cmapi-cluster-ocp-gf1-0" if copies == 1 else None)
    assert "OCP_GF1" in view["findingDetails"][0]["fix"]


class Imports(ImportSource):
    def list(self):
        return [import_secret("CRC"), *map(import_secret, REFUSED)]


@pytest.fixture
def refused_world(test_config: Path, fresh_db, keys, monkeypatch):
    """The suite's instance (clusters.yaml names CRC) with CRC's import and one import for each label of REFUSED. Each
    refused label has a cluster that would answer, with the namespace payments-dev, and a folder in Git for it, so that a
    read of it that got past the registry would have something to answer with."""
    git = FakeGit()
    kubes = {cid: FakeKube(cid) for cid in ("CRC", *REFUSED)}
    for cid in REFUSED:
        kubes[cid].add_unmanaged_namespace("payments-dev")
        git.branches["main"][f"clusters/{cid}/namespaces/payments-dev/namespace.yaml"] = (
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
            yield client, ctx, built
    finally:
        ctx.registry.stop()


def test_a_cluster_labelled_with_no_cluster_id_is_listed_refused_and_answers_no_500(refused_world, keys):
    """The issue's proof: before the fix `ocp-gf1` connected and its namespace read was a 500. Now each such label is listed
    as refused with its finding and fix, no client is made for it, and every path that names it is 404 cluster-not-found,
    even where Git holds a folder for it that a read without the cluster would answer from."""
    client, ctx, built = refused_world
    head = {"Authorization": f"Bearer {keys.token('ada', **ADMIN)}"}
    listed = client.get("/api/v1/clusters", headers=head)
    assert listed.status_code == 200, listed.text
    views = {v["clusterId"]: v for v in listed.json()["items"]}
    assert views["CRC"]["status"] == "connected"
    for cid in REFUSED:
        assert views[cid]["status"] == "invalid-secret", views[cid]
        assert views[cid]["findings"] == [f"label cmapi.net/cluster-id {cid!r} is no cluster ID: {FORM}"]
        assert views[cid]["secretName"] == import_secret(cid)["name"]
        assert views[cid]["environment"] == "" and views[cid]["writes"] is False
    assert built == ["CRC"], "a refused import is never connected: its token is not sent"
    for cid in REFUSED:
        for method, path, body in (
                ("GET", f"/api/v1/clusters/{cid}", None),
                ("GET", f"/api/v1/clusters/{cid}/health", None),
                ("POST", f"/api/v1/clusters/{cid}:probe", None),
                ("GET", f"/api/v1/clusters/{cid}/namespaces/payments-dev", None),
                ("GET", f"/api/v1/clusters/{cid}/namespaces/payments-dev/quota", None),
                ("GET", f"/api/v1/clusters/{cid}/clusterroles", None),
                ("POST", f"/api/v1/clusters/{cid}/namespaces?dryRun=true", NS)):
            r = client.request(method, path, headers=head, json=body)
            assert (r.status_code, r.json().get("code")) == (404, "cluster-not-found"), (method, path, r.status_code, r.text)


# --------------------------------------------------------------------------- stored requests: migration 0019 (PR #1031)

ROW = ("INSERT INTO change_requests (request_id, instance, cluster_id, namespace, env, plugin, action, status, plan, plan_hash, "
       "requester, requester_sub, requester_kind, requester_client, requester_username) VALUES (%s, 'test', %s, %s, "
       "'dev', 'namespace', 'create', 'pr_open', '{}', 'hash', '{}', 'test', 'user', 'test', 'test')")   # one open request each


def test_the_databases_check_and_the_registrys_check_are_one_rule():
    """ck_cr_cluster_id, as the models declare it and test_models_match_migrations holds 0019 to, takes a value exactly when
    is_cluster_id does: PostgreSQL's ARE against Python's fullmatch, on the edges above."""
    import psycopg

    from cmapi.core.db.models import ChangeRequestRow
    from cmapi.core.models import is_cluster_id

    check = next(c for c in ChangeRequestRow.__table__.constraints if c.name == "ck_cr_cluster_id")
    expression = str(check.sqltext).replace("cluster_id", "%s::varchar", 1)
    with psycopg.connect(DB_URL) as c:
        taken = {v: c.execute(f"SELECT {expression}", (v,)).fetchone()[0] for v in EDGES}
    assert taken == {v: is_cluster_id(v) for v in EDGES}


def test_0019_refuses_while_a_stored_request_holds_another_form_and_then_holds_every_row_to_it(empty_schema):  # noqa: F811
    """A request recorded before #891 for `ocp-gf1` would be a 500 on its detail, on each page that holds it and on the replay
    of its key. 0019 refuses, names the ID with its count and changes nothing; once the operator has set the ID, it adds
    ck_cr_cluster_id, which refuses another such row or update. The downgrade drops it."""
    import psycopg

    def run(*args):
        proc = migrate(empty_schema, *args)
        output = proc.communicate()[0]
        return proc.returncode, output

    def check_count(c):
        return c.execute("SELECT count(*) FROM pg_constraint k JOIN pg_class t ON t.oid = k.conrelid JOIN pg_namespace n "
                         "ON n.oid = t.relnamespace WHERE n.nspname = 'mig' AND k.conname = 'ck_cr_cluster_id'").fetchone()[0]

    code, out = run("0018")
    assert code == 0, out[-1500:]
    with psycopg.connect(empty_schema, autocommit=True) as c:
        for rid, cid in (("req-a", "ocp-gf1"), ("req-b", "ocp-gf1"), ("req-c", "CRC")):
            c.execute(ROW, (rid, cid, f"{rid}-dev"))
        code, out = run("0019")
        assert code != 0 and "0019 refused, nothing changed" in out and "'ocp-gf1' (2)" in out, out[-1500:]
        assert "'CRC'" not in out
        assert c.execute("SELECT version_num FROM alembic_version").fetchone() == ("0018",) and check_count(c) == 0
        assert c.execute("SELECT request_id, cluster_id FROM change_requests ORDER BY request_id").fetchall() == [
            ("req-a", "ocp-gf1"), ("req-b", "ocp-gf1"), ("req-c", "CRC")]

        c.execute("UPDATE change_requests SET cluster_id = 'OCP_GF1' WHERE cluster_id = 'ocp-gf1'")
        code, out = run("0019")
        assert code == 0, out[-1500:]
        assert c.execute("SELECT version_num FROM alembic_version").fetchone() == ("0019",) and check_count(c) == 1
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute(ROW, ("req-d", "ocp-gf1", "req-d-dev"))
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("UPDATE change_requests SET cluster_id = 'OCP-GF1' WHERE request_id = 'req-c'")
        c.execute("UPDATE change_requests SET status = 'merged' WHERE request_id = 'req-c'")    # a row of the form updates

        code, out = run("0018", "--downgrade")
        assert code == 0, out[-1500:]
        assert check_count(c) == 0
        c.execute(ROW, ("req-d", "ocp-gf1", "req-d-dev"))                                       # 0018's schema takes it



def repair_sql() -> str:
    """The repair that docs/12, "0019", publishes: its sql block, else (before the second review) its one inline UPDATE."""
    guide = (Path(__file__).resolve().parents[3] / "docs/12-existing-postgresql.md").read_text()
    section = guide.split("- **`0019`", 1)[1].split("**Back to 0018:**", 1)[0]
    blocks = re.findall(r"```sql\n(.*?)\n\s*```", section, re.S)
    if blocks:
        [block] = blocks
        return block
    inline = re.search(r"`(UPDATE change_requests [^`]+)`", section)[1]
    return inline.replace("<ID>", "OCP_GF1").replace("<old>", "ocp-gf1")


def test_the_published_0019_repair_moves_a_request_with_its_holds_and_notices(empty_schema):  # noqa: F811
    """Second review of PR #1031: docs/12's repair, run as published on 0018's schema. A request recorded for `ocp-gf1` keeps
    its capacity on its cluster only if its holds move with it: ReservationRepo.active reads holds by cluster ID, and
    reacquire copies a released hold's. Its expiry notices move too, or the expiry check sends them again. Another
    cluster's rows stay, and 0019 then succeeds."""
    import psycopg

    proc = migrate(empty_schema, "0018")
    output = proc.communicate()[0]
    assert proc.returncode == 0, output[-1500:]
    hold = ("INSERT INTO capacity_reservations (reservation_id, request_id, cluster_id, namespace, cpu, memory, pods, expires_at, "
            "released_at, released_why) VALUES (%s, %s, %s, %s, 1, 0, 0, now() + interval '1 hour', %s, %s)")
    notice = "INSERT INTO expiration_notices (cluster_id, namespace, expires_at, threshold_days) VALUES (%s, %s, '2026-12-31', 7)"
    with psycopg.connect(empty_schema, autocommit=True) as c:
        c.execute(ROW, ("req-held", "ocp-gf1", "held-dev"))
        c.execute(ROW, ("req-other", "CRC", "other-dev"))
        c.execute(hold, ("00000000-0000-4000-8000-000000000001", "req-held", "ocp-gf1", "held-dev", None, None))
        c.execute(hold, ("00000000-0000-4000-8000-000000000002", "req-held", "ocp-gf1", "held-dev", "2026-12-01", "expired"))
        c.execute(hold, ("00000000-0000-4000-8000-000000000003", "req-other", "CRC", "other-dev", None, None))
        c.execute(notice, ("ocp-gf1", "held-dev"))
        c.execute(repair_sql())
        assert c.execute("SELECT request_id, cluster_id FROM change_requests ORDER BY 1").fetchall() == [
            ("req-held", "OCP_GF1"), ("req-other", "CRC")]
        assert c.execute("SELECT request_id, cluster_id FROM capacity_reservations ORDER BY reservation_id").fetchall() == [
            ("req-held", "OCP_GF1"), ("req-held", "OCP_GF1"), ("req-other", "CRC")]
        assert c.execute("SELECT cluster_id FROM expiration_notices").fetchall() == [("OCP_GF1",)]
    proc = migrate(empty_schema, "head")
    output = proc.communicate()[0]
    assert proc.returncode == 0, output[-1500:]


@pytest.mark.parametrize("relative", ["docs/12-existing-postgresql.md",
                                      "cmapi/src/cmapi/core/db/migrations/versions/0019_request_cluster_id.py"])
def test_the_0019_recovery_covers_an_atomic_rollback_and_claims_no_history_it_did_not_read(relative):
    """Second review of PR #1031: deploy/release-crc.sh upgrades with --atomic and a 10-minute wait, after which nothing
    starts the new pods again, so the recovery says to rerun the upgrade; and no text claims every deployment's history."""
    root = Path(__file__).resolve().parents[3]
    release = (root / "deploy/release-crc.sh").read_text()
    assert "RELEASE_ATOMIC:-true" in release and "--wait --timeout 10m" in release
    text = " ".join((root / relative).read_text().split())
    assert "After an atomic Helm rollback" in text and "correct the data and rerun the upgrade" in text
    assert "No deployment of this repository has had such an ID" not in text
    assert "must check its own request history" in text

# --------------------------------------------------------------------------- what the docs say of a label (PR #1031)

def test_an_empty_label_is_no_import_and_a_refused_label_is_listed_with_its_finding():
    """docs/02 and docs/18: discovery leaves out an import Secret whose label cmapi.net/cluster-id is missing or empty, as
    before #891, and refuses, and lists, one whose label is text of another form. Neither has a client made."""
    empty, missing, refused = import_secret("CRC", "empty"), import_secret("CRC", "missing"), import_secret("ocp-gf1")
    empty["labels"]["cmapi.net/cluster-id"] = ""
    del missing["labels"]["cmapi.net/cluster-id"]
    reg = ClusterRegistry({}, SimpleNamespace(list=lambda: [empty, missing, refused]), start_caches=False,
                          client_factory=lambda *a, **k: pytest.fail("no client is made for any of them"))
    reg.refresh()
    assert [(st.cluster_id, st.status) for st in reg.snapshots()] == [("ocp-gf1", "invalid-secret")]



def test_the_guides_scope_the_check_to_changerequest_and_name_how_clusters_yaml_points_at_an_entry(tmp_path):
    """Second review of PR #1031: 0019 holds the clusterId of a ChangeRequest response; the events and approval-status
    answers about a request carry none. A clusters.yaml list entry whose clusterId is not text is named by its index, and a
    text ID of another form by its value, so docs/02 says "the offending key or list entry"."""
    from cmapi.core.models import ApprovalStatus, RequestEvents

    for response in (ApprovalStatus, RequestEvents):
        assert "clusterId" not in response.model_json_schema()["properties"]
    f = tmp_path / "clusters.yaml"
    f.write_text("clusters:\n  - clusterId: 42\n    environment: dev\n  - clusterId: ocp-gf1\n    environment: dev\n")
    with pytest.raises(ConfigError) as e:
        load_policies(f, {"dev"})
    assert "clusters[0]" in str(e.value) and f"cluster 'ocp-gf1': {FORM}" in str(e.value)
    docs = Path(__file__).resolve().parents[3] / "docs"
    for name, phrase in [("02-technical-design-v2.md", "identifies the offending key or list entry"),
                         ("02-technical-design-v2.md", "the `clusterId` of a ChangeRequest response made from it"),
                         ("12-existing-postgresql.md", "returning it in a ChangeRequest response failed validation"),
                         ("16-data-model.md", "its `clusterId` satisfies the ChangeRequest response's pattern")]:
        assert phrase in " ".join((docs / name).read_text().split()), (name, phrase)
