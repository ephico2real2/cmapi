"""#1103: every change of a namespace's folder writes the token issuer's RoleBinding, an access write too.

The folder of a namespace delivered before #24 holds token-issuer-rolebinding.yaml with the RoleBinding cmapi-token-issuer,
which bound the reader (TOKEN_ISSUER before 0974e60d); an adopted folder holds no such file (the adoption design: "The first
update of the namespace through cmapi adds it"). Only the namespace renderer wrote the binding, so a ServiceAccount request in
such a folder delivered the ServiceAccount and the issuer's list but no binding, and issuance answered 422
token-issuer-not-bound (CRC run 50c, req-20261210-0003). Each access write now writes the binding as the namespace renderer
does (core/render/manifests.py, token_issuer_file), and a folder that holds it already keeps the text Git holds.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_issuer_binding_1103.py -q -W ignore
"""
from __future__ import annotations

import pytest

from cmapi.core import kube_yaml
from cmapi.core.cluster_tokens import TOKEN_ACCOUNTS_ANNOTATION
from test_flow import AMY, OLA, auth
from test_sa_tokens_24 import FakeIssuer, headers, install_issuer
from test_serviceaccounts_23 import BASE, FOLDER, PAT, SA, deliver, etag, scc_role, seed_roles, synced_namespace

NS = "payments-dev"
ISSUER_FILE = FOLDER + "token-issuer-rolebinding.yaml"
SA_PATH = f"{BASE}/serviceaccounts/{SA['name']}"


def current_binding(instance: str, request_id: str) -> dict:
    """The RoleBinding of #24 as the namespace renderer writes it: ClusterRole cmapi-issuer for cmapi-system/cmapi-issuer."""
    return {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
            "metadata": {"name": "cmapi-issuer", "namespace": NS,
                         "labels": {"cmapi.net/cluster-id": "CRC", "cmapi.net/managed": "true"},
                         "annotations": {"cmapi.net/instance": instance, "cmapi.net/request-id": request_id}},
            "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cmapi-issuer"},
            "subjects": [{"kind": "ServiceAccount", "name": "cmapi-issuer", "namespace": "cmapi-system"}]}


def old_folder(git, kube, instance: str, *, state: str, listed: bool = True) -> None:
    """The folder in Git and the cluster as a namespace that is not current holds them. `before-24`: the RoleBinding
    cmapi-token-issuer to the reader, as the renderer wrote it before #24, in place of cmapi-issuer, in Git and live.
    `no-binding`: no binding at all, as an adoption writes the folder. `listed=False`: namespace.yaml without the issuer's
    list, which #24 added too."""
    git.branches["main"].pop(ISSUER_FILE)
    kube.objects.pop(("RoleBinding", NS, "cmapi-issuer"))
    if state == "before-24":
        old = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
               "metadata": {"name": "cmapi-token-issuer", "namespace": NS,
                            "labels": {"cmapi.net/cluster-id": "CRC", "cmapi.net/managed": "true"},
                            "annotations": {"cmapi.net/instance": instance, "cmapi.net/request-id": "req-20261101-0001"}},
               "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cmapi-token-issuer"},
               "subjects": [{"kind": "ServiceAccount", "name": "cmapi-reader", "namespace": "cmapi-system"}]}
        git.branches["main"][ISSUER_FILE] = kube_yaml.dump(old, sort_keys=False, default_flow_style=False)
        kube.objects[("RoleBinding", NS, "cmapi-token-issuer")] = old
    if not listed:
        [namespace] = kube_yaml.load_all(git.branches["main"][FOLDER + "namespace.yaml"])
        del namespace["metadata"]["annotations"][TOKEN_ACCOUNTS_ANNOTATION]
        git.branches["main"][FOLDER + "namespace.yaml"] = kube_yaml.dump(namespace, sort_keys=False, default_flow_style=False)
        del kube.objects[("Namespace", "", NS)]["metadata"]["annotations"][TOKEN_ACCOUNTS_ANNOTATION]
    git._sha("main")


