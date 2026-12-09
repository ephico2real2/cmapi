"""#949: apply mode, merged path. A plan refused for a kind that cmapi does not write has a way out: `:retry`.

#924 refuses, before the first write, a plan that would write or delete an object of a kind that cmapi does not write
(`kind-not-written`). On the PR path the request ends `failed`, and the person takes the object out of the folder in Git and
sends the request again. On the merged path, a PR that a person merged, main already holds the plan, and the request ends
`sync_failed` holding the namespace. Measured on 4ff330a3 (Fable 5.2 in the review of #947): its `:retry` was refused again,
and refused with "Git main's folder differs from the approved plan" once the document was taken out of main, so only a
different change could deliver the namespace.

Now a `:retry` delivers Git main's folder when it is the approved plan with only the documents of such kinds taken out, and
leaves on the cluster, never deleting it, each object of such a kind that the plan removes. Everything else that main may
differ by is still refused, and the first attempt is unchanged.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_apply_retry_949.py -q -W ignore
"""
from __future__ import annotations

import json

import pytest
import yaml

from cmapi.core.render.manifests import WRITTEN_KINDS
from test_apply_kind_scope_924 import FOLDER, NS_DOC, POD, a_change_after, notes
from test_apply_kind_scope_947_review import change, take_out
from test_flow import OPAL, auth, run_jobs
from test_review_d_delivery import status

SA = {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "deployer", "namespace": "payments-dev"}}
CONFIG = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "settings", "namespace": "payments-dev"}}


