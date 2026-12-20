"""Second pass on 53c0340: each test asserts the correct outcome."""
from __future__ import annotations

import base64
import json
import os
import pathlib
import subprocess
import sys
import threading
import time

import psycopg
import pytest
from sqlalchemy import text

from cmapi.core.cluster_tokens import ISSUER_IDENTITY, ReaderGrant
from cmapi.core.db.repo import JobRepo, LeaseLost
from cmapi.core.identity.claims import Person
from cmapi.core.identity.directory import CachedDirectory, InMemoryDirectory
from cmapi.core.registry import DirImportSource, token_expiry
from cmapi.worker import Worker
from conftest import DB_URL
from test_crc_reader_import_398 import CA, fixture_token
from test_flow import AMY, NS, OLA, auth, run_jobs
from test_review_d_delivery import run_until, status, run_until_merged
from test_review_e_recovery import lease_expired

ROOT = pathlib.Path(__file__).resolve().parents[3]


def argocd(ctx, **k):
    ctx.delivery = type(ctx.delivery)(mode="argocd", poll_seconds=0, **k)


def app(revision, sync="Synced", resources=None, op=None):
    return {"status": {"sync": {"status": sync, "revision": revision}, "health": {"status": "Healthy"}, "resources": resources or [],
                       "operationState": op or {"phase": "Succeeded"}}}


def argo_applied(git, kube):
    """What Argo CD would do with main: apply every object, and report each one in status.resources."""
    import yaml
    res = []
    for p, t in git.branches["main"].items():
        if p.endswith(".yaml"):
            for d in yaml.safe_load_all(t):
                kube.apply(d)
                res.append({"kind": d["kind"], "name": d["metadata"]["name"], "namespace": d["metadata"].get("namespace"), "status": "Synced"})
    return res


# ------------------------------------------------------------------ C8: what ships on CRC
def test_argocd_delete_ends_when_the_namespace_is_gone_without_any_cmapi_call(world):
    """docs: 'in argocd delivery the confirmation happens in Argo CD and the worker observes it'."""
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h)
    argocd(ctx)
    run_until_merged(ctx)
    res = argo_applied(git, kube)
    kube.get = lambda path, params=None: app(git.heads["main"], resources=res)
    run_jobs(ctx)
    etag = client.get("/api/v1/clusters/CRC/namespaces/payments-dev", headers=h).json()["etag"]
    rid = client.delete("/api/v1/clusters/CRC/namespaces/payments-dev", headers={**auth(keys, "ola", **OLA), "If-Match": etag}).json()["requestId"]
    client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, "amy", **AMY))
    run_jobs(ctx)
    assert status(client, keys, rid)["status"] == "awaiting_prune"
    kube.delete("Namespace", None, "payments-dev")           # the operator confirmed in Argo CD; Argo CD pruned it
    w = Worker(ctx, "w")
    for _ in range(3):
        lease_expired(ctx)
        w.run_one()
    v = status(client, keys, rid)
    assert v["status"] == "synced", f"{v['status']}: the namespace is gone and the request holds its lock"


def test_argocd_later_merge_does_not_fail_an_earlier_request(world):
    """status.sync.revision is the head of main: one more merge and it never equals this request's merge sha."""
    client, ctx, git, kube, validator, keys = world
    rid = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA)).json()["requestId"]
    assert run_until_merged(ctx) == "watch_sync"
    argocd(ctx, sync_timeout_seconds=0)
    res = argo_applied(git, kube)
    git.branches["main"]["README.md"] = "another request merged after this one\n"
    later = git._sha("main")
    git.commits.append(f"{later[:8]} later")
    kube.get = lambda path, params=None: app(later, resources=res)
    time.sleep(0.01)
    lease_expired(ctx); Worker(ctx, "w").run_one()
    v = status(client, keys, rid)
    assert v["status"] == "synced", (v["status"], v["events"][-1]["note"])


def test_argocd_another_namespaces_pending_prune_does_not_fail_this_request(world):
    """One root Application: a namespace waiting for Prune=confirm leaves the whole Application OutOfSync."""
    client, ctx, git, kube, validator, keys = world
    rid = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA)).json()["requestId"]
    assert run_until_merged(ctx) == "watch_sync"
    argocd(ctx, sync_timeout_seconds=0)
    import yaml
    res = [{"kind": "Namespace", "name": "old-team", "status": "OutOfSync", "requiresPruning": True}]
    for p, t in git.branches["main"].items():
        if p.endswith(".yaml"):
            for d in yaml.safe_load_all(t):
                kube.apply(d)
                res.append({"kind": d["kind"], "name": d["metadata"]["name"], "namespace": d["metadata"].get("namespace"), "status": "Synced"})
    kube.get = lambda path, params=None: app(git.heads["main"], sync="OutOfSync", resources=res,
                                             op={"phase": "Running", "message": "waiting for pruning confirmation of /Namespace/old-team"})
    time.sleep(0.01)
    lease_expired(ctx); Worker(ctx, "w").run_one()
    v = status(client, keys, rid)
    assert v["status"] == "synced", (v["status"], v["events"][-1]["note"][:160])


def _merged_with_app(client, ctx, git, kube, keys, **k):
    rid = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA)).json()["requestId"]
    assert run_until_merged(ctx) == "watch_sync"
    argocd(ctx)
    return rid, argo_applied(git, kube)


