"""#1048: an apply builds and checks every body before its first write, and the plan's dry run and the apply agree on every
value.

A plain date in a document of a namespace's folder (`reviewed: 2026-01-02`, in a file that a change keeps as Git holds it)
is a YAML 1.1 timestamp, which PyYAML builds as a datetime.date. KubeClient.apply serialised each document with json.dumps
only at its own write, so the apply wrote the documents before it and then raised TypeError: the cluster was left with part
of the plan, which check_plan's "not applied in part" (#924) promised against.

Now the reader gives a timestamp's text, which is what kubectl and Argo CD send (sigs.k8s.io/yaml; kubectl 1.37.1, measured
in docs/reviews/2026-12-08-issue-1048), and refuses at its place a value that JSON cannot carry, which kubectl either refuses
too or sends without the type its tag declared. Every apply body is built before the first write, so no value of the plan
stops an apply after it. The plan's gate (Pipeline._read_folder, #680) and the apply read the folder with that one reader,
so the dry run refuses what the apply would refuse, and accepts what it sends. What no check can know before the first
write is the API server's answer to each write: Kubernetes has no transaction across objects, so a write it refuses after
the first leaves the objects before it (test_a_write_the_server_refuses_midway_leaves_the_writes_before_it).

The review of PR #1054: the body is read here as the API server reads it (sigs.k8s.io/yaml, tests/core/kube_readers.py),
which refused the escaped surrogates of a character past U+FFFF; keys are named as JSON names them; a plan stored before the
reader refused a value is refused by its path, and no refusal or job error carries the file's text.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_bodies_first_1048.py -q -W ignore
"""
from __future__ import annotations

import json
import random
import subprocess
from contextlib import closing
from functools import partial

import httpx
import pytest
import structlog
import yaml
from sqlalchemy import text as sql

from cmapi import worker as worker_module
from cmapi.core.clients.kube import KubeClient, KubeError, apply_body
from cmapi.core.db.repo import RequestRepo
from cmapi.core import kube_yaml
from cmapi.core.sync import ApplyDelivery, ApplyRefused, check_plan
from cmapi.worker import Worker
from conftest import FakeWrites
from kube_readers import binary
from test_apply_kind_scope_924 import FOLDER, NS_DOC, a_change_after, notes
from test_apply_retry_949 import retry
from test_flow import NS, OLA, auth, run_jobs
from test_review_d_delivery import status

NAMESPACE = "payments-dev"
URL = f"/api/v1/clusters/CRC/namespaces/{NAMESPACE}"
SA_FILE = FOLDER + "serviceaccounts.yaml"
# The access plugins' file, which a change of the namespace keeps as Git holds it (core/render/manifests.py). The entry is on
# line 7, from column 5.
SA_TEXT = """apiVersion: v1
kind: ServiceAccount
metadata:
  name: builder
  namespace: payments-dev
  annotations:
    {entry}
"""