def retry(client, keys, rid):
    r = client.post(f"/api/v1/requests/{rid}:retry", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text


def main_docs(git, kind):
    return [d for p, t in git.branches["main"].items() if p.startswith(FOLDER) and p.endswith(".yaml")
            for d in yaml.safe_load_all(t) if d and d.get("kind") == kind]


def quotas_delivered(git, kube) -> bool:
    """Each ResourceQuota of Git main's folder is on the cluster with its hard values: the approved tier change."""
    planned = main_docs(git, "ResourceQuota")
    assert planned, "main's folder holds a ResourceQuota"
    return all((kube.objects.get(kube._k("ResourceQuota", "payments-dev", d["metadata"]["name"])) or {}).get("spec", {})
               .get("hard") == d["spec"]["hard"] for d in planned)


def refused_on_merge(world, file, text):
    """payments-dev synced; `file` set by hand on main; the tier change merged by a person, then refused by watch_sync."""
    client, ctx, git, kube, validator, keys = world
    rid = a_change_after(world, "merged", file, text)
    run_jobs(ctx)
    v = status(client, keys, rid)
    assert v["status"] == "sync_failed", notes(v)
    assert "kind-not-written" in v["events"][-1]["note"], notes(v)
    assert not quotas_delivered(git, kube), "the refusal wrote nothing"
    return rid


# ---------------------------------------------------------------------------------------------- the way out, end to end

@pytest.mark.parametrize("how", ["file", "document"])
def test_a_pod_kept_in_main_is_refused_until_taken_out_then_the_retry_delivers_the_plan(world, how):
    """The proof the issue asks for: a Pod in main's folder is refused; it is taken out of main; `:retry` then delivers the
    approved plan, synced, with no other change. `file`: the Pod was the file's only document, and the person removes the
    file. `document`: the file also holds a ServiceAccount, and the person rewrites it without the Pod, so its text is not
    the plan's."""
    client, ctx, git, kube, validator, keys = world
    kept = [SA, POD] if how == "document" else [POD]
    rid = refused_on_merge(world, "serviceaccounts.yaml", yaml.safe_dump_all(kept, sort_keys=False))

    # While main still holds the Pod, a :retry is refused again, before the first write.
    before = len(kube.applied)
    retry(client, keys, rid)
    run_jobs(ctx)
    v = status(client, keys, rid)
    assert v["status"] == "sync_failed" and v["events"][-1]["event"] == "refused", notes(v)
    assert "nothing applied: Pod/web: kind-not-written" in v["events"][-1]["note"], notes(v)
    assert kube.applied[before:] == []

    if how == "file":
        take_out(git, "serviceaccounts.yaml")
    else:
        git.tamper("main", FOLDER + "serviceaccounts.yaml", "# the Pod moved to the team's own repository\n" + yaml.safe_dump(SA))
    retry(client, keys, rid)
    run_jobs(ctx)

    v = status(client, keys, rid)
    assert v["status"] == "synced", notes(v)
    assert quotas_delivered(git, kube), "the approved tier change is on the cluster"
    assert kube._k("Pod", "payments-dev", "web") not in kube.objects, "the deliverer never writes a Pod"
    assert not [a for a in kube.applied if a.startswith("Pod/")]
    if how == "document":
        assert kube._k("ServiceAccount", "payments-dev", "deployer") in kube.objects, "the rest of the file is delivered"
    applied = [e["note"] for e in v["events"] if e["event"] == "applied"]
    assert applied and "Pod/web" in applied[-1] and "kind-not-written" in applied[-1], notes(v)
    # The namespace is free again: the next change is taken, not 409 change-pending.
    assert change(client, keys, "large").status_code == 202


def test_an_object_the_change_drops_is_left_on_the_cluster_and_the_retry_delivers(world):
    """The removal side: a hand-written pod.yaml that the change drops. Main no longer holds it after the merge, so nothing in
    Git is left to take out. The retry delivers the plan and leaves the live Pod alone: cmapi never deletes a kind it does not
    write (#924)."""
    client, ctx, git, kube, validator, keys = world
    kube.apply(POD)
    rid = refused_on_merge(world, "pod.yaml", yaml.safe_dump(POD, sort_keys=False))
    assert FOLDER + "pod.yaml" not in git.branches["main"], "the merge took the file out of main"

    retry(client, keys, rid)
    run_jobs(ctx)

    v = status(client, keys, rid)
    assert v["status"] == "synced", notes(v)
    assert quotas_delivered(git, kube)
    assert kube._k("Pod", "payments-dev", "web") in kube.objects, "the Pod is not cmapi's to delete"
    applied = [e["note"] for e in v["events"] if e["event"] == "applied"][-1]
    assert "left as they are on the cluster" in applied and "Pod/web" in applied, applied


# ---------------------------------------------------------------------------------------------- what stays refused

def test_a_retry_refuses_main_that_differs_in_a_kind_cmapi_writes(world):
    """Main's folder must still be the approved plan in everything cmapi writes: a quota edited by hand is a change no one
    approved, refused before the first write."""
    client, ctx, git, kube, validator, keys = world
    rid = refused_on_merge(world, "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    take_out(git, "serviceaccounts.yaml")
    path, text = next((p, t) for p, t in git.branches["main"].items()
                      if p.startswith(FOLDER) and any(d and d.get("kind") == "ResourceQuota" for d in yaml.safe_load_all(t)))
    quota = yaml.safe_load(text)
    quota["spec"]["hard"]["requests.cpu"] = "64"
    git.tamper("main", path, yaml.safe_dump(quota, sort_keys=False))
    before = len(kube.applied)

    retry(client, keys, rid)
    run_jobs(ctx)

    v = status(client, keys, rid)
    assert v["status"] == "sync_failed" and v["events"][-1]["event"] == "refused", notes(v)
    assert "Git main's folder differs from the approved plan" in v["events"][-1]["note"], notes(v)
    assert kube.applied[before:] == []


def test_a_retry_refuses_main_that_gained_a_document_cmapi_does_not_write(world):
    """Taking the Pod out and putting a ConfigMap in another file is not the plan either."""
    client, ctx, git, kube, validator, keys = world
    rid = refused_on_merge(world, "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    take_out(git, "serviceaccounts.yaml")
    git.tamper("main", FOLDER + "settings.yaml", yaml.safe_dump(CONFIG))
    before = len(kube.applied)

    retry(client, keys, rid)
    run_jobs(ctx)

    v = status(client, keys, rid)
    assert v["status"] == "sync_failed" and v["events"][-1]["event"] == "refused", notes(v)
    assert "Git main's folder differs from the approved plan" in v["events"][-1]["note"], notes(v)
    assert kube.applied[before:] == []


def test_the_first_attempt_still_needs_main_to_be_the_plan_exactly(world):
    """Only a :retry, a person's decision after the refusal, reads main this way. A Pod taken out of main before the first
    attempt is still refused, as before #949; the retry then delivers."""
    client, ctx, git, kube, validator, keys = world
    rid = a_change_after(world, "merged", "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    take_out(git, "serviceaccounts.yaml")
    run_jobs(ctx)
    v = status(client, keys, rid)
    assert v["status"] == "sync_failed", notes(v)
    assert "Git main's folder differs from the approved plan" in v["events"][-1]["note"], notes(v)

    retry(client, keys, rid)
    run_jobs(ctx)
    assert status(client, keys, rid)["status"] == "synced"
    assert quotas_delivered(git, kube)


@pytest.mark.parametrize("file", ["serviceaccounts.yaml", "pod.yaml"])
def test_a_revert_delivers_nothing_here(world, file):
    """What docs/02 says of :revert on this path, measured: it restores the folder as it was before the plan, the Pod
    included, so the revert's own request is refused the same way and ends failed, and main keeps the change."""
    client, ctx, git, kube, validator, keys = world
    rid = refused_on_merge(world, file, yaml.safe_dump(POD, sort_keys=False))
    r = client.post(f"/api/v1/requests/{rid}:revert", headers=auth(keys, "opal", **OPAL))
    assert r.status_code == 200, r.text
    run_jobs(ctx)

    v = status(client, keys, rid)
    assert v["status"] == "reverted", notes(v)
    opened = [e["note"] for e in v["events"] if e["event"] == "revert_opened"]
    assert opened, notes(v)
    revert = status(client, keys, opened[-1])
    assert revert["status"] == "failed", notes(revert)
    assert any("Pod/web: kind-not-written" in (e["note"] or "") for e in revert["events"]), notes(revert)
    assert not quotas_delivered(git, kube), "the cluster still lacks the change that main holds"
    assert change(client, keys, "medium").json()["type"].endswith("/no-change")


# ---------------------------------------------------------------------------------------------- the comparison itself

NS_TEXT = yaml.safe_dump(NS_DOC)


@pytest.mark.parametrize(("main", "plan", "same"), [
    ({"a/namespace.yaml": NS_TEXT}, {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump(POD)}, True),
    ({"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump(SA)},
     {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump_all([SA, POD])}, True),
    ({"a/namespace.yaml": NS_TEXT, "a/sa.yaml": "# kept\n" + yaml.safe_dump(SA)},
     {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump_all([POD, SA])}, True),
    ({"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump_all([SA, POD])},
     {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump_all([SA, POD])}, False),     # still holds the Pod
    ({"a/namespace.yaml": NS_TEXT}, {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump_all([SA, POD])}, False),
    ({"a/namespace.yaml": NS_TEXT, "a/x.yaml": yaml.safe_dump(SA)},
     {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump_all([SA, POD])}, False),     # moved to another file
    ({"a/namespace.yaml": NS_TEXT, "a/cm.yaml": yaml.safe_dump(CONFIG)},
     {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump(POD)}, False),
    ({"a/namespace.yaml": "kind: [", "a/sa.yaml": ""}, {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump(POD)}, False),
], ids=["file-gone", "document-gone", "text-differs", "pod-still-there", "sa-gone-too", "moved", "configmap-added", "not-yaml"])
def test_written_documents_match(main, plan, same):
    from cmapi.core.sync import written_documents_match
    assert written_documents_match(main, plan) is same


def test_only_documents_of_kinds_cmapi_does_not_write_are_set_aside():
    from cmapi.core.sync import unwritten_set_aside
    folder = {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump_all([SA, POD]), "a/pod.yaml": yaml.safe_dump(POD),
              "a/empty.yaml": "# nothing\n"}
    kept = unwritten_set_aside(folder)
    assert kept["a/namespace.yaml"] is NS_TEXT, "a file with nothing set aside keeps its text"
    assert kept["a/empty.yaml"] == "# nothing\n"
    assert "a/pod.yaml" not in kept, "a file left with no document is no file"
    assert list(yaml.safe_load_all(kept["a/sa.yaml"])) == [SA]
    assert all(d["kind"] in WRITTEN_KINDS for t in kept.values() for d in yaml.safe_load_all(t) if d)


# ---------------------------------------------------------------------------------------------- the review of #1040
# Reviewer 1 (Codex) found each case below; reviewer 2 (Opus) reproduced each on c88f0c14 before the fix.

def account(key):
    """The ServiceAccount with one annotation whose key is `key`, a YAML key of any type."""
    return {**SA, "metadata": {**SA["metadata"], "annotations": {key: "sample"}}}


def test_a_retry_refuses_a_key_that_python_takes_as_equal_and_the_api_server_does_not(world, monkeypatch):
    """Finding 1. YAML's `true` and `1` are different keys ("Two nodes must have the same tag and content to be equal", YAML
    1.2.2, 3.2.1.3), and the deliverer's JSON writes them as two annotation names, "true" and "1". Python's True == 1, so a
    comparison of parsed values took main's `1:` for the approved `true:` and sent an annotation that no one approved."""
    client, ctx, git, kube, validator, keys = world
    rid = refused_on_merge(world, "serviceaccounts.yaml", yaml.safe_dump_all([account(True), POD], sort_keys=False))
    git.tamper("main", FOLDER + "serviceaccounts.yaml", yaml.safe_dump(account(1), sort_keys=False))
    sent, apply = [], kube.apply

    def wire(doc, *args, **kwargs):
        sent.append(json.dumps(doc))                    # the body KubeClient.apply sends (core/clients/kube.py)
        return apply(doc, *args, **kwargs)

    monkeypatch.setattr(kube, "apply", wire)
    retry(client, keys, rid)
    try:
        run_jobs(ctx)
    finally:                    # on c88f0c14 the confirming read after that write raised on the key 1 (plan_read, fnmatch)
        assert not any('"1": "sample"' in body for body in sent), sent

    v = status(client, keys, rid)
    assert v["status"] == "sync_failed" and v["events"][-1]["event"] == "refused", notes(v)
    assert "Git main's folder differs from the approved plan" in v["events"][-1]["note"], notes(v)
    assert sent == [], "nothing is written"


@pytest.mark.parametrize(("approved", "in_main"), [
    ({"annotations": {True: "sample"}}, {"annotations": {1: "sample"}}),
    ({"annotations": {1: "sample"}}, {"annotations": {1.0: "sample"}}),
    ({"automountServiceAccountToken": True}, {"automountServiceAccountToken": 1}),
], ids=["key-true-1", "key-1-1.0", "value-true-1"])
def test_written_documents_match_compares_what_the_api_server_receives(approved, in_main):
    """Finding 1, the comparison alone: each pair is equal as Python values and differs as the JSON that apply sends."""
    from cmapi.core.sync import written_documents_match

    def doc(extra):
        meta = {**SA["metadata"], **({"annotations": extra["annotations"]} if "annotations" in extra else {})}
        return {**SA, "metadata": meta, **{k: v for k, v in extra.items() if k != "annotations"}}

    plan = {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump_all([doc(approved), POD])}
    main = {"a/namespace.yaml": NS_TEXT, "a/sa.yaml": yaml.safe_dump(doc(in_main))}
    assert json.dumps(doc(approved)) != json.dumps(doc(in_main))
    assert written_documents_match(main, plan) is False


def test_a_retry_applies_the_approved_documents_in_the_approved_order():
    """Finding 1: what is applied is the approved plan with the set-aside documents taken out, in the plan's order, never Git
    main's text: two files that write one object are applied in the order that the first attempt would apply them."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from cmapi.core.sync import scoped_documents
    from cmapi.jobs.watch_sync import _apply_scope

    def text(value):
        return yaml.safe_dump({**SA, "automountServiceAccountToken": value})

    plan = {"b.yaml": text(True), "a.yaml": text(False), "pod.yaml": yaml.safe_dump(POD)}
    ctx = SimpleNamespace(git=Mock())
    ctx.git.read_folder.return_value = ({"a.yaml": text(False), "b.yaml": text(True)}, "f" * 40)
    row = SimpleNamespace(status="sync_failed", cluster_id="CRC", namespace="payments-dev", merge_sha="e" * 40)
    delivered = _apply_scope(ctx, row, plan, {}, after_retry=True).files
    assert [d["automountServiceAccountToken"] for d in scoped_documents(delivered, row.namespace)] == [True, False]


@pytest.mark.parametrize("change", ["add-empty", "rename-empty", "replace-pod", "append-sequence"])
def test_written_documents_match_keeps_every_path_and_every_document(change):
    """Finding 2: a file with no object, and a document that is not an object, are still Git main's folder. Main may differ
    from the plan only by documents of the kinds that cmapi does not write taken out."""
    from cmapi.core.sync import written_documents_match

    plan = {"a.yaml": yaml.safe_dump_all([SA, POD]), "empty.yaml": "# comment\n", "pod.yaml": yaml.safe_dump(POD)}
    main = {"a.yaml": yaml.safe_dump(SA), "empty.yaml": plan["empty.yaml"]}
    assert written_documents_match(main, plan) is True, "the plan with the Pods taken out"
    if change == "add-empty":
        main["unexpected.yaml"] = "# comment\n"
    elif change == "rename-empty":
        main["renamed.yaml"] = main.pop("empty.yaml")
    elif change == "replace-pod":
        main["pod.yaml"] = "some text\n"
    else:
        main["a.yaml"] += "---\n- sample\n"
    assert written_documents_match(main, plan) is False


def test_a_retry_refuses_main_that_gained_a_file_with_no_object(world):
    """Finding 2, end to end: a file that holds a text and no object is a change that no request made."""
    client, ctx, git, kube, validator, keys = world
    rid = refused_on_merge(world, "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    take_out(git, "serviceaccounts.yaml")
    git.tamper("main", FOLDER + "notes.yaml", "some text\n")
    before = len(kube.applied)

    retry(client, keys, rid)
    run_jobs(ctx)

    v = status(client, keys, rid)
    assert v["status"] == "sync_failed" and v["events"][-1]["event"] == "refused", notes(v)
    assert "Git main's folder differs from the approved plan" in v["events"][-1]["note"], notes(v)
    assert kube.applied[before:] == []


@pytest.mark.parametrize("retried", [False, True], ids=["no-retry", "retry"])
def test_a_watch_queued_before_the_request_failed_needs_a_retry_to_read_main_so(world, retried):
    """Finding 3: the merge queues watch_sync, and another job of the request (git_cleanup) can spend its attempts and move the
    request to sync_failed while that watch waits (worker.py _record_failure). The watch must not read main as a :retry does
    unless a person asked for one since the request failed. A :retry while that watch waits is queued onto it (uq_jobs_pending),
    and then it does."""
    from cmapi.core.db.repo import RequestRepo
    from cmapi.core.lifecycle import Event

    client, ctx, git, kube, validator, keys = world
    rid = a_change_after(world, "merged", "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    with ctx.db.session() as s:
        repo = RequestRepo(s)
        repo.move(repo.get(rid), Event.SYNC_TIMEOUT, "worker", "git_cleanup failed after 5 attempts")
    take_out(git, "serviceaccounts.yaml")
    before = len(kube.applied)
    if retried:
        retry(client, keys, rid)
    run_jobs(ctx)

    v = status(client, keys, rid)
    assert v["status"] == ("synced" if retried else "sync_failed"), notes(v)
    assert bool(kube.applied[before:]) == retried


def test_a_removed_document_of_another_api_group_never_deletes_the_object_cmapi_writes(world):
    """Finding 4 (predates #949). A DELETE names no API group: the client deletes a kind at its own path (RESOURCES). Kubernetes
    "uniquely identifies objects using a combination of four attributes: API group, Resource type, Namespace, Name" ("Object
    Names and IDs"), so a ServiceAccount of another group that the change drops is another object than the core ServiceAccount
    of that name, and the prune deleted the core one. Now it is a kind that cmapi does not write: refused before the first
    write, and a :retry sets it aside, as #949 does for a Pod."""
    client, ctx, git, kube, validator, keys = world
    kube.apply({**SA, "metadata": {**SA["metadata"], "name": "builder"}})          # the core ServiceAccount, not in Git
    foreign = {"apiVersion": "iam.example.invalid/v1", "kind": "ServiceAccount",
               "metadata": {"name": "builder", "namespace": "payments-dev"}}
    rid = a_change_after(world, "merged", "builder.yaml", yaml.safe_dump(foreign, sort_keys=False))
    run_jobs(ctx)

    core = kube._k("ServiceAccount", "payments-dev", "builder")
    v = status(client, keys, rid)
    assert core in kube.objects, "the core ServiceAccount is not the object the document named"
    assert v["status"] == "sync_failed", notes(v)
    assert "ServiceAccount.iam.example.invalid/builder: kind-not-written" in v["events"][-1]["note"], notes(v)

    retry(client, keys, rid)
    run_jobs(ctx)
    v = status(client, keys, rid)
    assert v["status"] == "synced", notes(v)
    assert core in kube.objects
    applied = [e["note"] for e in v["events"] if e["event"] == "applied"][-1]
    assert "ServiceAccount.iam.example.invalid/builder" in applied, applied


@pytest.mark.parametrize(("api_version", "deleted"), [
    ("iam.example.invalid/v1", False), ("v1/extra", False), (None, False), ("v1", True),
], ids=["other-group", "not-an-apiversion", "none", "core"])
def test_a_removal_is_deleted_only_in_the_api_group_cmapi_writes_its_kind_in(api_version, deleted):
    """Finding 4, the prune alone: refused before any DELETE unless the removed document names the kind's own group."""
    from unittest.mock import Mock

    from cmapi.core.sync import ApplyDelivery, ApplyRefused, PruneRefused, check_plan

    previous = {"old.yaml": yaml.safe_dump({**SA, "apiVersion": api_version})}
    client = Mock()
    if deleted:
        check_plan("payments-dev", {}, {}, previous)
        assert ApplyDelivery(client).prune_objects("payments-dev", {}, previous) == 1
        client.delete.assert_called_once_with("ServiceAccount", "payments-dev", "deployer")
        return
    with pytest.raises(ApplyRefused, match="kind-not-written: cmapi deletes ServiceAccount of apiVersion v1 only"):
        check_plan("payments-dev", {}, {}, previous)
    with pytest.raises(PruneRefused, match="kind-not-written"):
        ApplyDelivery(client).prune_objects("payments-dev", {}, previous)
    client.delete.assert_not_called()


def test_a_removal_of_an_older_version_of_the_same_group_is_still_deleted():
    """The group decides, not the version: "all the different versions are actually representations of the same persisted
    data" (Kubernetes, "The Kubernetes API")."""
    from unittest.mock import Mock

    from cmapi.core.sync import ApplyDelivery

    binding = {"apiVersion": "rbac.authorization.k8s.io/v1beta1", "kind": "RoleBinding",
               "metadata": {"name": "ci-view", "namespace": "payments-dev"}}
    client = Mock()
    assert ApplyDelivery(client).prune_objects("payments-dev", {}, {"old.yaml": yaml.safe_dump(binding)}) == 1
    client.delete.assert_called_once_with("RoleBinding", "payments-dev", "ci-view")


def test_a_retry_holds_the_request_against_a_revert_while_it_writes(world, monkeypatch):
    """Finding 5 (predates #949). open_revert moves the request to reverted and opens the request that restores the folder; a
    retry's watch that read sync_failed before that commit went on to write the cluster for a reverted request. The watch now
    holds the request's row from its first read to its commit, so a revert, which locks the row to move it, waits for it.
    Shown at the first write: a second connection cannot take the row (55P03, lock_not_available)."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    client, ctx, git, kube, validator, keys = world
    rid = refused_on_merge(world, "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    take_out(git, "serviceaccounts.yaml")
    apply, observed = kube.apply, []

    def lock_held(doc, *args, **kwargs):
        if not observed:
            with pytest.raises(OperationalError) as caught:
                with ctx.db.session() as other:
                    other.execute(text("SELECT request_id FROM change_requests WHERE request_id = :rid FOR UPDATE NOWAIT"),
                                  {"rid": rid}).one()
            observed.append(getattr(caught.value.orig, "sqlstate", None))
        return apply(doc, *args, **kwargs)

    monkeypatch.setattr(kube, "apply", lock_held)
    retry(client, keys, rid)
    run_jobs(ctx)
    assert observed == ["55P03"]
    assert status(client, keys, rid)["status"] == "synced"


def test_the_applied_note_names_the_revision_it_read(world):
    """Finding 6: the retry applies Git main as a person left it after the refusal, not the merge, which still holds the Pod."""
    client, ctx, git, kube, validator, keys = world
    rid = refused_on_merge(world, "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    take_out(git, "serviceaccounts.yaml")
    head = git.heads["main"]
    retry(client, keys, rid)
    run_jobs(ctx)
    v = status(client, keys, rid)
    applied = [e["note"] for e in v["events"] if e["event"] == "applied"][-1]
    assert f"from Git {head[:8]}" in applied, applied


def test_the_applied_note_names_every_object_set_aside_and_none_of_its_fields():
    """Finding 6: every object set aside is named, from the plan and from the previous folder, and nothing but its name."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from cmapi.jobs.watch_sync import _apply_scope, _left_note

    docs = [{"apiVersion": "v1", "kind": "Secret", "metadata": {"name": f"item-{i}", "annotations": {"fixture": "marker"}},
             "stringData": {"fixture": "marker"}} for i in range(12)]
    plan = {"namespace.yaml": NS_TEXT, "extra.yaml": yaml.safe_dump_all(docs)}
    previous = {"extra.yaml": yaml.safe_dump_all(docs[:11])}
    ctx = SimpleNamespace(git=Mock())
    ctx.git.read_folder.return_value = ({"namespace.yaml": NS_TEXT}, "c" * 40)
    row = SimpleNamespace(status="sync_failed", cluster_id="CRC", namespace="payments-dev", merge_sha="e" * 40)
    left = _apply_scope(ctx, row, plan, previous, after_retry=True).left
    assert set(left) == {f"Secret/item-{i}" for i in range(12)}
    note = _left_note(left)
    assert all(name in note for name in left) and "more" not in note
    assert "marker" not in note and "stringData" not in note


# ---------------------------------------------------------------------------------------------- the review of 9fc1bc58
# Reviewer 1 (Codex) found each case below in its final pass; reviewer 2 (Opus) reproduced each on 9fc1bc58 before the fix.

def test_an_explicit_null_document_counts_in_a_rewritten_file():
    """Medium 1: PyYAML builds None for a written `null` and for an empty document alike, so a `null` document could be added
    to or taken out of a rewritten file. A written null is a document; a `---` with nothing after it is none."""
    from cmapi.core.sync import written_documents_match

    kept, pod, null = yaml.safe_dump(SA), "---\n" + yaml.safe_dump(POD), "---\nnull\n"
    plan, with_null = {"mixed.yaml": kept + pod}, {"mixed.yaml": kept + null + pod}
    assert written_documents_match({"mixed.yaml": kept + null}, plan) is False, "a null document added"
    assert written_documents_match({"mixed.yaml": kept}, with_null) is False, "a null document taken out"
    assert written_documents_match({"mixed.yaml": kept + null}, with_null) is True
    assert written_documents_match({"mixed.yaml": kept + "---\n"}, plan) is True, "an empty document is none"


@pytest.mark.parametrize("before", ["foreign-only", "both"])
def test_a_core_object_of_the_same_name_does_not_hide_a_removal_of_another_group(before):
    """Medium 2: removed_objects names an object by kind, namespace and name, so a core ServiceAccount that the plan keeps hid the
    removal of the ServiceAccount of another group with that name, which was then neither refused nor set aside by a person's
    :retry. Each removal is now matched with its group: refused before the first write, and a retry sets it aside."""
    from unittest.mock import Mock

    from cmapi.core.sync import ApplyDelivery, ApplyRefused, check_plan, unwritten_set_aside

    core = {"sa.yaml": yaml.safe_dump(SA)}
    foreign = {"foreign.yaml": yaml.safe_dump({**SA, "apiVersion": "iam.example.invalid/v1"})}
    previous = {**core, **foreign} if before == "both" else foreign
    with pytest.raises(ApplyRefused, match="ServiceAccount.iam.example.invalid/deployer: kind-not-written"):
        check_plan("payments-dev", core, core, previous)
    projected = unwritten_set_aside(previous)
    check_plan("payments-dev", core, core, projected)
    client = Mock()
    assert ApplyDelivery(client).prune_objects("payments-dev", core, projected) == 0
    client.delete.assert_not_called()


@pytest.mark.parametrize("attempts", [1, 5], ids=["retrying", "spent"])
@pytest.mark.parametrize("kind", ["watch_sync", "open_revert"])
def test_a_failure_is_recorded_in_the_lock_order_of_its_handler(world, kind, attempts):
    """Medium 3, on two connections. watch_sync and open_revert lock the request, then their job (the fence, the worker's lease
    check). The failure of such a job was recorded job first, then request (worker.py _record_failure): a handler of the same
    job resumed after its lease passed on would hold the request and wait for the job while the recording held the job and
    waited for the request, a deadlock. Connection A holds the request as such a handler does; the recording, on its own
    connection, must then wait without holding the job, so A takes the job at once (NOWAIT)."""
    import threading
    import time

    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from cmapi.core.db.repo import JobRepo, RequestRepo
    from cmapi.worker import Worker

    client, ctx, git, kube, validator, keys = world
    rid = refused_on_merge(world, "serviceaccounts.yaml", yaml.safe_dump(POD, sort_keys=False))
    with ctx.db.session() as s:
        jid = JobRepo(s).enqueue(kind, request_id=rid, cluster_id="CRC").job_id
        generation = s.execute(text("UPDATE jobs SET locked_by = 'w2', lease_generation = lease_generation + 1, "
                                    "locked_until = now() + interval '5 minutes' WHERE job_id = :id RETURNING lease_generation"),
                               {"id": jid}).scalar_one()
    failed: list[BaseException] = []

    def record():
        try:
            Worker(ctx, "w2")._record_failure(jid, kind, rid, attempts, generation, "RuntimeError: fixture")
        except BaseException as exc:                       # noqa: BLE001 - reported by the assertion below
            failed.append(exc)

    job_free = None
    with ctx.db.session() as a:
        RequestRepo(a).get_for_update(rid)                 # A: the handler holds the request
        recording = threading.Thread(target=record)
        recording.start()
        deadline = time.monotonic() + 10
        with ctx.db.session() as probe:                    # until the recording waits on a lock
            while time.monotonic() < deadline and not probe.execute(text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
                    )).scalar_one():
                time.sleep(0.05)
        try:
            a.execute(text("SELECT job_id FROM jobs WHERE job_id = :id FOR UPDATE NOWAIT"), {"id": jid}).one()
            job_free = True
        except OperationalError as exc:
            job_free = getattr(exc.orig, "sqlstate", None)
            a.rollback()
    recording.join(30)
    assert job_free is True, f"the recording held the job while it waited for the request ({job_free})"
    assert not recording.is_alive() and failed == []
    with ctx.db.session() as s:
        assert "RuntimeError: fixture" in (s.execute(text("SELECT last_error FROM jobs WHERE job_id = :id"), {"id": jid})
                                           .scalar_one() or "") or attempts == 5
        assert any(e.event == "error" for e in RequestRepo(s).events(rid))


def test_the_note_names_only_objects_whose_identity_is_text():
    """Medium 4: a name with a mapping for its namespace or its kind (a misindented block) was written into the note of
    `applied` whole. Such a document names no object, so the note leaves it out."""
    from cmapi.core.sync import set_aside_names

    valid = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "fixture"}}
    misplaced = {"fixture-field": "public-marker"}
    docs = [valid, {**valid, "metadata": {"name": "broken", "namespace": misplaced}}, {**valid, "kind": misplaced}]
    assert set_aside_names("payments-dev", {"mixed.yaml": yaml.safe_dump_all(docs)}) == ["Secret/fixture"]