def test_argocd_own_object_out_of_sync_keeps_waiting(world):
    client, ctx, git, kube, validator, keys = world
    rid, res = _merged_with_app(client, ctx, git, kube, keys)
    res[0]["status"] = "OutOfSync"
    kube.get = lambda path, params=None: app(git.heads["main"], resources=res)
    lease_expired(ctx); Worker(ctx, "w").run_one()
    assert status(client, keys, rid)["status"] == "merged"


def test_argocd_on_a_revision_before_the_merge_keeps_waiting(world):
    client, ctx, git, kube, validator, keys = world
    rid, res = _merged_with_app(client, ctx, git, kube, keys)
    kube.get = lambda path, params=None: app("a" * 40, resources=res)
    lease_expired(ctx); Worker(ctx, "w").run_one()
    assert status(client, keys, rid)["status"] == "merged"


# ------------------------------------------------------------------ C3: a stale worker's side effects
def test_a_stale_open_pr_does_not_close_the_pr_the_live_worker_owns(world):
    client, ctx, git, kube, validator, keys = world
    rid = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA)).json()["requestId"]
    real = git.read_folder
    done = {}

    def paused(*a, **k):
        out = real(*a, **k)
        if not done:
            done["x"] = 1
            lease_expired(ctx)                    # the first worker is paused past its lease here
            assert Worker(ctx, "w2").run_one()    # the second opens the PR and commits pr_open
        return out
    git.read_folder = paused
    Worker(ctx, "w1").run_one()
    git.read_folder = real
    v = status(client, keys, rid)
    # Since #286 the first job is push_branch: the live worker pushed the branch and queued open_pr; the stale one, resumed,
    # adopted that push and committed nothing over the new owner's claim.
    assert v["status"] == "approved" and git.pushes == [f"cmapi/CRC/{rid}"] and not git.prs, (v["status"], git.pushes, git.prs)
    with ctx.db.session() as s:
        assert s.execute(text("select count(*) from jobs where kind='open_pr' and done_at is null")).scalar() == 1


def test_lease_lost_in_the_failure_path_does_not_escape_run_one(world):
    client, ctx, git, kube, validator, keys = world
    client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    real = git.read_folder

    def paused_then_fail(*a, **k):
        lease_expired(ctx)
        with ctx.db.session() as s:
            JobRepo(s).claim("w2")
        raise RuntimeError("the Git call failed after the pause")
    git.read_folder = paused_then_fail
    Worker(ctx, "w1").run_one()                   # must log lease_lost, not raise
    git.read_folder = real
    with ctx.db.session() as s:                   # and record nothing over the new owner's claim
        row = s.execute(text("select locked_by, locked_until, last_error from jobs where kind='push_branch'")).one()
    assert row[0] == "w2" and row[1] is not None and row[2] is None, row


def test_a_stale_worker_does_not_merge(world):
    """The commit is fenced; the merge happens before the commit. A pause before it must not reach the Git host."""
    client, ctx, git, kube, validator, keys = world
    client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    assert run_until(ctx, "pr_checks") == "pr_checks"
    real_validate, real_merge = validator.validate, git.merge
    merges = []
    git.merge = lambda *a: merges.append(a) or real_merge(*a)

    def paused(*a, **k):
        lease_expired(ctx)
        with ctx.db.session() as s:
            JobRepo(s).claim("w2")
        return real_validate(*a, **k)
    validator.validate = paused
    Worker(ctx, "w1").run_one()
    assert merges == [], "a worker that lost its lease merged"


def test_the_same_worker_id_reclaiming_is_still_a_new_lease(world):
    """A container restart in one pod keeps CMAPI_WORKER_ID = the pod name: only the generation tells the two apart."""
    client, ctx, git, kube, validator, keys = world
    client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    with ctx.db.session() as s:
        j = JobRepo(s).claim("pod-1"); gen, jid = j.lease_generation, j.job_id
    lease_expired(ctx)
    with ctx.db.session() as s:
        s.execute(text("update jobs set locked_until = now() + interval '1 hour' where job_id <> :j"), {"j": jid})
        assert JobRepo(s).claim("pod-1").job_id == jid
    with ctx.db.session() as s:
        with pytest.raises(LeaseLost):
            JobRepo(s).assert_lease(jid, "pod-1", gen)


def test_a_hung_handler_does_not_hold_the_lease_for_ever(world, monkeypatch):
    client, ctx, git, kube, validator, keys = world
    import cmapi.worker as wm
    monkeypatch.setattr(wm, "LEASE_SECONDS", 1)
    monkeypatch.setattr(wm, "MAX_JOB_SECONDS", 2, raising=False)
    client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    with ctx.db.session() as s:
        s.execute(text("update jobs set locked_until = now() + interval '1 hour' where kind='approval_timeout'"))
    release = threading.Event()
    started = threading.Event()
    real = git.read_folder

    def hang(*a, **k):
        started.set()
        release.wait(8)
        raise RuntimeError("released")
    git.read_folder = hang
    t = threading.Thread(target=lambda: Worker(ctx, "w1").run_one(), daemon=True)
    t.start()
    started.wait(5)
    
    claimed = None
    deadline = time.time() + 6
    while time.time() < deadline and claimed is None:
        with ctx.db.session() as s:
            j = JobRepo(s).claim("w2", 60)
            claimed = j.job_id if j else None
        time.sleep(0.2)
    release.set()
    t.join(10)
    git.read_folder = real
    assert claimed is not None, "a wedged handler keeps renewing its lease: no other worker can ever take the job"