# Each entry, and the annotations that kubectl sends for it: kubectl 1.37.1, `kubectl create --dry-run=client -o json`
# (the table of docs/reviews/2026-12-08-issue-1048/README.md). sigs.k8s.io/yaml gives a timestamp's text, names an integer
# or a Boolean key as its JSON text, and reads a character past U+FFFF, as itself or as YAML's eight-digit escape.
SENT_AS_TEXT = [
    ("reviewed: 2026-01-02", {"reviewed": "2026-01-02"}),
    ("stamp: 2001-12-14t21:59:43.10-05:00", {"stamp": "2001-12-14t21:59:43.10-05:00"}),
    ("spaced: 2001-12-14 21:59:43.10 -5", {"spaced": "2001-12-14 21:59:43.10 -5"}),
    ("tagged: !!timestamp 2026-01-02", {"tagged": "2026-01-02"}),
    ("2026-01-02: date-as-key", {"2026-01-02": "date-as-key"}),
    ("1: integer-key", {"1": "integer-key"}),
    ("true: boolean-key", {"true": "boolean-key"}),
    ("cat: \U0001F408", {"cat": "\U0001F408"}),
    ('escaped: "\\U0001F408"', {"escaped": "\U0001F408"}),
]
# Each entry that the reader refuses, the problem it names, and its column on line 7: a value that JSON cannot carry, and
# (the review of PR #1054) an explicit tag go-yaml refuses, a recursive value, a merged !!set, two keys with one JSON name, an
# integer key past 64 bits, an escape that names no character, and a scalar whose constructor raised past every handler.
REFUSED = [
    ("binary: !!binary aGVsbG8=", "a !!binary value, which JSON cannot carry", 13),
    ("set: !!set {a, b}", "a !!set value, which JSON cannot carry", 10),
    ("omap: !!omap [{a: x}, {b: y}]", "a !!omap value, which JSON cannot carry", 11),
    ("pairs: !!pairs [{a: x}, {a: y}]", "a !!pairs value, which JSON cannot carry", 12),
    ("nan: .nan", "a float that is not finite, which JSON cannot carry", 10),
    ("~: null-key", "a null key, which JSON cannot carry", 5),
    ("1.5: float-key", "a float key, which JSON cannot carry", 5),
    ("stamp: !!timestamp 2001-12-14 21:59:43.10 -5", "a value that is not a valid timestamp", 12),
    ("loop: &a [*a]", "an alias inside the node of its own anchor, which JSON cannot carry", 15),
    ("merged: {<<: !!set {k: v}}", "a !!set value, which JSON cannot carry", 18),
    ("x: {true: a, 'true': b}", "a key that JSON names as another key of the mapping", 18),
    ("9223372036854775808: big", "an integer key past 64 bits, which Kubernetes tooling refuses or names as a float", 5),
    ('escaped: "\\ud83d\\udc08"', "found invalid Unicode character escape code", 14),
    ("count: !!int ''", "a value that is not a valid int", 12),
]


def folder(entry: str) -> dict[str, str]:
    """The Namespace first, then the ServiceAccount whose annotation is `entry`: the order apply_folder writes them in."""
    return {FOLDER + "namespace.yaml": yaml.safe_dump(NS_DOC), SA_FILE: SA_TEXT.format(entry=entry)}


def server_reads(body: bytes) -> tuple[dict | None, str | None]:
    """The body as the API server reads it, or its error: an application/apply-patch+yaml body goes through apimachinery's
    util/yaml.Unmarshal (apiserver, endpoints/handlers/patch.go), which is sigs.k8s.io/yaml over go-yaml v2, the reader that
    tests/core/kube_readers.py builds (each value that is not a string spelled with its Go type)."""
    r = subprocess.run([binary()], input=body, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    return got.get("yaml11"), got.get("yaml11_error")


def bad_request(error: str) -> httpx.Response:
    """The API server's answer to a body it cannot decode (applyPatcher: "error decoding YAML: %v")."""
    return httpx.Response(400, json={"kind": "Status", "apiVersion": "v1", "status": "Failure", "reason": "BadRequest",
                                     "code": 400, "message": f"error decoding YAML: {error}"})


@pytest.fixture
def cluster(monkeypatch):
    """The real KubeClient over a transport that answers each server-side apply as the API server does: each body read with
    the API server's own reader (server_reads), and 400 for one it cannot read. So a body is exactly what KubeClient.apply
    sends, read as Kubernetes reads it. Before the review of PR #1054 the body was read with Python's json.loads, which took
    the escaped surrogate pair of an emoji that go-yaml refuses."""
    sent: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH" and request.headers["Content-Type"] == "application/apply-patch+yaml"
        read, error = server_reads(request.content)
        if error:
            return bad_request(error)
        sent.append(read)
        return httpx.Response(200, json=sent[-1])

    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(answer)))
    with closing(KubeClient("CRC", "https://cluster.invalid", "test")) as client:
        yield client, sent


def test_a_plain_date_in_the_second_document_is_sent_as_text_with_every_other_document(cluster):
    """The proof the issue asks for. On 854132b8 the Namespace was written, then json.dumps raised TypeError at the
    ServiceAccount: half the plan on the cluster."""
    client, sent = cluster
    try:
        n = ApplyDelivery(client).apply_folder(folder("reviewed: 2026-01-02"), NAMESPACE)
    except TypeError as exc:
        pytest.fail(f"the apply raised {exc!r} after writing {[b['kind'] for b in sent]}")
    assert n == 2 and [b["kind"] for b in sent] == ["Namespace", "ServiceAccount"]
    assert sent[1]["metadata"]["annotations"] == {"reviewed": "2026-01-02"}