def dry_runs(client, keys) -> dict[str, dict]:
    """The dry run of each access write on payments-deployer, which holds the ClusterRole edit and the SCC anyuid: the four
    access plugins, each write they offer."""
    h = auth(keys, "ola", **OLA)
    sa = SA_PATH
    calls = {
        "serviceaccounts create": ("POST", f"{BASE}/serviceaccounts", {**SA, "name": "payments-runner"}, None),
        "serviceaccounts delete": ("DELETE", sa, None, "change"),
        "sa-grants create": ("POST", f"{sa}/grants", {"kind": "ClusterRole", "name": "view"}, None),
        "sa-grants delete": ("DELETE", f"{sa}/grants/payments-deployer-edit", None, "change"),
        "scc-grants create": ("POST", f"{sa}/scc", {"scc": "nonroot-v2"}, None),
        "scc-grants delete": ("DELETE", f"{sa}/scc/anyuid", None, "change"),
        "metadata patch": ("PATCH", f"{sa}/metadata", {"labels": {"app.ephico2real.com/component": "deployer"}}, "change"),
        "metadata put": ("PUT", f"{sa}/metadata", {"labels": {**SA["labels"], "app.ephico2real.com/component": "runner"},
                                                   "annotations": SA["annotations"]}, "change"),
    }
    out = {}
    for kind, (method, path, body, precondition) in calls.items():
        extra = {"If-Match": etag(client, keys)} if precondition else {}
        r = client.request(method, f"{path}?dryRun=true", json=body, headers={**h, **extra})
        assert r.status_code == 200, (kind, r.text)
        out[kind] = r.json()
    return out


@pytest.fixture
def granted(world):
    """A synced namespace with a ServiceAccount that holds a role grant and an SCC grant, all delivered through Git."""
    client, ctx, git, kube, validator, keys = world
    seed_roles(kube)
    kube.objects[("ClusterRole", "", "system:openshift:scc:nonroot-v2")] = scc_role("nonroot-v2")
    synced_namespace(client, ctx, keys)
    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts", SA)
    deliver(client, ctx, keys, "POST", f"{SA_PATH}/grants", {"kind": "ClusterRole", "name": "edit"})
    deliver(client, ctx, keys, "POST", f"{SA_PATH}/scc", {"scc": "anyuid"}, approvers=(("amy", AMY), ("pat", PAT)))
    return world


@pytest.mark.parametrize("state,change", [("before-24", "changed"), ("no-binding", "added")])
def test_every_access_write_writes_the_issuer_binding_of_24(granted, state, change):
    """Each write of the four access plugins replaces the binding of before #24, or adds it to a folder that has none, with the
    binding that a change of the namespace writes for the same folder: one renderer for both."""
    client, ctx, git, kube, validator, keys = granted
    old_folder(git, kube, ctx.cfg.name, state=state)
    plans = dry_runs(client, keys)
    namespace_change = client.patch(f"{BASE}?dryRun=true", json={"labels": {"cmapi.net/cost-center": "cc-9999"}},
                                    headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)})
    assert namespace_change.status_code == 200, namespace_change.text
    rendered = namespace_change.json()["files"][ISSUER_FILE]
    assert kube_yaml.load_all(rendered) == [current_binding(ctx.cfg.name, "(planned)")]
    assert {kind: plan["changes"].get(ISSUER_FILE) for kind, plan in plans.items()} == {kind: change for kind in plans}
    assert {kind: plan["files"][ISSUER_FILE] for kind, plan in plans.items()} == {kind: rendered for kind in plans}


def test_a_folder_already_current_keeps_the_binding_as_git_holds_it(granted):
    """No churn: in a folder that holds the binding of #24, no access write changes token-issuer-rolebinding.yaml, and the
    deliveries of the fixture left its text and its request ID as the namespace's create wrote them."""
    client, ctx, git, kube, validator, keys = granted
    [held] = kube_yaml.load_all(git.branches["main"][ISSUER_FILE])
    items = client.get("/api/v1/requests", headers=auth(keys, "ola", **OLA)).json()["items"]
    assert sorted((i["plugin"], i["action"], i["status"]) for i in items) == [
        ("namespaces", "create", "synced"), ("sa-grants", "create", "synced"), ("scc-grants", "create", "synced"),
        ("serviceaccounts", "create", "synced")]
    [create] = [i["requestId"] for i in items if i["plugin"] == "namespaces"]
    assert held == current_binding(ctx.cfg.name, create)
    plans = dry_runs(client, keys)
    assert {kind: ISSUER_FILE in plan["changes"] for kind, plan in plans.items()} == {kind: False for kind in plans}


