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