@pytest.mark.parametrize(("entry", "annotations"), SENT_AS_TEXT, ids=[e for e, _ in SENT_AS_TEXT])
def test_a_timestamp_is_sent_as_kubectl_sends_it(cluster, entry, annotations):
    client, sent = cluster
    check_plan(NAMESPACE, folder(entry), folder(entry), {})
    ApplyDelivery(client).apply_folder(folder(entry), NAMESPACE)
    assert sent[1]["metadata"]["annotations"] == annotations


@pytest.mark.parametrize(("entry", "problem", "column"), REFUSED, ids=[e.split(":")[0] for e, _, _ in REFUSED])
def test_a_value_json_cannot_carry_refuses_the_whole_apply_before_the_first_write(cluster, entry, problem, column):
    """check_plan refuses it before the request is marked as applying, and apply_folder before its own first write. On
    854132b8 the Namespace was written first: !!binary and !!set then raised TypeError, and the others were sent in another
    form (an !!omap as lists of two, .nan as the token NaN, which is no JSON, a null key as "null", 1.5 as "1.5")."""
    client, sent = cluster
    why = f"nothing applied: {SA_FILE}: {problem} at line 7, column {column}"
    with pytest.raises(ApplyRefused) as checked:
        check_plan(NAMESPACE, folder(entry), folder(entry), {})
    with pytest.raises(ApplyRefused) as applied:
        ApplyDelivery(client).apply_folder(folder(entry), NAMESPACE)
    assert str(checked.value) == str(applied.value) == why
    assert sent == [], "nothing is written"


def test_every_body_is_built_before_the_first_write_whatever_the_reader_gives(cluster, monkeypatch):
    """The guarantee does not rest on the reader alone: a document whose body cannot be built (here a date that a reader
    handed over as a datetime.date, as PyYAML's own loader does) refuses the apply before its first write."""
    from datetime import date

    client, sent = cluster
    account = {"apiVersion": "v1", "kind": "ServiceAccount",
               "metadata": {"name": "builder", "annotations": {"reviewed": date(2026, 1, 2)}}}
    read = {"the Namespace": [NS_DOC], "the ServiceAccount": [account]}
    monkeypatch.setattr(kube_yaml, "load_all", lambda text: read[text])          # each file's text names what it reads as
    files = {FOLDER + "namespace.yaml": "the Namespace", SA_FILE: "the ServiceAccount"}
    with pytest.raises(ApplyRefused, match="nothing applied: ServiceAccount/builder: a value that JSON cannot carry: "
                                           "Object of type date is not JSON serializable"):
        ApplyDelivery(client).apply_folder(files, NAMESPACE)
    assert sent == [], "nothing is written"