# ------------------------------------------------------------------ C4: the prune
def _awaiting(ctx, client, keys, mode="argocd"):
    if mode == "argocd":
        ctx.delivery = type(ctx.delivery)(mode="argocd", poll_seconds=0)
    client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    with ctx.db.session() as s:
        s.execute(text("update change_requests set status='awaiting_prune', action='delete'"))
        rid = s.execute(text("select request_id from change_requests")).scalar()
        JobRepo(s).enqueue("prune", request_id=rid, cluster_id="CRC")
        s.execute(text("delete from jobs where kind in ('push_branch', 'open_pr')"))
    return rid


def _pending(ctx):
    with ctx.db.session() as s:
        return s.execute(text("select count(*) from jobs where kind='prune' and done_at is null")).scalar()


# A failing read, a cluster gone from the config, a 403 and a bug were "waits" in this pass's first draft (the job
# never exhausted, the request never left awaiting_prune). The converged contract bounds them: each ends in
# sync_failed with the reason, and :retry enqueues the prune again. test_second_pass_converged holds those tests.


def test_an_unmanaged_namespace_at_prune_leaves_a_way_out(world):
    client, ctx, git, kube, validator, keys = world
    rid = _awaiting(ctx, client, keys)
    kube.add_unmanaged_namespace("payments-dev")
    lease_expired(ctx); Worker(ctx, "w").run_one()
    v = status(client, keys, rid)
    assert v["status"] == "sync_failed", f"{v['status']}, no job left and no transition out: the name is locked for ever"


# ------------------------------------------------------------------ C2: the private submitter
def test_dry_run_on_behalf_of_works(world):
    client, ctx, git, kube, validator, keys = world
    ctx.pipeline.directory = CachedDirectory(InMemoryDirectory([Person(username="jane", email="jane@ephico2real.com", sub="sub-jane")]))
    bot = dict(roles=["cmapi-automation"], groups=[], sub="sub-bot")
    r = client.post("/api/v1/clusters/CRC/namespaces?dryRun=true", json={**NS, "onBehalfOf": "jane"}, headers=auth(keys, "bot-user", **bot))
    assert r.status_code == 200, r.text[:300]
    assert "sub-bot" not in r.text


# ------------------------------------------------------------------ C5: migrations
BASE = DB_URL.split("?")[0]


def _schema(name):
    return f"{BASE}?options=-csearch_path%3D{name}"


@pytest.fixture
def schema():
    c = psycopg.connect(BASE, autocommit=True)
    c.execute("DROP SCHEMA IF EXISTS sp CASCADE"); c.execute("CREATE SCHEMA sp")
    yield _schema("sp")
    c.execute("DROP SCHEMA sp CASCADE"); c.close()


def migrate(url, *args, timeout=60):
    return subprocess.run([sys.executable, "-c", "import sys; from cmapi.core.db.migrate import run; run(sys.argv[1:])", *args],
                          env={**os.environ, "CMAPI_DATABASE_URL": url, "PYTHONPATH": str(ROOT/"cmapi/src"), "PYTHONDONTWRITEBYTECODE": "1"},
                          capture_output=True, text=True, timeout=timeout)


def test_rollback_image_init_container_on_a_newer_schema_starts(schema):
    """A later release migrated; the owner rolls back. /readyz says 'a newer revision counts as past': so must the init.

    The later release's revision is the number after this code's newest. The test wrote '0004' when that was newer than the
    head; once 0004, 0005 and 0006 existed it named a known, older revision, and the init re-ran 0006 on a schema that
    already had its table (#302)."""
    from cmapi.core.db import REQUIRED_REVISION
    assert migrate(schema, "head").returncode == 0
    c = psycopg.connect(BASE, autocommit=True)
    c.execute("update sp.alembic_version set version_num=%s", (f"{int(REQUIRED_REVISION) + 1:04d}",))
    r = migrate(schema, "head")
    c.close()
    assert r.returncode == 0, r.stderr.strip().splitlines()[-1][:200]


