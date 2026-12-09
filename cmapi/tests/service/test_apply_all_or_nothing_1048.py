"""#1048: an apply writes every approved document or none, and the plan's dry run and the apply agree on every value.

A plain date in a document of a namespace's folder (`reviewed: 2026-01-02`, in a file that a change keeps as Git holds it)
is a YAML 1.1 timestamp, which PyYAML builds as a datetime.date. KubeClient.apply serialised each document with json.dumps
only at its own write, so the apply wrote the documents before it and then raised TypeError: the cluster was left with part
of the plan, which check_plan's "nothing applied in part" (#924) promised against.

Now the reader gives a timestamp's text, which is what kubectl and Argo CD send (sigs.k8s.io/yaml; kubectl 1.37.1, measured
in docs/reviews/2026-12-08-issue-1048), and refuses at its place a value that JSON cannot carry, which kubectl either refuses
too or sends without the type its tag declared. Every apply body is built before the first write, so an apply writes all
of the plan or nothing. The plan's gate (Pipeline._read_folder, #680) and the apply read the folder with that one reader,
so the dry run refuses exactly what the apply would refuse, and accepts exactly what it sends.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_all_or_nothing_1048.py -q -W ignore
"""
from __future__ import annotations

import json
from contextlib import closing
from functools import partial

import httpx
import pytest
import yaml

from cmapi.core.clients.kube import KubeClient
from cmapi.core.sync import ApplyDelivery, ApplyRefused, check_plan
from test_apply_kind_scope_924 import FOLDER, NS_DOC, a_change_after, notes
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
# (the table of docs/reviews/2026-12-08-issue-1048/README.md). sigs.k8s.io/yaml gives a timestamp's text.
SENT_AS_TEXT = [
    ("reviewed: 2026-01-02", {"reviewed": "2026-01-02"}),
    ("stamp: 2001-12-14t21:59:43.10-05:00", {"stamp": "2001-12-14t21:59:43.10-05:00"}),
    ("spaced: 2001-12-14 21:59:43.10 -5", {"spaced": "2001-12-14 21:59:43.10 -5"}),
    ("tagged: !!timestamp 2026-01-02", {"tagged": "2026-01-02"}),
    ("2026-01-02: date-as-key", {"2026-01-02": "date-as-key"}),
]
# Each entry that JSON cannot carry, the problem the reader names, and its column on line 7.
REFUSED = [
    ("binary: !!binary aGVsbG8=", "a !!binary value, which JSON cannot carry", 13),
    ("set: !!set {a, b}", "a !!set value, which JSON cannot carry", 10),
    ("omap: !!omap [{a: x}, {b: y}]", "a !!omap value, which JSON cannot carry", 11),
    ("pairs: !!pairs [{a: x}, {a: y}]", "a !!pairs value, which JSON cannot carry", 12),
    ("nan: .nan", "a float that is not finite, which JSON cannot carry", 10),
    ("~: null-key", "a null key, which JSON cannot carry", 5),
    ("1.5: float-key", "a float key, which JSON cannot carry", 5),
]


def folder(entry: str) -> dict[str, str]:
    """The Namespace first, then the ServiceAccount whose annotation is `entry`: the order apply_folder writes them in."""
    return {FOLDER + "namespace.yaml": yaml.safe_dump(NS_DOC), SA_FILE: SA_TEXT.format(entry=entry)}


@pytest.fixture
def cluster(monkeypatch):
    """The real KubeClient over a transport that answers each server-side apply as the API server does, and records each
    body as the server parses it. So a body is exactly what KubeClient.apply sends."""
    sent: list[dict] = []

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.method == "PATCH" and request.headers["Content-Type"] == "application/apply-patch+yaml"
        sent.append(json.loads(request.content))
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

    from cmapi.core import kube_yaml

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


class _Deliverer:
    """A deliverer that keeps the body each apply sends, serialised as KubeClient.apply serialises it."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def apply(self, doc, field_manager="cmapi-deliverer"):
        self.sent.append(json.loads(json.dumps(doc, allow_nan=False)))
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