class _Deliverer(FakeWrites):
    """A deliverer that keeps the body each apply sends, serialised as KubeClient.apply serialises it (apply_body)."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def apply(self, doc, field_manager="cmapi-deliverer"):
        self.sent.append(json.loads(apply_body(doc)))
        return self.sent[-1]


@pytest.mark.parametrize("entry", [e for e, _ in SENT_AS_TEXT] + [e for e, _, _ in REFUSED])
def test_the_plans_dry_run_and_the_apply_agree(world, entry):
    """One folder in Git main, read by the plan's dry run and by the apply. Accepted by both, with the value sent as
    kubectl sends it; or refused by both, naming the same problem at the same place. On 854132b8 the dry run accepted every
    one of them (200), and the apply raised or sent another value."""
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    assert client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h).status_code == 202
    run_jobs(ctx)
    before = client.get(URL, headers=h).json()["etag"]
    git.tamper("main", SA_FILE, SA_TEXT.format(entry=entry))
    read = client.get(URL, headers=h)
    # A folder that the reader refuses is refused before the precondition is compared (as #680's tests show); else the
    # dry run carries the folder's new etag.
    tag = read.json()["etag"] if read.status_code == 200 else before
    dry = client.patch(URL + "?dryRun=true", json={"tier": "medium"}, headers={**h, "If-Match": tag})
    files = {p: t for p, t in git.branches["main"].items() if p.startswith(FOLDER)}
    deliverer = _Deliverer()

    refused = next(((problem, column) for e, problem, column in REFUSED if e == entry), None)
    if refused is None:
        assert dry.status_code == 200, dry.text
        check_plan(NAMESPACE, files, files, files)
        ApplyDelivery(deliverer).apply_folder(files, NAMESPACE)
        account = next(b for b in deliverer.sent if b["kind"] == "ServiceAccount")
        assert account["metadata"]["annotations"] == dict(SENT_AS_TEXT)[entry]
        return
    where = f"{refused[0]} at line 7, column {refused[1]}"
    assert dry.status_code == 409 and dry.json()["code"] == "folder-not-yaml", dry.text
    assert dry.json()["paths"] == [SA_FILE] and where in dry.json()["detail"], dry.text
    with pytest.raises(ApplyRefused, match=where):
        check_plan(NAMESPACE, files, files, files)
    with pytest.raises(ApplyRefused, match=where):
        ApplyDelivery(deliverer).apply_folder(files, NAMESPACE)
    assert deliverer.sent == []


def test_a_date_annotation_on_the_namespace_keeps_its_text_through_a_change(world, monkeypatch):
    """namespace.yaml is written again by every change, with Git's annotations: a datetime annotation that a person wrote is
    a string to the reader now, so the change keeps its text (quoted) and the cluster and the read hold that text."""
    client, ctx, git, kube, validator, keys = world
    keep = kube.apply
    monkeypatch.setattr(kube, "apply", lambda doc, field_manager="cmapi-deliverer": keep(json.loads(json.dumps(doc)),
                                                                                          field_manager))
    h = auth(keys, "ola", **OLA)
    assert client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h).status_code == 202
    run_jobs(ctx)
    path = FOLDER + "namespace.yaml"
    text = git.branches["main"][path]
    assert "  annotations:\n" in text
    git.tamper("main", path, text.replace("  annotations:\n", "  annotations:\n    stamp: 2001-12-14t21:59:43.10-05:00\n", 1))
    tag = client.get(URL, headers=h).json()["etag"]
    r = client.patch(URL, json={"tier": "medium"}, headers={**auth(keys, "ola", **OLA), "If-Match": tag})   # a new key
    assert r.status_code == 202, r.text
    try:
        run_jobs(ctx)
    except TypeError as exc:
        pytest.fail(f"the delivery raised {exc!r}")

    v = status(client, keys, r.json()["requestId"])
    assert v["status"] == "synced", notes(v)
    live = kube.objects[kube._k("Namespace", None, NAMESPACE)]
    assert live["metadata"]["annotations"]["stamp"] == "2001-12-14t21:59:43.10-05:00"
    assert "stamp: '2001-12-14t21:59:43.10-05:00'\n" in git.branches["main"][path]


@pytest.mark.parametrize("path", ["pr", "merged"])
def test_a_kept_document_with_a_date_is_delivered_whole_and_confirmed(world, monkeypatch, path):
    """End to end on both apply paths (jobs/apply.py before the merge, jobs/watch_sync.py after it): a tier change of a
    namespace whose serviceaccounts.yaml, kept as Git holds it, has a plain date. The fake cluster is handed each document as
    the JSON that KubeClient.apply sends. The request is synced, the ServiceAccount holds the date's text, and the confirming
    read compares the same text. On 854132b8 the quota and the LimitRanges were written, then the ServiceAccount raised."""
    client, ctx, git, kube, validator, keys = world
    keep = kube.apply
    monkeypatch.setattr(kube, "apply", lambda doc, field_manager="cmapi-deliverer": keep(json.loads(json.dumps(doc)),
                                                                                          field_manager))
    rid = a_change_after(world, path, "serviceaccounts.yaml", SA_TEXT.format(entry="reviewed: 2026-01-02"))
    before = len(kube.applied)
    try:
        run_jobs(ctx)
    except TypeError as exc:
        pytest.fail(f"the apply raised {exc!r} after writing {kube.applied[before:]}")

    v = status(client, keys, rid)
    assert v["status"] == "synced", notes(v)
    account = kube.objects[kube._k("ServiceAccount", NAMESPACE, "builder")]
    assert account["metadata"]["annotations"] == {"reviewed": "2026-01-02"}
    written = {a.split("/")[0] for a in kube.applied[before:]}
    assert {"Namespace", "ResourceQuota", "LimitRange", "ServiceAccount", "RoleBinding"} <= written, kube.applied[before:]


# ------------------------------------------------------------------------------------------------ the review of PR #1054

def test_a_character_past_u_ffff_reaches_the_api_server_with_every_other_document(cluster):
    """Review finding 1. On c410d798 apply_body wrote the emoji as JSON's escaped surrogate pair ("\\ud83d\\udc08"), which
    the API server's reader refuses ("found invalid Unicode character escape code"): the Namespace was written, then the
    ServiceAccount answered 400, half the plan on the cluster."""
    client, sent = cluster
    try:
        n = ApplyDelivery(client).apply_folder(folder("cat: \U0001F408"), NAMESPACE)
    except KubeError as exc:
        pytest.fail(f"the API server refused {exc} after {[b['kind'] for b in sent]} were written")
    assert n == 2 and [b["kind"] for b in sent] == ["Namespace", "ServiceAccount"]
    assert sent[1]["metadata"]["annotations"] == {"cat": "\U0001F408"}


@pytest.mark.parametrize("seed", range(3))
def test_a_body_of_characters_up_to_u_ffff_keeps_the_bytes_it_had(seed):
    """Only a character past U+FFFF changes: any other is escaped as json.dumps escaped it, so the bytes of every body that
    holds none are the bytes sent before (and a literal U+0085, U+2028 or U+2029, which YAML 1.1 reads as a line break, or
    a C1 control character, which go-yaml's reader refuses, is never sent). The API server's reader takes each back."""
    rng = random.Random(seed)
    ranges = [(0, 0x20), (0x20, 0x7F), (0x7F, 0xA0), (0xA0, 0xD800), (0xE000, 0x10000)]
    text = "".join(chr(rng.randrange(*rng.choice(ranges))) for _ in range(3000))
    doc = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "n", "annotations": {text[:40]: text}}}
    body = apply_body(doc)
    assert body == json.dumps(doc, allow_nan=False).encode()
    assert server_reads(body) == (doc, None)


def test_a_lone_surrogate_refuses_the_whole_apply_before_the_first_write(cluster, monkeypatch):
    """No UTF-8 text holds a surrogate, and the API server's reader refuses its escape. The reader refuses one at its place
    (tests/core/test_kube_yaml_values_1048.py); a body that holds one anyway is refused before the first write. On c410d798
    the Namespace was written and the ServiceAccount answered 400."""
    client, sent = cluster
    account = {"apiVersion": "v1", "kind": "ServiceAccount",
               "metadata": {"name": "builder", "annotations": {"note": "\ud800"}}}
    read = {"the Namespace": [NS_DOC], "the ServiceAccount": [account]}
    monkeypatch.setattr(kube_yaml, "load_all", lambda text: read[text])
    files = {FOLDER + "namespace.yaml": "the Namespace", SA_FILE: "the ServiceAccount"}
    with pytest.raises(ApplyRefused, match="nothing applied: ServiceAccount/builder: a value that JSON cannot carry: a lone "
                                           "UTF-16 surrogate"):
        ApplyDelivery(client).apply_folder(files, NAMESPACE)
    assert sent == [], "nothing is written"


def test_a_write_the_server_refuses_midway_leaves_the_writes_before_it(monkeypatch):
    """Review finding 2, what #1048 does not change: every body is built and checked before the first write, but the API
    server's answer to each write is known only when it is made. Kubernetes writes one object per request: "These verbs with
    single resource support have no support for submitting multiple resources together in an ordered or unordered list or
    transaction" (Kubernetes API Concepts, Single resource API). So a write it refuses leaves the writes before it; the jobs
    then end the request as an apply that did not finish (the test below)."""
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        doc = json.loads(request.content)
        if doc["kind"] == "ServiceAccount":
            return httpx.Response(409, json={"kind": "Status", "status": "Failure", "reason": "Conflict", "code": 409,
                                             "message": "the object has been modified"})
        sent.append(doc["kind"])
        return httpx.Response(200, json=doc)

    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(answer)))
    with closing(KubeClient("CRC", "https://cluster.invalid", "test")) as client:
        with pytest.raises(KubeError) as refused:
            ApplyDelivery(client).apply_folder(folder("reviewed: 2026-01-02"), NAMESPACE)
    assert refused.value.status == 409 and sent == ["Namespace"]


@pytest.mark.parametrize("path", ["pr", "merged"])
def test_a_request_whose_write_the_server_refuses_ends_as_an_apply_that_did_not_finish(world, monkeypatch, path):
    """docs/02's states for it: on the PR path sync_failed at once, its note saying that the cluster may hold part of the
    head; on the merged path a wait at pollInterval (sync_failed at syncTimeout). The writes before the refused one stay."""
    client, ctx, git, kube, validator, keys = world
    rid = a_change_after(world, path, "serviceaccounts.yaml", SA_TEXT.format(entry="reviewed: 2026-01-02"))
    keep = kube.apply

    def apply(doc, field_manager="cmapi-deliverer"):
        if doc["kind"] == "ServiceAccount":
            raise KubeError(422, "serviceaccounts", "admission webhook denied the request")
        return keep(doc, field_manager)

    monkeypatch.setattr(kube, "apply", apply)
    before = len(kube.applied)
    run_jobs(ctx, limit=6)
    v = status(client, keys, rid)
    assert any(a.startswith("Namespace/") for a in kube.applied[before:]), "the writes before the refused one stay"
    if path == "pr":
        assert v["status"] == "sync_failed", notes(v)
        assert "the cluster refused the apply" in v["events"][-1]["note"] and "may hold part of" in v["events"][-1]["note"]
    else:
        assert v["status"] == "merged", notes(v)
        assert any(e["event"] == "sync_wait" and "admission webhook denied" in (e["note"] or "") for e in v["events"]), notes(v)


def test_check_plan_names_the_file_of_the_previous_folder_it_cannot_read():
    """A plan stored before the reader refused a value can hold one in its previous folder. On c410d798 the refusal named
    the problem but not the file ("nothing applied or pruned: a !!binary value ...")."""
    files = folder("reviewed: 2026-01-02")
    previous = {**files, SA_FILE: SA_TEXT.format(entry="token: !!binary aGVsbG8=")}
    with pytest.raises(ApplyRefused) as refused:
        check_plan(NAMESPACE, files, files, previous)
    assert str(refused.value) == f"nothing applied: {SA_FILE}: a !!binary value, which JSON cannot carry at line 7, column 12"


@pytest.mark.parametrize(("entry", "problem"), [("token: *EXAMPLE_MARKER", "found undefined alias"),
                                                ("token: !EXAMPLE_MARKER value", "could not determine a constructor for the tag")])
def test_a_refusal_of_the_folder_names_the_place_and_never_the_files_text(world, entry, problem):
    """Review finding 7. A plain scalar that starts with * or ! is an alias or a tag (YAML 1.2.2, 5.3), so a value such as a
    token can be read as one. On c410d798 the 409 quoted it: "found undefined alias 'EXAMPLE_MARKER'"."""
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    assert client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h).status_code == 202
    run_jobs(ctx)
    before = client.get(URL, headers=h).json()["etag"]
    git.tamper("main", SA_FILE, SA_TEXT.format(entry=entry))
    for r in (client.get(URL, headers=h),
              client.patch(URL + "?dryRun=true", json={"tier": "medium"}, headers={**h, "If-Match": before})):
        assert r.status_code == 409 and r.json()["code"] == "folder-not-yaml" and r.json()["paths"] == [SA_FILE], r.text
        assert f"{problem} at line 7, column 12" in r.json()["detail"], r.text
        assert "EXAMPLE_MARKER" not in r.text, r.text


def test_a_stored_plan_the_reader_now_refuses_is_refused_by_its_path_and_never_echoed(world, monkeypatch):
    """Review finding 7. A plan stored before #1048 can hold a value the reader now refuses, here in its previous folder. The
    first attempt is refused by check_plan; on c410d798 the :retry's watch then read the previous folder before check_plan
    (_apply_scope, unwritten_set_aside), and the YAMLError reached the worker, whose log line and job error held str() of it:
    the file's line, with the marker. Now the stored files are read first, and the refusal names the file and the place."""
    client, ctx, git, kube, validator, keys = world
    rid = a_change_after(world, "merged", "serviceaccounts.yaml", SA_TEXT.format(entry="reviewed: 2026-01-02"))
    with ctx.db.session() as s:
        row = RequestRepo(s).get(rid)
        row.plan = {**row.plan, "prev": {**(row.plan.get("prev") or {}),
                                         SA_FILE: SA_TEXT.format(entry="token: !!binary EXAMPLE_MARKER")}}
    capture = structlog.testing.LogCapture()
    monkeypatch.setattr(worker_module, "log", structlog.wrap_logger(
        structlog.ReturnLogger(), wrapper_class=structlog.BoundLogger, processors=[capture], cache_logger_on_first_use=False))
    deleted: list[tuple] = []
    monkeypatch.setattr(kube, "delete", lambda *args: deleted.append(args))
    before = len(kube.applied)
    run_jobs(ctx)
    retry(client, keys, rid)
    for _ in range(10):                                   # the retry's watch, through the worker's handler of every error
        if not Worker(ctx, "w").run_one():
            break

    v = status(client, keys, rid)
    assert kube.applied[before:] == [] and deleted == [], "nothing written or deleted"
    assert v["status"] == "sync_failed" and v["events"][-1]["event"] == "refused", notes(v)
    assert v["events"][-1]["note"].startswith(f"nothing applied: {SA_FILE}: a !!binary value, which JSON cannot carry at "
                                              "line 7, column 12"), notes(v)
    with ctx.db.session() as s:
        errors = " ".join(e or "" for e in s.execute(sql("SELECT last_error FROM jobs")).scalars())
    shown = json.dumps(v) + errors + repr(capture.entries)
    assert "EXAMPLE_MARKER" not in shown, shown


# ------------------------------------------------------------------------------------------ the second review (2166acb7)

def test_every_write_request_is_built_before_the_first_is_sent(cluster):
    """Codex's A. The client built each request at its own write, and httpx refuses a URL past 65,536 characters ("URL too
    long"): on 2166acb7 the Namespace was written, then httpx.InvalidURL at the ServiceAccount. Now ApplyDelivery has the
    client build every request first."""
    client, sent = cluster
    files = folder("reviewed: 2026-01-02")
    files[SA_FILE] = files[SA_FILE].replace("name: builder", "name: " + "a" * 65537)
    with pytest.raises(ApplyRefused, match=r"^nothing applied: ServiceAccount/a+\.\.\.: a request that cannot be built$"):
        ApplyDelivery(client).apply_folder(files, NAMESPACE)
    assert sent == [], "nothing is written"


def test_a_removal_whose_request_cannot_be_built_refuses_the_apply_before_its_first_write(cluster):
    """Codex's A, the jobs' whole apply: every PATCH and every DELETE built by prepare before the first is sent. On 2166acb7
    the jobs called apply_folder, then prune_objects: both PATCHes were sent, then httpx.InvalidURL at the DELETE
    (r2-1054/probe-a-before.txt)."""
    client, sent = cluster
    files = folder("reviewed: 2026-01-02")
    gone = {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "a" * 65537, "namespace": NAMESPACE}}
    previous = {**files, FOLDER + "gone.yaml": yaml.safe_dump(gone)}
    with pytest.raises(ApplyRefused, match=r"^nothing applied or pruned: ServiceAccount/a+\.\.\.: a request that cannot be built$"):
        ApplyDelivery(client).prepare(NAMESPACE, files, files, previous)
    assert sent == [], "nothing is written"