def test_migrate_gives_up_behind_a_long_transaction_instead_of_stalling_every_reader(schema):
    """ALTER TABLE waits for ACCESS EXCLUSIVE behind an old worker's open transaction; every later reader queues behind it,
    until the migrator gives up at its lock_timeout and exits non-zero, so that the initContainer tries again."""
    assert migrate(schema, "0002").returncode == 0
    old = psycopg.connect(_schema("sp")); old.execute("select * from jobs limit 1")      # an old pod's open transaction
    # Connected first: once the migrator has queued, the reader only sends its query, well inside the 2 s (#615).
    r = psycopg.connect(_schema("sp"), autocommit=True); r.execute("set statement_timeout='1000ms'")
    p = subprocess.Popen([sys.executable, "-c", "from cmapi.core.db.migrate import run; run(['head'])"],
                         env={**os.environ, "CMAPI_DATABASE_URL": schema, "PYTHONPATH": str(ROOT/"cmapi/src"), "PYTHONDONTWRITEBYTECODE": "1", "CMAPI_MIGRATE_LOCK_TIMEOUT": "2s"},
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        # Probe once the migrator's ACCESS EXCLUSIVE on jobs is queued (pg_locks.granted: "false if lock is awaited"), not
        # after a fixed sleep: a slow start would probe before it and measure nothing (#615).
        deadline = time.monotonic() + 60
        while not old.execute("select count(*) from pg_locks where relation = 'sp.jobs'::regclass and mode = 'AccessExclusiveLock' "
                              "and not granted and database = (select oid from pg_database where datname = current_database())"
                              ).fetchone()[0]:
            assert time.monotonic() < deadline and p.poll() is None, "the migrator never queued for the table"
            time.sleep(0.05)
        blocked = False
        try:
            r.execute("select count(*) from jobs").fetchone()
        except psycopg.errors.QueryCanceled:
            blocked = True
        try:
            out, exited = p.communicate(timeout=8)[0], True          # communicate drains the pipe; wait() would not
        except subprocess.TimeoutExpired:
            out, exited = "", False
    finally:
        if p.poll() is None:
            p.kill(); p.communicate()
        r.close(); old.rollback(); old.close()                      # before the fixture's DROP SCHEMA, which needs jobs
    print(f"[measure] migrate behind an open transaction: a reader blocked={blocked}, migrate exited within 10 s={exited}")
    assert exited, "migrate waits for ever, and every query on the table queues behind it"
    assert blocked, "a reader did not queue behind the migrator's ACCESS EXCLUSIVE"
    failed = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    assert p.returncode != 0 and [(e["event"], e["sqlstate"]) for e in failed] == [("migrate_failed", "55P03")], out[-800:]


def test_a_migration_that_fails_leaves_the_last_good_revision_and_the_lock_free(schema):
    assert migrate(schema, "0002").returncode == 0
    c = psycopg.connect(BASE, autocommit=True)
    c.execute("alter table sp.jobs add column lease_generation text")    # 0003 will collide with this
    r = migrate(schema, "head")
    assert r.returncode != 0
    assert c.execute("select version_num from sp.alembic_version").fetchone()[0] == "0002"
    assert c.execute("select count(*) from pg_locks where locktype='advisory' and objid=727364 and granted "
                     "and database = (select oid from pg_database where datname = current_database())").fetchone()[0] == 0
    c.close()


def test_migrate_twice_is_a_no_op(schema):
    assert migrate(schema, "head").returncode == 0
    r = migrate(schema, "head")
    assert r.returncode == 0 and [json.loads(line)["applied"] for line in r.stdout.splitlines()] == [[]], r.stdout


# ------------------------------------------------------------------ C8, C9: charts and scripts
import shutil, stat, yaml
DIG = "sha256:" + "a" * 64
CHART, CRC = ROOT/"deploy/helm/cmapi", ROOT/"deploy/environments/crc.yaml"


def helm(*a):
    return subprocess.run(["helm", "template", "cmapi", str(CHART), "-n", "cmapi", *a], capture_output=True, text=True)


def test_the_policy_can_contain_argo_cds_controller():
    who = "system:serviceaccount:cmapi-argocd:argocd-application-controller"
    r = helm("-f", str(CRC), "--set", f"cmapi.digest={DIG}", "--set", f"cmapi_portal.digest={DIG}", "--set", "trustedCA.certificates=x", "--set", "delivery.mode=argocd", "--set", "delivery.hubDeliverer.enabled=false",
             "--set", f"argocd.controllerServiceAccount={who}", "--set", "argocd.namespace=cmapi-argocd")
    assert r.returncode == 0, r.stderr
    docs = [d for d in yaml.safe_load_all(r.stdout) if d]
    vap = [d for d in docs if d["kind"] == "ValidatingAdmissionPolicy"]
    assert vap and who in vap[0]["spec"]["matchConditions"][0]["expression"]
    assert not [d for d in docs if d["kind"] in ("ClusterRole", "ClusterRoleBinding")], "no write identity for cmapi itself"


# The test that read one Application per namespace pinned the name cluster-configs-CRC-payments-dev, which the API
# server refuses (upper case): removed in the third pass; test_third_pass_fixes holds the one with the real rule.


def test_docs_sign_in_for_the_bot_carries_the_client_secret():
    # The recipe moved from docs/04 to docs/15 when docs/04 became the samples of a run: the same check, on the same recipe.
    text_ = (ROOT/"docs/15-keycloak-integration.md").read_text()
    block = text_[text_.index("client_id=cmapi-automation"):][:200]
    assert "client_secret" in block, "401 unauthorized_client on real Keycloak 26.6.4"


def test_secrets_survive_namespace_deletion_by_reading_the_keycloak_copy():
    assert 'lookup "v1" "Secret" $r.namespace "cmapi-realm-secrets"' in (CHART/"templates/secrets.yaml").read_text()


STUB = r"""#!/usr/bin/env bash
echo "$(basename "$0") $*" >> "$STUBLOG"
case "$(basename "$0")" in
  podman)
    # build records the GIT_COMMIT build-arg; run (the stamp check) and oc exec read it back, as the real image would
    if [ "$1" = build ]; then for a in "$@"; do case "$a" in GIT_COMMIT=*) printf '%s' "${a#GIT_COMMIT=}" > "$STATE/commit" ;; esac; done; fi
    [ "$1" = push ] && touch "$STATE/pushed.$(date +%s%N)" && touch "$STATE/image"
    # a run of a registry image by digest reads the registry's stamp (registry-commit, when a test set one)
    if [ "$1" = run ]; then case "$*" in *@sha256:*) cat "$STATE/registry-commit" 2>/dev/null || cat "$STATE/commit" ;; *) cat "$STATE/commit" ;; esac; fi ;;
  helm)
    case "$1" in
      status) echo '{"info":{"status":"deployed"},"manifest":"kind: Deployment\nmetadata: {name: cmapi-api, namespace: cmapi}"}' ;;
      template) printf 'kind: Deployment\nmetadata: {name: cmapi-api, namespace: cmapi}\n' ;;
    esac ;;
  oc)
    case "$*" in
      "get ns cmapi --ignore-not-found -o name"|"get imagestream.image.openshift.io cmapi "*) echo "$2/$3" ;;
      "whoami") echo admin ;; "whoami -t") echo tok ;;
      get\ istag*jsonpath*) echo sha256:$(printf 'b%.0s' {1..64}) ;;
      get\ istag*) [ -e "$STATE/image" ] || exit 1 ;;
      get\ secret\ keycloak-tls*) printf '%s' "-----BEGIN CERTIFICATE-----" | base64 ;;
      get\ cm*) echo "-----BEGIN CERTIFICATE-----" ;;
      "get configmap kube-root-ca.crt"*) printf '%s' "$TEST_READER_CA" ;;
      "create token cmapi-reader -n cmapi-system --duration=168h") printf '%s\n' "$TEST_READER" ;;
      "create token cmapi-issuer -n cmapi-system --duration=168h") printf '%s\n' "$TEST_ISSUER" ;;
      *"--field-manager=crc-issuer-import.sh"*" -f -"*) cat > "$STATE/issuer.json"; case "$*" in *jsonpath*) printf uid-issuer;; esac ;;
      # The issuer's baseline, one document at a time (deploy/kind-import/apply-in-order.sh): none there yet, so each is created,
      # its kind kept in order, and the answer carries what the receipt records.
      "get -f - --ignore-not-found -o name") grep -q Deployment && echo deployment/cmapi-api ;;
      "create --field-manager=kubectl -f - -o jsonpath="*) d=$(cat); k=$(printf '%s\n' "$d" | sed -n 's/^kind: //p')
        n=$(printf '%s\n' "$d" | sed -n 's/^metadata: {name: \([a-z-]*\).*/\1/p')
        printf '%s\n' "$k" >> "$STATE/issuer-baseline"; : > "$STATE/update.$k.$n"
        printf '%s|%s|%s|uid-%s' "$k" "$(printf '%s\n' "$d" | sed -n 's/^metadata: {.*namespace: \([a-z-]*\).*/\1/p')" "$n" "$k" ;;
      # Then the handover (#1099): a created object's metadata holds the create's Update entry of the manager until the patch.
      "get -f - --show-managed-fields -o jsonpath={.items[0].metadata}") d=$(cat)
        o=$(printf '%s\n' "$d" | sed -n 's/^kind: //p').$(printf '%s\n' "$d" | sed -n 's/^metadata: {name: \([a-z-]*\).*/\1/p')
        if [ -e "$STATE/update.$o" ]; then printf '{"resourceVersion":"7","managedFields":[{"manager":"kubectl","operation":"Update","apiVersion":"v1","fieldsType":"FieldsV1","fieldsV1":{"f:metadata":{}}}]}'
        else printf '{"resourceVersion":"8","managedFields":[{"manager":"kubectl","operation":"Apply","apiVersion":"v1","fieldsType":"FieldsV1","fieldsV1":{"f:metadata":{}}}]}'; fi ;;
      "patch -f - --type=json -p "*" -o name") d=$(cat)
        o=$(printf '%s\n' "$d" | sed -n 's/^kind: //p').$(printf '%s\n' "$d" | sed -n 's/^metadata: {name: \([a-z-]*\).*/\1/p')
        case "$*" in *'"operation":"Apply"'*'"value":"7"'*) rm "$STATE/update.$o"; printf '%s\n' "$o" >> "$STATE/handed"; echo "$o" ;; *) exit 1 ;; esac ;;
      "apply --server-side --field-manager=kubectl -f -") cat >/dev/null ;;
      "apply "*" -f -") cat > "$STATE/import.json" ;;
      "create --field-manager=crc-reader-import.sh -f - -o jsonpath={.metadata.uid}") cat > "$STATE/import.json"; printf uid-reader ;;
      apply*) f="${@: -1}"; cp "$f" "$STATE/applied.$(basename "$f")" ;;
      exec*) cat "$STATE/commit" ;;
    esac ;;
esac
exit 0
"""


def _stubs(tmp_path):
    bindir = tmp_path/"bin"; bindir.mkdir()
    state = tmp_path/"state"; state.mkdir()
    for tool in ("podman", "oc", "helm"):
        f = bindir/tool; f.write_text(STUB); f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return {**os.environ, "PATH": f"{bindir}:{pathlib.Path(sys.executable).parent}:{os.environ['PATH']}", "STUBLOG": str(tmp_path/"log"), "STATE": str(state),
            "CMAPI_RECEIPTS": str(tmp_path/"receipts"),  # never the receipts of this machine's own CRC
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}, state


def test_release_runs_twice_in_a_row(tmp_path):
    """The second run reuses the clean tag after reading its stamp (test_third_pass_converged has the mismatch)."""
    repo = tmp_path/"repo"; (repo/"cmapi").mkdir(parents=True)
    shutil.copytree(ROOT/"deploy", repo/"deploy"); shutil.copy(ROOT/"cmapi/pyproject.toml", repo/"cmapi/pyproject.toml")
    env, state = _stubs(tmp_path)
    for cmd in (["git", "init", "-q"], ["git", "add", "."], ["git", "commit", "-qm", "x"]):
        subprocess.run(cmd, cwd=repo, env=env, check=True)
    for n in (1, 2):
        r = subprocess.run(["bash", "deploy/release-crc.sh", "--no-portal"], cwd=repo, env=env, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"run {n}: {r.stderr[-200:]}"
    assert len(list(state.glob("pushed.*"))) == 1
    assert (tmp_path/"log").read_text().count("helm upgrade ") == 2


@pytest.mark.parametrize("args", [[], ["CUSTOM_ID", "my-imports"]])
def test_the_baseline_an_owner_needs_is_a_command(tmp_path, args):
    repo = ROOT  # The standalone writer imports the shared policy from this checkout.
    docs = [d for d in yaml.safe_load_all((repo/"examples/baseline/cmapi-reader-rbac.yaml").read_text()) if d]
    names = {(d["kind"], d["metadata"]["name"]) for d in docs}
    assert {("Namespace", "cmapi-system"), ("ClusterRole", "cmapi-token-issuer"), ("ServiceAccount", "cmapi-reader")} <= names
    assert ("Secret", "cmapi-reader-token") not in names
    env, state = _stubs(tmp_path)
    now = int(time.time())
    token = fixture_token(now, 3600)
    issuer_token = fixture_token(now, 3600, ISSUER_IDENTITY)
    env.update(TEST_READER=token, TEST_ISSUER=issuer_token, TEST_READER_CA=CA, CMAPI_OC="oc", KUBECONFIG=os.devnull,
               CMAPI_RECEIPTS=str(tmp_path / "receipts"))
    r = subprocess.run(["bash", "deploy/baseline-crc.sh", *args], cwd=repo, env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    secret = yaml.safe_load((state / "import.json").read_text())
    cluster_id, namespace = args or ("CRC", "cmapi-imports")
    assert secret["metadata"]["namespace"] == namespace
    assert secret["metadata"]["name"] == "cmapi-cluster-" + cluster_id.lower().replace("_", "-")
    assert secret["metadata"]["labels"]["cmapi.net/cluster-id"] == cluster_id
    assert secret["metadata"]["labels"]["cmapi.net/secret-type"] == "cluster"
    assert secret["metadata"]["annotations"]["cmapi.net/managed-by"] == "cluster-baseline"
    data = {k: base64.b64decode(v).decode() for k, v in secret["data"].items()}
    assert data == {"apiUrl": "https://kubernetes.default.svc", "token": token, "caData": CA, "insecure": "false"}
    calls = (tmp_path / "log").read_text()
    # The reader, then the token issuer (#24), one document at a time, so a refused policy or binding stops the issuer's before its
    # ClusterRole (#895's review), each created and recorded for the rollback (#895's third review: the reader's too).
    issuer_docs = [d for d in yaml.safe_load_all((repo/"examples/baseline/cmapi-issuer-rbac.yaml").read_text()) if d]
    assert "-f examples/baseline/" not in calls
    assert (state / "issuer-baseline").read_text().split() == [d["kind"] for d in docs + issuer_docs]
    assert [d["kind"] for d in issuer_docs] == ["ServiceAccount", "ValidatingAdmissionPolicy", "ValidatingAdmissionPolicyBinding",
                                                "ClusterRole", "Role", "RoleBinding"]
    # #1099: each created object's Update entry handed to its Apply entry, then every document applied server-side, in order.
    assert (state / "handed").read_text().split() == [f"{d['kind']}.{d['metadata']['name']}" for d in docs + issuer_docs]
    assert calls.count("oc apply --server-side --field-manager=kubectl -f -") == len(docs + issuer_docs)
    # #724, #1044: the binding the earlier baseline shipped is looked for after its replacement is applied, and goes only by its
    # receipt (deploy/tests/crc-scripts-test.sh has the cases). None is there, so nothing is deleted, by name or otherwise.
    assert [line for line in calls.splitlines() if line.startswith("oc delete")] == []
    assert calls.index("oc create --field-manager=kubectl") < calls.index("oc get clusterrolebinding cmapi-reader-monitoring --ignore-not-found")
    assert "get secret cmapi-reader-token" not in calls
    assert token not in calls + r.stdout + r.stderr
    # #895: the token issuer's import beside the reader's (docs/02, "The token issuer"), after its RBAC, created at its first write.
    issuer = json.loads((state / "issuer.json").read_text())
    assert issuer["metadata"]["name"] == "cmapi-issuer-" + cluster_id.lower().replace("_", "-")
    assert issuer["metadata"]["namespace"] == namespace
    assert issuer["metadata"]["labels"] == {"cmapi.net/secret-type": "token-issuer", "cmapi.net/cluster-id": cluster_id,
                                            "app.kubernetes.io/part-of": "cmapi"}
    assert {k: base64.b64decode(v).decode() for k, v in issuer["data"].items()} == {"token": issuer_token}
    # Each created with its receipt, by which crc-rollback.sh alone may delete it (#895's second review).
    receipts = sorted(f.name for f in (tmp_path / "receipts/crc").iterdir())
    assert receipts == sorted([f"{d['kind']}.{d['metadata'].get('namespace', '-')}.{d['metadata']['name']}" for d in docs + issuer_docs]
                              + [f"Secret.{namespace}.cmapi-cluster-{cluster_id.lower().replace('_', '-')}",
                                 f"Secret.{namespace}.cmapi-issuer-{cluster_id.lower().replace('_', '-')}"]), receipts
    assert calls.index("oc create --field-manager=kubectl -f - -o jsonpath=") \
        < calls.index("oc create token cmapi-reader") < calls.index("oc create token cmapi-issuer") \
        < calls.index("oc create --field-manager=crc-issuer-import.sh -f -")
    assert issuer_token not in calls + r.stdout + r.stderr
    # What cmapi reads of it, by its own code: the API's issuer_imports, not the cluster list, and the worker's renewal filters.
    (tmp_path / "imports").mkdir()
    (tmp_path / "imports" / "issuer.yaml").write_text(json.dumps(issuer))
    source = DirImportSource(tmp_path / "imports")
    assert source.list() == []
    [read] = source.issuer_imports(cluster_id)
    assert read["data"]["token"] == issuer_token and not read["undecodable"]
    assert read["annotations"]["cmapi.net/managed-by"] == "cluster-baseline"
    assert token_expiry(read).timestamp() == ReaderGrant.parse(issuer_token, ISSUER_IDENTITY).expires == now + 3600


def test_migrate_waits_for_a_database_that_is_not_up_yet():
    """The first install: CNPG has written its Secret and the primary is not listening. A late listener must succeed."""
    import socket
    from urllib.parse import urlparse
    u = urlparse(BASE)
    probe = socket.socket(); probe.bind(("127.0.0.1", 0)); port = probe.getsockname()[1]; probe.close()
    stop, waited = threading.Event(), threading.Event()

    def forward():
        # The listener comes up only after cmapi-migrate has said that it waits. A fixed sleep raced the subprocess's start on a loaded machine (#139).
        if not waited.wait(timeout=30):
            return
        srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("127.0.0.1", port)); srv.listen(8); srv.settimeout(0.3)
        def pipe(a, b):
            try:
                while True:
                    d = a.recv(65536)
                    if not d:
                        break
                    b.sendall(d)
            except OSError:
                pass
            finally:
                for x in (a, b):
                    try: x.close()
                    except OSError: pass
        while not stop.is_set():
            try:
                c, _ = srv.accept()
            except OSError:
                continue
            t = socket.create_connection((u.hostname, u.port))
            threading.Thread(target=pipe, args=(c, t), daemon=True).start()
            threading.Thread(target=pipe, args=(t, c), daemon=True).start()
        srv.close()
    threading.Thread(target=forward, daemon=True).start()
    c = psycopg.connect(BASE, autocommit=True); c.execute("DROP SCHEMA IF EXISTS spw CASCADE"); c.execute("CREATE SCHEMA spw")
    url = f"postgresql://{u.username}:{u.password}@127.0.0.1:{port}{u.path}?options=-csearch_path%3Dspw"
    p = subprocess.Popen([sys.executable, "-c", "from cmapi.core.db.migrate import run; run(['head'])"],
                         env={**os.environ, "CMAPI_DATABASE_URL": url, "PYTHONPATH": str(ROOT/"cmapi/src"), "PYTHONDONTWRITEBYTECODE": "1", "CMAPI_MIGRATE_WAIT_SECONDS": "30"},
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out = []
    for line in p.stdout:                       # ends when the process closes its stdout
        out.append(line)
        if "waiting_for_database" in line:
            waited.set()
    try:
        rc, err = p.wait(timeout=60), p.stderr.read()
    finally:
        stop.set(); waited.set()
        if p.poll() is None:
            p.kill()
    stdout = "".join(out)
    c.execute("DROP SCHEMA spw CASCADE"); c.close()
    assert rc == 0, (err.strip().splitlines() or ["no stderr"])[-1][:160]
    assert "waiting_for_database" in stdout and "s3" not in stdout


# ------------------------------------------------------------------ C11: what the chart tests could not see
def _vap():
    r = helm("-f", str(CRC), "--set", f"cmapi.digest={DIG}", "--set", f"cmapi_portal.digest={DIG}", "--set", "trustedCA.certificates=x", "--set", "delivery.mode=apply", "--set", "delivery.hubDeliverer.enabled=true", "--set", "delivery.hubDeliverer.acknowledgeDirectWrites=true")
    assert r.returncode == 0, r.stderr
    return next(d for d in yaml.safe_load_all(r.stdout) if d and d["kind"] == "ValidatingAdmissionPolicy")["spec"]


def test_the_managed_label_is_read_from_the_old_object_on_update():
    """The label-first attack (measured on 1.33.5 and 1.35.6) is stopped only by reading oldObject."""
    labels = next(v["expression"] for v in _vap()["variables"] if v["name"] == "labels")
    assert "oldObject.metadata.labels" in labels and 'request.operation == "CREATE" ? object.metadata.labels' in labels


def test_each_rule_of_the_policy_is_really_a_rule():
    exprs = [v["expression"] for v in _vap()["validations"]]
    joined = " ".join(exprs)
    assert "true ||" not in joined
    assert 'object.roleRef.name == "cmapi-issuer"' in joined and 's.name == "cmapi-issuer"' in joined  # the issuer alone (#24)
    assert 'object.roleRef.name == "cmapi-token-issuer"' in joined and 's.namespace == "cmapi-system"' in joined
    assert "variables.newLabels.all(k" in joined and "!k.matches(variables.reservedKey)" in joined
    # A reserved key already on the namespace may not be removed either (#1079's review, H3): the rules above read only the keys the
    # request leaves, so a removal was never compared. test_crc_deliverer_is_the_charts and test_the_controller_policy_is_the_charts
    # carry this to the two plain copies; deploy/tests/argocd-containment-test.sh measures it on kind.
    assert "variables.oldLabels.all(k" in joined and "|| k in variables.newLabels)" in joined
    assert "variables.oldAnnotations.all(k" in joined and "|| k in variables.newAnnotations)" in joined


def test_the_policy_matches_the_writer_and_denies():
    spec = _vap()
    assert spec["matchConditions"][0]["expression"] == 'request.userInfo.username == "system:serviceaccount:cmapi:cmapi-worker"'
    r = helm("-f", str(CRC), "--set", f"cmapi.digest={DIG}", "--set", f"cmapi_portal.digest={DIG}", "--set", "trustedCA.certificates=x", "--set", "delivery.mode=apply", "--set", "delivery.hubDeliverer.enabled=true", "--set", "delivery.hubDeliverer.acknowledgeDirectWrites=true")
    binding = next(d for d in yaml.safe_load_all(r.stdout) if d and d["kind"] == "ValidatingAdmissionPolicyBinding")
    assert binding["spec"]["validationActions"] == ["Deny"] and spec["failurePolicy"] == "Fail"


def test_both_workloads_migrate_before_they_start():
    r = helm("-f", str(CRC), "--set", f"cmapi.digest={DIG}", "--set", f"cmapi_portal.digest={DIG}", "--set", "trustedCA.certificates=x")
    seen = set()
    for d in yaml.safe_load_all(r.stdout):
        # The two workloads that use the database; the front door (cmapi-portal, #226) has no schema to migrate.
        if d and d["kind"] == "Deployment" and d["metadata"]["name"] in ("cmapi-api", "cmapi-worker"):
            assert d["spec"]["template"]["spec"]["initContainers"][0]["command"] == ["cmapi-migrate", "head"], d["metadata"]["name"]
            seen.add(d["metadata"]["name"])
    assert seen == {"cmapi-api", "cmapi-worker"}


def test_docs_do_not_claim_a_span_export_that_does_not_exist():
    assert "in-process span export" not in (ROOT/"docs/10-architecture-review.md").read_text()


def test_gitea_deletes_a_stale_branch_before_reopening():
    from cmapi.core.git.gitea import GiteaProvider
    import httpx
    calls = []
    exists = {"branch": True}

    def handler(req):
        calls.append((req.method, req.url.path))
        p = req.url.path
        if req.method == "GET" and p.endswith("/pulls"):
            return httpx.Response(200, json=[])
        if req.method == "GET" and "/branches/" in p:
            return httpx.Response(200, json={"commit": {"id": "b" * 40}}) if exists["branch"] else httpx.Response(404, json={})
        if req.method == "GET" and "/git/commits/" in p:
            # This request's own earlier attempt, of this plan: replaced. A head that is not this request's and plan's is
            # refused and never deleted (the arbitration of #286, row 3; #797; tests/test_gitea_review.py).
            return httpx.Response(200, json={"commit": {"message": "t\n\nCmapi-Request-Id: br\nCmapi-Plan-Hash: h\n"},
                                             "parents": [{"sha": "a" * 40}]})
        if req.method == "DELETE":
            exists["branch"] = False
            return httpx.Response(204)
        if req.method == "POST" and p.endswith("/branches"):
            exists["branch"] = True
            return httpx.Response(201, json={})
        if req.method == "GET" and "/git/trees/" in p:
            return httpx.Response(200, json={"tree": [], "truncated": False})
        if req.method == "GET" and "/contents/" in p:
            return httpx.Response(404, json={})
        if req.method == "POST" and p.endswith("/contents"):
            return httpx.Response(201, json={})
        if req.method == "POST" and p.endswith("/pulls"):
            return httpx.Response(201, json={"number": 9, "html_url": "u", "head": {"ref": "br", "sha": "c" * 40}})
        return httpx.Response(500)
    g = GiteaProvider("https://g.test/api/v1", "o/r", "t")
    g._client = httpx.Client(base_url="https://g.test/api/v1", transport=httpx.MockTransport(handler))
    from datetime import datetime, timezone
    from cmapi.core.git.base import BranchRequest
    g.push_request_branch(BranchRequest("CRC", "br", "clusters/CRC/namespaces/a", "h", "t\n",
                                        {"clusters/CRC/namespaces/a/namespace.yaml": "x"}, {}, datetime.now(timezone.utc)))
    branch = "cmapi/CRC/br"
    assert ("DELETE", f"/api/v1/repos/o/r/branches/{branch}") in calls, "a closed PR's branch is reused with whatever was pushed to it"