def test_a_current_binding_with_a_comment_keeps_gits_text(granted):
    """No churn either where Git holds the current binding with a comment: no access write changes the file, whose text stays
    as Git holds it, as each other file that the write does not change."""
    client, ctx, git, kube, validator, keys = granted
    git.branches["main"][ISSUER_FILE] = "# The token issuer's binding.\n" + git.branches["main"][ISSUER_FILE]
    git._sha("main")
    plans = dry_runs(client, keys)
    assert {kind: ISSUER_FILE in plan["changes"] for kind, plan in plans.items()} == {kind: False for kind in plans}


def test_a_metadata_write_that_changes_nothing_is_still_no_change_in_a_folder_of_before_24(granted):
    """The binding rides with a change of the folder and never makes one: a merge patch that changes no key of the
    ServiceAccount is 422 no-change, as before #1103, also where the binding would be replaced."""
    client, ctx, git, kube, validator, keys = granted
    old_folder(git, kube, ctx.cfg.name, state="before-24")
    r = client.patch(f"{SA_PATH}/metadata?dryRun=true", json={"labels": {"cmapi.net/team": "payments"}},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)})
    assert r.status_code == 422 and r.json()["code"] == "no-change", r.text


@pytest.mark.parametrize("state", ["before-24", "no-binding"])
def test_a_metadata_write_that_changes_nothing_is_no_change_where_the_namespace_lists_no_account(granted, state):
    """The Namespace's list for the issuer rides with a change of the ServiceAccounts too, and never makes one: where Git's
    namespace.yaml lists no account, the same merge patch is 422 no-change, as a write of a namespace's .../metadata that
    changes no key is (Pipeline._plan_namespace). Before, it was a request of the metadata plugin, auto-approved by
    team-metadata (environments '*' in the shipped rules), that changed namespace.yaml and the binding alone."""
    client, ctx, git, kube, validator, keys = granted
    old_folder(git, kube, ctx.cfg.name, state=state, listed=False)
    r = client.patch(f"{SA_PATH}/metadata?dryRun=true", json={"labels": {"cmapi.net/team": "payments"}},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)})
    assert r.status_code == 422 and r.json()["code"] == "no-change", r.text


def test_a_serviceaccount_made_in_a_folder_of_before_24_gets_its_token(world):
    """CRC run 50c, req-20261210-0003, end to end: a namespace delivered before #24 (the old binding, no issuer's list), a
    ServiceAccount request delivered in apply mode, then a token for it. Before #1103 the request changed namespace.yaml and
    added serviceaccounts.yaml only, cmapi-token-issuer stayed, and the token was 422 token-issuer-not-bound."""
    client, ctx, git, kube, validator, keys = world
    seed_roles(kube)
    synced_namespace(client, ctx, keys)
    old_folder(git, kube, ctx.cfg.name, state="before-24", listed=False)
    view = deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts", SA)
    ctx.registry.cache("CRC")._list("Namespace")
    install_issuer(ctx, FakeIssuer(kube))
    r = client.post(f"{SA_PATH}/tokens", json={}, headers=headers(keys))
    assert r.status_code == 200, r.text
    assert (r.json()["namespace"], r.json()["serviceAccount"]) == (NS, SA["name"])

    changes = {p: s for p, s in view["files"].items() if s != "unchanged"}
    assert changes == {FOLDER + "namespace.yaml": "changed", FOLDER + "serviceaccounts.yaml": "added", ISSUER_FILE: "changed"}
    assert kube_yaml.load_all(git.branches["main"][ISSUER_FILE]) == [current_binding(ctx.cfg.name, view["requestId"])]
    live = kube.objects[("RoleBinding", NS, "cmapi-issuer")]
    assert (live["roleRef"]["name"], live["subjects"]) == (
        "cmapi-issuer", [{"kind": "ServiceAccount", "name": "cmapi-issuer", "namespace": "cmapi-system"}])
    assert ("RoleBinding", NS, "cmapi-token-issuer") not in kube.objects       # pruned: Git no longer holds it