def test_the_write_loop_builds_no_request(cluster, monkeypatch):
    """deliver sends what prepare built: with httpx's builder made to fail after prepare, every write still goes."""
    client, sent = cluster
    delivery = ApplyDelivery(client)
    prepared = delivery.prepare(NAMESPACE, folder("reviewed: 2026-01-02"), folder("reviewed: 2026-01-02"), {})

    def built(*args, **kwargs):
        raise AssertionError("a request built in the write loop")

    monkeypatch.setattr(client._client, "build_request", built)
    assert delivery.deliver(prepared) == (2, 0)
    assert [b["kind"] for b in sent] == ["Namespace", "ServiceAccount"]


SENTINEL = "SENTINEL-7f3c-NOT-TO-BE-SHOWN"
# A Secret in the namespace's folder, holding the sentinel: as a value, as a name that is a mapping (a misindented block),
# and next to a mistake that the reader refuses (an alias, a tag, an escape and a character that the scanner quotes).
SECRETS = {
    "value": f"stringData:\n  password: {SENTINEL}\n",
    "name-mapping": "",
    "alias": f"stringData:\n  password: *{SENTINEL}\n",
    "tag": f"stringData:\n  password: !{SENTINEL} x\n",
    "escape": f'stringData:\n  password: "\\q{SENTINEL}"\n',
    "character": f"stringData:\n  password: {SENTINEL}\n  token: @{SENTINEL}\n",
}


def secret(case: str) -> str:
    name = f"{{placeholder: {SENTINEL}}}" if case == "name-mapping" else "db"
    return f"apiVersion: v1\nkind: Secret\nmetadata:\n  name: {name}\n  namespace: payments-dev\n" + SECRETS[case]


def shown(exc: BaseException) -> str:
    """Everything an exception holds that a log or a note could print: each one it chains, its text, its repr, its fields and
    the buffers of its marks."""
    out, seen = [], []
    while exc is not None and exc not in seen:
        seen.append(exc)
        out += [str(exc), repr(exc), repr(vars(exc))]
        out += [repr(vars(m)) for m in vars(exc).values() if isinstance(m, yaml.Mark)]
        exc = exc.__cause__ or exc.__context__
    return "\n".join(out)


@pytest.mark.parametrize("case", list(SECRETS))
def test_refusing_a_folder_that_holds_a_secret_never_shows_its_value(world, capsys, case):
    """The coordinator's proof for Codex's C. A Secret in the folder, its value a sentinel. Every refusal it causes, on every
    path, is searched: the API's answers (the read, the dry run, the change), the request's events and the jobs' errors as the
    database holds them, every line the API and the worker log, and each exception of the reader and of the apply's checks
    with everything it chains. On 2166acb7 the name-mapping case printed the mapping into the refusal ("Secret/{'placeholder':
    ...}"), and the reader's refusal kept PyYAML's error, the file in its mark, as its __context__."""
    client, ctx, git, kube, validator, keys = world
    h = auth(keys, "ola", **OLA)
    assert client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=h).status_code == 202
    run_jobs(ctx)
    etag = client.get(URL, headers=h).json()["etag"]
    git.tamper("main", FOLDER + "secret.yaml", secret(case))
    read = client.get(URL, headers=h)
    tag = read.json()["etag"] if read.status_code == 200 else etag
    answers = [read, client.patch(URL + "?dryRun=true", json={"tier": "medium"}, headers={**h, "If-Match": tag}),
               client.patch(URL, json={"tier": "medium"}, headers={**auth(keys, "ola", **OLA), "If-Match": tag})]
    # A name that is a mapping reads (200), and then the renderer answers 500 to the plan ("unhashable type: 'dict'",
    # render/manifests.py): a follow-up of this review. Its refusal by the apply's checks is searched below.
    codes = {"value": [200, 200, 202], "name-mapping": [200, 500, 500]}.get(case, [409, 409, 409])
    assert [r.status_code for r in answers] == codes, [r.text for r in answers]
    if case == "value":
        rid = answers[-1].json()["requestId"]
        for _ in range(30):                                   # every job, through the worker's handler of every error
            if not Worker(ctx, "w").run_one():
                break
        v = status(client, keys, rid)
        assert v["status"] == "failed" and any("kind-not-written" in (e["note"] or "") for e in v["events"]), notes(v)
        answers.append(client.get(f"/api/v1/requests/{rid}", headers=h))
    with ctx.db.session() as s:
        stored = [repr(row) for row in s.execute(sql("SELECT * FROM request_events")).all()]
        stored += [repr(row) for row in s.execute(sql("SELECT kind, last_error, payload FROM jobs")).all()]
    raised = []
    files = {**git.branches["main"]}
    files = {p: t for p, t in files.items() if p.startswith(FOLDER)}
    for call in (lambda: kube_yaml.load_all(files[FOLDER + "secret.yaml"]),
                 lambda: check_plan(NAMESPACE, files, files, files),
                 lambda: ApplyDelivery(kube).prepare(NAMESPACE, files, files, files),
                 lambda: ApplyDelivery(kube).prepare(NAMESPACE, {k: v for k, v in files.items() if not k.endswith("secret.yaml")},
                                                     {k: v for k, v in files.items() if not k.endswith("secret.yaml")}, files)):
        try:
            call()
        except Exception as exc:                              # noqa: BLE001 - each is searched below
            raised.append(shown(exc))
    assert raised, "the Secret is refused somewhere"
    logged = capsys.readouterr()
    for where, text in [("answers", "\n".join(r.text for r in answers)), ("stored", "\n".join(stored)),
                        ("exceptions", "\n".join(raised)), ("logs", logged.out + logged.err)]:
        assert SENTINEL not in text, f"the Secret's value is in the {where}"
