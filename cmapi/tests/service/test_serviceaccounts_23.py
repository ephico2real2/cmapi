"""Story #23: ServiceAccounts, their role grants and their SCC grants, through normal approval and GitOps.

The acceptance criteria, one section each:

1. SA create and delete, Role and ClusterRole grants and SCC grants use normal approval and GitOps.
2. Denied roles and SCCs, and cross-namespace subjects, are refused.
3. User and group grant writes are unavailable.
4. An approved namespace edit grant plus a configured anyuid SCC is auditable end to end.

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_serviceaccounts_23.py -q -W ignore
"""
from __future__ import annotations

import uuid

import pytest
import yaml
from sqlalchemy import select

from cmapi.core.access import AccessSettings, scc_role_problem, unsafe_rules
from cmapi.core.access_plan import create_grant, plan_access
from cmapi.core.approvals import ApprovalRules
from cmapi.core.db.models import AuditEventRow
from cmapi.core.identity.claims import Identity
from cmapi.core.plan_read import read_plan
from test_flow import AMY, NS, OLA, OPAL, auth, run_jobs

BASE = "/api/v1/clusters/CRC/namespaces/payments-dev"
FOLDER = "clusters/CRC/namespaces/payments-dev/"
PAT = dict(roles=["cmapi-approver"], groups=["/cmapi/app-cmapi-rbac-approver-platform"])
VIEWER = dict(roles=["cmapi-viewer"], groups=["/cmapi/app-cmapi-rbac-viewer"])
SA = {"name": "payments-deployer", "labels": {"cmapi.net/team": "payments"},
      "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}, "justification": "The pipeline deploys with it"}

# The live rules of the roles these tests bind, in the shape the API server serves them. edit and admin as Kubernetes'
# bootstrap policy writes them, cut to the rules that decide (RBAC, "User-facing roles"): edit impersonates the namespace's
# ServiceAccounts and writes no RBAC object; admin writes RoleBindings.
EDIT = [{"apiGroups": [""], "resources": ["pods", "services", "configmaps", "secrets"], "verbs": ["*"]},
        {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["*"]},
        {"apiGroups": [""], "resources": ["serviceaccounts"], "verbs": ["impersonate"]}]
VIEW = [{"apiGroups": [""], "resources": ["pods", "services"], "verbs": ["get", "list", "watch"]}]
ADMIN = [*EDIT, {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["rolebindings", "roles"],
                 "verbs": ["create", "delete", "get", "list", "patch", "update"]}]


def scc_role(scc: str) -> dict:
    """OpenShift's ClusterRole of one default SCC (cluster-kube-apiserver-operator, release-4.18, bindata/bootkube/scc-manifests)."""
    return {"kind": "ClusterRole", "metadata": {"name": f"system:openshift:scc:{scc}"},
            "rules": [{"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"],
                       "resourceNames": [scc], "verbs": ["use"]}]}


def seed_roles(kube) -> None:
    for name, rules in (("edit", EDIT), ("view", VIEW), ("admin", ADMIN)):
        kube.objects[("ClusterRole", "", name)] = {"kind": "ClusterRole", "metadata": {"name": name}, "rules": rules}
    for scc in ("anyuid", "privileged"):
        role = scc_role(scc)
        kube.objects[("ClusterRole", "", role["metadata"]["name"])] = role


def role(kube, name: str, rules: list) -> None:
    kube.objects[("Role", "payments-dev", name)] = {"kind": "Role", "metadata": {"name": name, "namespace": "payments-dev"},
                                                    "rules": rules}


def synced_namespace(client, ctx, keys) -> None:
    r = client.post("/api/v1/clusters/CRC/namespaces", json=NS, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202 and r.json()["status"] == "approved", r.text
    run_jobs(ctx)
    assert client.get(f"/api/v1/requests/{r.json()['requestId']}", headers=auth(keys, "ola", **OLA)).json()["status"] == "synced"


def etag(client, keys, path=BASE) -> str:
    return '"' + client.get(path, headers=auth(keys, "ola", **OLA)).json()["etag"] + '"'


def approve_all(client, ctx, keys, rid: str, *approvers) -> dict:
    for name, who in approvers:
        r = client.post(f"/api/v1/requests/{rid}:approve", json={"comment": "reviewed"}, headers=auth(keys, name, **who))
        assert r.status_code == 200, r.text
    run_jobs(ctx)
    return client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()


def deliver(client, ctx, keys, method: str, path: str, body=None, *, approvers=(("amy", AMY),), headers=None) -> dict:
    """One write, approved by `approvers`, then the worker's jobs: the request as it ends."""
    h = {**auth(keys, "ola", **OLA), **(headers or {})}
    r = client.request(method, path, json=body, headers=h)
    assert r.status_code == 202, r.text
    if approvers:
        assert r.json()["status"] == "pending_approval", r.json()["approval"]
    else:
        assert r.json()["status"] == "approved", r.json()["approval"]
    view = approve_all(client, ctx, keys, r.json()["requestId"], *approvers)
    assert view["status"] == "synced", [(e["event"], e.get("note"), e.get("detail")) for e in view["events"]]
    return view


@pytest.fixture
def sa_world(world):
    client, ctx, git, kube, validator, keys = world
    seed_roles(kube)
    synced_namespace(client, ctx, keys)
    return world


def with_sa(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    return deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts", SA)


def changed(view: dict) -> dict:
    """The files a request changes: its `files` also names each file of the folder that it keeps, as `unchanged`."""
    return {p: state for p, state in view["files"].items() if state != "unchanged"}


def binding(kube, name: str) -> dict | None:
    return kube.objects.get(("RoleBinding", "payments-dev", name))


# ---------------------------------------------------------------------------------------------------- 1. approval and GitOps


def test_a_serviceaccount_is_created_and_deleted_through_approval_and_git(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    r = client.post(f"{BASE}/serviceaccounts?dryRun=true", json=SA, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 200, r.text
    plan = r.json()
    # The token issuer's list on the Namespace (#24) names the folder's ServiceAccounts, so it changes in the same request.
    assert plan["changes"] == {FOLDER + "serviceaccounts.yaml": "added", FOLDER + "namespace.yaml": "changed"}
    ns_doc = yaml.safe_load(plan["files"][FOLDER + "namespace.yaml"])
    assert ns_doc["metadata"]["annotations"]["cmapi.net/token-serviceaccounts"] == "payments-deployer"
    assert plan["approval"]["slots"][0]["group"] == "approver-platform"        # dev create: 1, approval in cmapi
    assert git.prs == {} or all(p["state"] == "merged" for p in git.prs.values())

    view = with_sa(sa_world)
    assert view["plugin"] == "serviceaccounts" and view["action"] == "create"
    sa = kube.objects[("ServiceAccount", "payments-dev", "payments-deployer")]
    assert sa["metadata"]["labels"]["cmapi.net/managed"] == "true" and sa["metadata"]["labels"]["cmapi.net/team"] == "payments"
    assert sa["metadata"]["annotations"]["cmapi.net/request-id"] == view["requestId"]
    assert "payments-deployer" in git.branches["main"][FOLDER + "serviceaccounts.yaml"]
    listed = client.get(f"{BASE}/serviceaccounts", headers=auth(keys, "viewer", **VIEWER)).json()["items"]
    assert [(i["name"], i["managed"], i["onCluster"]) for i in listed] == [("payments-deployer", True, True)]

    # The delete needs If-Match, approval, and goes through Git as the create did.
    r = client.delete(f"{BASE}/serviceaccounts/payments-deployer", headers=auth(keys, "ola", **OLA))
    assert r.status_code == 428, r.text
    # A removal keeps the namespace and its folder: a change, which dev's rules (change: 0) take without an approver.
    gone = deliver(client, ctx, keys, "DELETE", f"{BASE}/serviceaccounts/payments-deployer", approvers=(),
                   headers={"If-Match": etag(client, keys, f"{BASE}/serviceaccounts/payments-deployer")})
    assert gone["action"] == "remove" and changed(gone) == {FOLDER + "serviceaccounts.yaml": "removed",
                                                             FOLDER + "namespace.yaml": "changed"}
    live_ns = kube.objects[("Namespace", "", "payments-dev")]["metadata"]["annotations"]
    assert live_ns["cmapi.net/token-serviceaccounts"] == ""
    assert ("ServiceAccount", "payments-dev", "payments-deployer") not in kube.objects
    assert FOLDER + "serviceaccounts.yaml" not in git.branches["main"]


def test_role_and_clusterrole_grants_go_through_approval_and_git(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    role(kube, "deployer", [{"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get", "patch"]}])
    grants = f"{BASE}/serviceaccounts/payments-deployer/grants"
    edit = deliver(client, ctx, keys, "POST", grants, {"kind": "ClusterRole", "name": "edit", "justification": "deploys"})
    assert edit["plugin"] == "sa-grants" and changed(edit) == {FOLDER + "rolebindings.yaml": "added"}
    local = deliver(client, ctx, keys, "POST", grants, {"kind": "Role", "name": "deployer"})
    assert changed(local) == {FOLDER + "rolebindings.yaml": "changed"}
    assert binding(kube, "payments-deployer-edit")["roleRef"] == {"apiGroup": "rbac.authorization.k8s.io",
                                                                   "kind": "ClusterRole", "name": "edit"}
    assert binding(kube, "payments-deployer-role-deployer")["roleRef"]["kind"] == "Role"
    listed = client.get(grants, headers=auth(keys, "viewer", **VIEWER)).json()
    assert [(i["name"], i["kind"], i["role"], i["managed"], i["onCluster"], i["inGit"]) for i in listed["items"]] == [
        ("payments-deployer-edit", "ClusterRole", "edit", True, True, True),
        ("payments-deployer-role-deployer", "Role", "deployer", True, True, True)]

    # The grant that is there already is a conflict, not a second binding.
    r = client.post(grants, json={"kind": "ClusterRole", "name": "edit"}, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 409 and r.json()["code"] == "grant-exists" and r.json()["grant"] == "payments-deployer-edit"

    removed = deliver(client, ctx, keys, "DELETE", f"{grants}/payments-deployer-edit", approvers=(),
                      headers={"If-Match": listed["etag"].join('""')})
    assert removed["action"] == "remove" and binding(kube, "payments-deployer-edit") is None
    assert binding(kube, "payments-deployer-role-deployer") is not None


def test_deleting_a_serviceaccount_takes_its_grants_with_it(sa_world):
    """A grant left behind would give its role to a ServiceAccount of the same name made later."""
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/payments-deployer/grants", {"kind": "ClusterRole", "name": "view"})
    r = client.delete(f"{BASE}/serviceaccounts/payments-deployer?dryRun=true",
                      headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)})
    assert r.status_code == 200, r.text
    assert r.json()["changes"] == {FOLDER + "serviceaccounts.yaml": "removed", FOLDER + "rolebindings.yaml": "removed",
                                   FOLDER + "namespace.yaml": "changed"}


def test_a_namespace_change_keeps_the_serviceaccounts_and_grants_as_git_holds_them(sa_world):
    """The namespace renderer no longer writes these files (core/access.py): a label change of the namespace leaves the
    ServiceAccount's own labels and request ID, and every grant, as they are."""
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/payments-deployer/grants", {"kind": "ClusterRole", "name": "edit"})
    before = {p: git.branches["main"][FOLDER + p] for p in ("serviceaccounts.yaml", "rolebindings.yaml")}
    r = client.patch(f"{BASE}?dryRun=true", json={"labels": {"cmapi.net/cost-center": "cc-9999"}},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)})
    assert r.status_code == 200, r.text
    assert set(r.json()["changes"]) == {FOLDER + "namespace.yaml"}
    assert before == {p: git.branches["main"][FOLDER + p] for p in before}


def test_serviceaccount_metadata_is_patched_and_replaced_through_approval(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    path = f"{BASE}/serviceaccounts/payments-deployer/metadata"
    got = client.get(path, headers=auth(keys, "viewer", **VIEWER))
    assert got.status_code == 200 and got.headers["ETag"] == f'"{got.json()["etag"]}"'
    assert got.json()["labels"]["cmapi.net/team"] == {"value": "payments", "owner": "governed"}
    assert got.json()["labels"]["cmapi.net/managed"]["owner"] == "system"

    assert client.patch(path, json={"labels": {"app.ephico2real.com/component": "deployer"}},
                        headers=auth(keys, "ola", **OLA)).status_code == 428
    refused = client.patch(path, json={"labels": {"cmapi.net/managed": "false"}},
                           headers={**auth(keys, "ola", **OLA), "If-Match": got.headers["ETag"]})
    assert refused.status_code == 422 and refused.json()["errors"][0]["code"] == "reserved_key", refused.text

    dry = client.patch(f"{path}?dryRun=true", json={"labels": {"app.ephico2real.com/component": "deployer"}},
                       headers={**auth(keys, "ola", **OLA), "If-Match": got.headers["ETag"]})
    assert dry.status_code == 200, dry.text
    assert dry.json()["metadataDiff"]["labels"] == {"app.ephico2real.com/component": {"before": None, "after": "deployer",
                                                                                        "source": "request"}}
    # The team-metadata policy covers a change of team keys alone (plugin metadata, keyClasses team): auto-approved.
    assert dry.json()["approval"]["auto"] == "auto:team-metadata"
    r = client.patch(path, json={"labels": {"app.ephico2real.com/component": "deployer"}},
                     headers={**auth(keys, "ola", **OLA), "If-Match": got.headers["ETag"]})
    assert r.status_code == 202 and r.json()["plugin"] == "metadata" and r.json()["action"] == "patch", r.text
    run_jobs(ctx)
    assert client.get(f"/api/v1/requests/{r.json()['requestId']}", headers=auth(keys, "ola", **OLA)).json()["status"] == "synced"
    live = kube.objects[("ServiceAccount", "payments-dev", "payments-deployer")]["metadata"]["labels"]
    assert live["app.ephico2real.com/component"] == "deployer"

    # PUT replaces the governed and team keys: the team label it leaves out goes, the system keys stay.
    put = client.put(f"{path}?dryRun=true", json={"labels": {"cmapi.net/team": "payments"},
                                                  "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}},
                     headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys, path)})
    assert put.status_code == 200, put.text
    assert put.json()["metadataDiff"]["labels"] == {"app.ephico2real.com/component": {"before": "deployer", "after": None,
                                                                                        "source": "request"}}
    text = put.json()["files"][FOLDER + "serviceaccounts.yaml"]
    assert "cmapi.net/managed: 'true'" in text or 'cmapi.net/managed: "true"' in text


def test_a_grant_request_always_carries_the_cluster_roles_fact(sa_world):
    """#257, carried to story #23: the planner sets clusterRoles on every grant, so a policy that limits roles reads it."""
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    role(kube, "deployer", [{"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["get"]}])
    who = Identity(sub="sub-ola", username="ola", kind="user", client_id="cmapi-portal", email="ola@ephico2real.com",
                   roles=frozenset(OLA["roles"]), employee_id="1001")
    for kind, name, expected in (("ClusterRole", "edit", ["edit"]), ("Role", "deployer", [])):
        plan = plan_access(ctx.pipeline, who, "CRC", "payments-dev", create_grant("payments-deployer", kind, name),
                           plugin="sa-grants", action="create", permission="grants:write", body={})
        assert plan.facts["clusterRoles"] == expected and plan.facts["roleKind"] == kind


def test_a_policy_that_limits_roles_never_matches_a_request_without_them():
    """approvals.py matched `set(f.get("clusterRoles", [])) <= set(policy)`: a missing fact was the empty set, which matched
    every policy, so baseline-sa-grants would have approved any role (#257). Fail closed now."""
    rules = ApprovalRules({
        "defaults": {"group": "approver-platform"}, "environments": {"rnd": {"create": 1}},
        "autoApproval": {"enabled": True, "policies": [{"name": "baseline-sa-grants", "match": {
            "plugin": "sa-grants", "actions": ["create"], "environments": ["rnd"], "clusterRoles": ["view", "edit"]}}]}})
    facts = {"plugin": "sa-grants", "action": "create", "environment": "rnd", "capacity": "fits", "warnings": []}
    assert rules.decide({**facts, "clusterRoles": ["edit"]}).auto == "auto:baseline-sa-grants"
    for missing in ({}, {"clusterRoles": []}, {"clusterRoles": ["admin"]}, {"clusterRoles": ["edit", "admin"]}):
        assert rules.decide({**facts, **missing}).auto is None, missing


# ---------------------------------------------------------------------------------------------------- 2. refusals


def refusal(client, keys, path, body):
    r = client.post(f"{path}?dryRun=true", json=body, headers=auth(keys, "ola", **OLA))
    return r.status_code, r.json()


def test_denied_roles_and_sccs_are_refused(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    grants = f"{BASE}/serviceaccounts/payments-deployer/grants"
    scc = f"{BASE}/serviceaccounts/payments-deployer/scc"
    role(kube, "binder", [{"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["rolebindings"], "verbs": ["create"]}])
    role(kube, "escalator", [{"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["roles"], "verbs": ["escalate"]}])
    role(kube, "impersonator", [{"apiGroups": [""], "resources": ["users", "groups"], "verbs": ["impersonate"]}])
    role(kube, "scc-user", [{"apiGroups": ["security.openshift.io"], "resources": ["securitycontextconstraints"],
                             "resourceNames": ["privileged"], "verbs": ["use"]}])
    role(kube, "everything", [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}])
    role(kube, "admin", ADMIN)              # a Role named admin is not the ClusterRole admin: no exemption

    status, body = refusal(client, keys, grants, {"kind": "ClusterRole", "name": "cluster-admin"})
    assert status == 422 and body["errors"][0]["code"] == "not_allowlisted", body
    for name in ("binder", "escalator", "impersonator", "scc-user", "everything", "admin"):
        status, body = refusal(client, keys, grants, {"kind": "Role", "name": name})
        assert status == 422 and {e["code"] for e in body["errors"]} == {"role_unsafe"}, (name, body)
    status, body = refusal(client, keys, grants, {"kind": "Role", "name": "missing"})
    assert status == 422 and body["errors"][0]["code"] == "role_not_found", body

    # An allowlisted ClusterRole whose live rules were widened is refused too: the grant binds what the cluster holds.
    kube.objects[("ClusterRole", "", "edit")]["rules"] = ADMIN
    status, body = refusal(client, keys, grants, {"kind": "ClusterRole", "name": "edit"})
    assert status == 422 and body["errors"][0]["code"] == "role_unsafe", body

    status, body = refusal(client, keys, scc, {"scc": "privileged"})
    assert status == 422 and body["errors"][0]["code"] == "not_allowlisted", body
    # nonroot-v2 is on the default allowlist, and this cluster has no ClusterRole for it.
    status, body = refusal(client, keys, scc, {"scc": "nonroot-v2"})
    assert status == 422 and body["errors"][0]["code"] == "scc_role_unusable", body
    kube.objects[("ClusterRole", "", "system:openshift:scc:anyuid")]["rules"].append(
        {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get"]})
    status, body = refusal(client, keys, scc, {"scc": "anyuid"})
    assert status == 422 and body["errors"][0]["code"] == "scc_role_unusable", body

    # Nothing was opened: every refusal was a plan.
    assert client.get("/api/v1/requests?status=pending_approval", headers=auth(keys, "ola", **OLA)).json()["page"]["total"] == 0


def test_the_allowlists_follow_access_yaml():
    settings = AccessSettings.parse({"clusterRoles": ["view"], "sccs": ["nonroot-v2"],
                                     "environments": {"dev": {"sccs": ["nonroot-v2", "anyuid"]}}}, {"rnd", "dev"})
    assert settings.allowlist("rnd").sccs == ("nonroot-v2",) and settings.allowlist("dev").sccs == ("nonroot-v2", "anyuid")
    assert settings.allowlist("dev").cluster_roles == ("view",)
    assert AccessSettings.parse(None, {"dev"}).allowlist("dev").cluster_roles == ("view", "edit", "admin")
    for raw, word in (({"environments": {"prod": {}}}, "not an environment"),
                      ({"clusterRoles": ["system:openshift:scc:privileged"]}, "name the SCC in sccs"),
                      ({"sccs": ["Not_A_Name"]}, "not an SCC name"), ({"roles": []}, "unknown key")):
        with pytest.raises(ValueError, match=word):
            AccessSettings.parse(raw, {"rnd", "dev"})


def test_access_yaml_may_not_name_cmapis_own_clusterroles():
    """cmapi's own ClusterRoles are bound to cmapi's ServiceAccounts alone (#919's review): cmapi-issuer in a team's namespace
    would let its ServiceAccount create any ServiceAccount's token there, outside the issuer's admission policy. The chart
    refuses the same names at render (test_review_g_chart.py)."""
    names = ("cmapi-deliverer", "cmapi-issuer", "cmapi-reader", "cmapi-token-issuer")
    for name in names:
        for raw in ({"clusterRoles": ["view", name]}, {"environments": {"dev": {"clusterRoles": [name]}}}):
            with pytest.raises(ValueError, match=f"{name} is cmapi's own ClusterRole"):
                AccessSettings.parse(raw, {"rnd", "dev"})
    from cmapi.core.access import RESERVED_CLUSTER_ROLES
    assert RESERVED_CLUSTER_ROLES == names


def test_the_unsafe_rules_are_the_ones_that_reach_beyond_the_namespace():
    assert unsafe_rules(EDIT) == [] and unsafe_rules(VIEW) == []
    assert unsafe_rules(ADMIN) == ["it may create/delete/patch/update rolebindings/roles"]
    # The owner's admin (2026-12-02): its RBAC writes alone are exempt; escalate, bind, impersonation and SCC use are not.
    assert unsafe_rules(ADMIN, exempt_rbac_writes=True) == []
    bind = {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["clusterroles"], "verbs": ["bind"]}
    assert unsafe_rules([*ADMIN, bind], exempt_rbac_writes=True) == ["it may bind clusterroles"]
    assert scc_role_problem(scc_role("anyuid"), "anyuid") is None
    assert "no ClusterRole" in scc_role_problem(None, "anyuid")
    assert "more than use" in scc_role_problem(scc_role("privileged"), "anyuid")


def test_a_cross_namespace_subject_cannot_be_sent_and_never_rendered(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    grants = f"{BASE}/serviceaccounts/payments-deployer/grants"
    for extra in ({"subjects": [{"kind": "ServiceAccount", "name": "x", "namespace": "other"}]}, {"namespace": "other"},
                  {"serviceAccountNamespace": "other"}):
        status, body = refusal(client, keys, grants, {"kind": "ClusterRole", "name": "edit", **extra})
        assert status == 422 and body["code"] == "validation-failed", (extra, body)
    status, body = refusal(client, keys, grants, {"kind": "ClusterRole", "name": "edit"})
    assert status == 200, body
    doc = yaml.safe_load(body["files"][FOLDER + "rolebindings.yaml"])
    assert doc["subjects"] == [{"kind": "ServiceAccount", "name": "payments-deployer", "namespace": "payments-dev"}]
    # The ServiceAccount of the path must be one of this namespace that cmapi manages: another namespace's is not here.
    status, body = refusal(client, keys, "/api/v1/clusters/CRC/namespaces/payments-dev/serviceaccounts/other-sa/grants",
                           {"kind": "ClusterRole", "name": "edit"})
    assert status == 404 and body["code"] == "object-not-found", body


def test_a_platform_or_unmanaged_serviceaccount_is_not_taken_over(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts", {**SA, "name": "builder"})
    assert status == 422 and body["code"] == "reserved-serviceaccount", body
    kube.objects[("ServiceAccount", "payments-dev", "legacy")] = {"kind": "ServiceAccount",
                                                                  "metadata": {"name": "legacy", "namespace": "payments-dev"}}
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts", {**SA, "name": "legacy"})
    assert status == 409 and body["code"] == "serviceaccount-exists-unmanaged", body
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts/legacy/grants", {"kind": "ClusterRole", "name": "edit"})
    assert status == 404, body
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts", {**SA, "labels": {}})
    assert status == 422 and body["errors"][0]["code"] == "missing_required_key", body


# ---------------------------------------------------------------------------------------------------- 3. no user or group grants


def test_user_and_group_grant_writes_are_unavailable(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    grants = f"{BASE}/serviceaccounts/payments-deployer/grants"
    for body in ({"kind": "User", "name": "edit"}, {"kind": "Group", "name": "edit"},
                 {"kind": "ClusterRole", "name": "edit", "subjects": [{"kind": "User", "name": "ola"}]},
                 {"kind": "ClusterRole", "name": "edit", "user": "ola"}, {"kind": "ClusterRole", "name": "edit", "group": "x"}):
        status, answer = refusal(client, keys, grants, body)
        assert status == 422 and answer["code"] == "validation-failed", (body, answer)
    # No route writes a RoleBinding or a ClusterRoleBinding for anyone but a ServiceAccount.
    for path in (f"{BASE}/rolebindings", "/api/v1/clusters/CRC/clusterrolebindings", f"{BASE}/users/ola/grants"):
        r = client.post(path, json={"kind": "ClusterRole", "name": "edit"}, headers=auth(keys, "ola", **OLA))
        assert r.status_code in (404, 405), (path, r.status_code)
    spec = client.get("/openapi.json").json()
    schemas = spec["components"]["schemas"]
    for path, ops in spec["paths"].items():
        for method, op in ops.items():
            ref = (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {}).get("schema", {}).get("$ref")
            if ref:
                props = schemas[ref.rsplit("/", 1)[-1]].get("properties") or {}
                assert not {"subjects", "user", "users", "group", "groups"} & set(props), (method, path)


# ---------------------------------------------------------------------------------------------------- 4. end to end, audited


def test_an_edit_grant_and_the_anyuid_scc_are_audited_end_to_end(sa_world):
    """docs/01, Delivery plan, phase 4: "a team SA with a namespace edit grant and the anyuid SCC created through the API,
    audited end to end". anyuid adds one approver-platform approval (the shipped rule scc == "anyuid"), so two people of
    approver-platform approve it."""
    client, ctx, git, kube, validator, keys = sa_world
    sa = with_sa(sa_world)
    edit = deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/payments-deployer/grants",
                   {"kind": "ClusterRole", "name": "edit", "justification": "deploys the service"})
    r = client.post(f"{BASE}/serviceaccounts/payments-deployer/scc", json={"scc": "anyuid", "justification": "vendor image"},
                    headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    assert r.json()["approval"]["slots"] == [{"group": "approver-platform", "count": 2,
                                              "reason": "dev create: 1 from approver-platform; SCC anyuid"}]
    assert "threshold scc == \"anyuid\" and action != \"remove\": +1 approver-platform" in r.json()["approval"]["reasons"]
    anyuid = approve_all(client, ctx, keys, r.json()["requestId"], ("amy", AMY), ("pat", PAT))
    assert anyuid["status"] == "synced", anyuid["events"]

    rb = binding(kube, "payments-deployer-scc-anyuid")
    assert rb["roleRef"]["name"] == "system:openshift:scc:anyuid"
    assert rb["subjects"] == [{"kind": "ServiceAccount", "name": "payments-deployer", "namespace": "payments-dev"}]
    assert binding(kube, "payments-deployer-edit")["roleRef"]["name"] == "edit"
    assert [(i["scc"], i["managed"], i["onCluster"]) for i in client.get(
        f"{BASE}/serviceaccounts/payments-deployer/scc", headers=auth(keys, "viewer", **VIEWER)).json()["items"]] == [
        ("anyuid", True, True)]

    # Each request: who asked, who approved, the PR, the merge and the read that confirmed it.
    for view in (sa, edit, anyuid):
        events = [e["event"] for e in view["events"]]
        assert events[0] == "plan_needs_approval" and "approved" in events and events[-1] == "synced", events
        assert view["pr"] and view["mergeSha"] and view["requester"]["requester"]["username"] == "ola"
    assert [a["username"] for a in anyuid["approval"]["approvals"]] == ["amy", "pat"]
    with ctx.db.session() as s:
        audit = [(e.action, e.actor_username, e.target) for e in s.scalars(select(AuditEventRow).order_by(AuditEventRow.id))]
    assert ("serviceaccount.create", "ola", "CRC/payments-dev/payments-deployer") in audit
    assert ("grant.create", "ola", "CRC/payments-dev/payments-deployer/ClusterRole/edit") in audit
    assert ("scc-grant.create", "ola", "CRC/payments-dev/payments-deployer/scc/anyuid") in audit
    assert [a for a in audit if a[0] == "request.approve" and a[2] == anyuid["requestId"]] == [
        ("request.approve", "amy", anyuid["requestId"]), ("request.approve", "pat", anyuid["requestId"])]
    # Git's history names each request: one commit on main for each.
    assert all(any(v["requestId"] in c for c in git.commits) or v["mergeSha"] for v in (sa, edit, anyuid))


def test_the_confirming_read_compares_a_serviceaccounts_labels():
    """read_plan reads a ServiceAccount's labels and annotations as the Namespace's since the metadata writes of #23: a label
    the plan writes and the cluster lacks is a difference, not a match."""
    files = {FOLDER + "serviceaccounts.yaml": yaml.safe_dump({"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {
        "name": "payments-deployer", "namespace": "payments-dev", "labels": {"app.ephico2real.com/component": "deployer"}}})}
    live = {"metadata": {"name": "payments-deployer", "namespace": "payments-dev", "labels": {}}}
    found = read_plan(lambda kind, ns, name: live, "payments-dev", files)
    assert [d.field for d in found.differences] == ["label app.ephico2real.com/component"]
    live["metadata"]["labels"]["app.ephico2real.com/component"] = "deployer"
    assert read_plan(lambda kind, ns, name: live, "payments-dev", files).ok


def test_each_write_needs_its_permission(sa_world):
    client, ctx, git, kube, validator, keys = sa_world
    for path, body in ((f"{BASE}/serviceaccounts", SA),
                       (f"{BASE}/serviceaccounts/payments-deployer/grants", {"kind": "ClusterRole", "name": "edit"}),
                       (f"{BASE}/serviceaccounts/payments-deployer/scc", {"scc": "anyuid"})):
        r = client.post(path, json=body, headers={**auth(keys, "viewer", **VIEWER), "Idempotency-Key": str(uuid.uuid4())})
        assert r.status_code == 403 and r.json()["code"] == "forbidden", (path, r.text)


@pytest.mark.parametrize("path", ["deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml", "deploy/kind-import/reader.yaml"])
def test_the_reader_may_get_each_role_a_grant_reads_and_no_more(path):
    """A grant reads its Role or ClusterRole by name through the reader (access_plan._role), and a ServiceAccount create lists
    the namespace's ServiceAccounts. Without get the plan is 503, never "no role". The live RBAC reads of story #15 list and
    watch the same roles (test_live_reads_15), so the reader holds exactly get, list and watch on them."""
    from pathlib import Path

    from cmapi.core.clients.kube import RESOURCES
    root = Path(__file__).resolve().parents[3]
    role = next(d for d in yaml.safe_load_all((root / path).read_text()) if d and d["kind"] == "ClusterRole")
    granted = {(g, r, v) for rule in role["rules"] for g in rule["apiGroups"] for r in rule["resources"] for v in rule["verbs"]}
    for kind in ("Role", "ClusterRole"):
        plural = RESOURCES[kind][0].rsplit("/", 1)[1]
        assert {v for g, r, v in granted if (g, r) == ("rbac.authorization.k8s.io", plural)} == {"get", "list", "watch"}, (kind, path)
    assert ("", "serviceaccounts", "list") in granted


def test_a_revert_gives_a_grant_back_only_as_a_new_grant_would_be_given(sa_world):
    """open_revert judged every revert as a namespace's update: in dev (change: 0) the revert of an anyuid removal would have
    given anyuid back with no approver, and with no check of today's allowlist. It is the scc-grants plugin's now, with the
    fact scc, so the anyuid rule seats approver-platform; and a grant the allowlist no longer admits is refused."""
    from sqlalchemy import text

    from cmapi.core.access import Allowlist
    from cmapi.core.db.models import ChangeRequestRow
    from test_revert_initiator_807 import AMY as OPERATOR, open_inverse, revert

    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/payments-deployer/scc", {"scc": "anyuid"},
            approvers=(("amy", AMY), ("pat", PAT)))
    gone = deliver(client, ctx, keys, "DELETE", f"{BASE}/serviceaccounts/payments-deployer/scc/anyuid", approvers=(),
                   headers={"If-Match": etag(client, keys)})["requestId"]
    with ctx.db.session() as s:
        s.execute(text("update change_requests set status='sync_failed' where request_id=:r"), {"r": gone})
    revert(sa_world, gone, "opal", OPERATOR)
    child = open_inverse(sa_world, gone)
    with ctx.db.session() as s:
        row = s.get(ChangeRequestRow, child)
        assert (row.plugin, row.action, row.status) == ("scc-grants", "update", "pending_approval"), row.requirement
        assert row.plan["facts"]["scc"] == "anyuid"
        assert {slot["group"]: slot["count"] for slot in row.requirement["slots"]} == {"approver-platform": 1}

    # The same revert once anyuid is off the dev allowlist: refused, and the request stays sync_failed.
    with ctx.db.session() as s:
        s.execute(text("update change_requests set status='cancelled' where request_id=:r"), {"r": child})
        s.execute(text("update change_requests set status='sync_failed' where request_id=:r"), {"r": gone})
    object.__setattr__(ctx.cfg.access, "environments", {"dev": Allowlist(sccs=("nonroot-v2",))})
    revert(sa_world, gone, "opal", OPERATOR)
    from cmapi.core.errors import Problem
    with pytest.raises(Problem) as refused:            # the worker logs it and tries the job again; its transaction is undone
        run_jobs(ctx, limit=10)
    assert refused.value.errors == [{"code": "not_allowlisted", "field": "scc", "detail": "SCC anyuid is not on the dev allowlist"}]
    with ctx.db.session() as s:
        assert s.get(ChangeRequestRow, gone).status == "sync_failed"


def test_the_list_carries_each_serviceaccounts_grants_and_sccs(sa_world):
    """The owner's decision D1 on the portal's mockup (2026-12-02): one call shows a namespace's access. Each item of
    GET .../serviceaccounts carries its role grants and SCC grants, as GET .../grants and GET .../scc list them, and who
    manages it: cmapi, the platform (default, builder, deployer) or another."""
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/payments-deployer/grants", {"kind": "ClusterRole", "name": "edit"})
    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/payments-deployer/scc", {"scc": "anyuid"},
            approvers=(("amy", AMY), ("pat", PAT)))
    kube.objects[("ServiceAccount", "payments-dev", "builder")] = {"kind": "ServiceAccount",
                                                                   "metadata": {"name": "builder", "namespace": "payments-dev"}}
    kube.objects[("ServiceAccount", "payments-dev", "legacy")] = {"kind": "ServiceAccount",
                                                                  "metadata": {"name": "legacy", "namespace": "payments-dev"}}
    kube.objects[("RoleBinding", "payments-dev", "legacy-admin")] = {
        "kind": "RoleBinding", "metadata": {"name": "legacy-admin", "namespace": "payments-dev"},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "admin"},
        "subjects": [{"kind": "ServiceAccount", "name": "legacy", "namespace": "payments-dev"}]}
    h = auth(keys, "viewer", **VIEWER)
    items = {i["name"]: i for i in client.get(f"{BASE}/serviceaccounts", headers=h).json()["items"]}
    assert {n: i["managedBy"] for n, i in items.items()} == {"builder": "platform", "legacy": "other", "payments-deployer": "cmapi"}
    mine = items["payments-deployer"]
    path = f"{BASE}/serviceaccounts/payments-deployer"
    assert mine["grants"] == client.get(f"{path}/grants", headers=h).json()["items"] == [
        {"name": "payments-deployer-edit", "kind": "ClusterRole", "role": "edit", "managed": True, "onCluster": True, "inGit": True}]
    assert mine["sccs"] == client.get(f"{path}/scc", headers=h).json()["items"] == [
        {"name": "payments-deployer-scc-anyuid", "scc": "anyuid", "managed": True, "onCluster": True, "inGit": True}]
    assert items["legacy"]["grants"] == [{"name": "legacy-admin", "kind": "ClusterRole", "role": "admin", "managed": False,
                                          "onCluster": True, "inGit": False}]
    assert items["builder"]["grants"] == [] and items["builder"]["sccs"] == []


def test_a_role_off_the_allowlist_is_refused_naming_what_it_holds(sa_world):
    """The owner's decision D2 on the mockup: a role or SCC is free text, and the dry run's refusal names the allowed values."""
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts/payments-deployer/grants",
                           {"kind": "ClusterRole", "name": "cluster-admin"})
    assert status == 422 and body["errors"][0]["detail"] == \
        "the ClusterRoles a ServiceAccount may get in dev are ['view', 'edit', 'admin']"
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts/payments-deployer/scc", {"scc": "privileged"})
    assert status == 422 and body["errors"][0]["detail"] == "the SCCs a ServiceAccount may get in dev are ['nonroot-v2', 'anyuid']"


def test_admin_is_grantable_in_the_namespace_with_one_more_approval(sa_world):
    """The owner, 2026-12-02: "we should be able to grant service account edit or view or admin role in a namespace". admin is
    on the default allowlist, bound only by a RoleBinding in the ServiceAccount's namespace, and the shipped rule asks
    approver-platform once more, as for anyuid. Its RBAC writes are what it is; an admin that also binds is still refused."""
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    grants = f"{BASE}/serviceaccounts/payments-deployer/grants"
    status, body = refusal(client, keys, grants, {"kind": "ClusterRole", "name": "admin"})
    assert status == 200, body
    assert body["approval"]["slots"] == [{"group": "approver-platform", "count": 2,
                                          "reason": "dev create: 1 from approver-platform; ClusterRole admin"}]
    doc = yaml.safe_load(body["files"][FOLDER + "rolebindings.yaml"])
    assert (doc["kind"], doc["metadata"]["namespace"], doc["roleRef"]["name"]) == ("RoleBinding", "payments-dev", "admin")
    view = deliver(client, ctx, keys, "POST", grants, {"kind": "ClusterRole", "name": "admin"}, approvers=(("amy", AMY), ("pat", PAT)))
    assert binding(kube, "payments-deployer-admin")["roleRef"]["name"] == "admin" and view["status"] == "synced"
    kube.objects[("ClusterRole", "", "admin")]["rules"] = [*ADMIN, {"apiGroups": ["rbac.authorization.k8s.io"],
                                                                     "resources": ["clusterroles"], "verbs": ["bind"]}]
    status, body = refusal(client, keys, grants, {"kind": "ClusterRole", "name": "admin"})
    assert status == 422 and [e["code"] for e in body["errors"]] == ["role_unsafe"], body     # an admin that binds is not admin
    removed = client.delete(f"{grants}/payments-deployer-admin?dryRun=true",
                            headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)})
    assert removed.status_code == 200 and removed.json()["approval"]["slots"] == [], removed.text   # a removal asks nobody in dev


# ---------------------------------------------------------------------------------------------------- the review of PR #901


def test_the_role_read_sends_the_name_as_one_path_segment(monkeypatch):
    """A Role's name may hold "?" and "#" (apimachinery IsValidPathSegmentName refuses only ".", "..", "/" and "%"). Sent as it
    is, the read was of the Role before the "?", and the grant bound the one named in full."""
    import httpx
    from cmapi.core.clients.kube import KubeClient

    client = object.__new__(KubeClient)
    paths = []

    def read(method, path):
        paths.append(path)
        return httpx.Response(200, json={"metadata": {"name": "review?#"}})
    monkeypatch.setattr(client, "_request", read)
    monkeypatch.setattr(client, "_object", lambda response, path: response.json())
    client.get_object("Role", "payments-dev", "review?#")
    assert paths == ["/apis/rbac.authorization.k8s.io/v1/namespaces/payments-dev/roles/review%3F%23"]


def test_the_admin_exemption_is_roles_and_rolebindings_alone_and_odd_rules_fail_closed():
    """The owner's decision 16 exempts what defines admin: writes of Roles and RoleBindings. A rule of an aggregated admin that
    writes clusterroles, clusterrolebindings or every RBAC resource is still a finding."""
    rbac = "rbac.authorization.k8s.io"
    assert unsafe_rules(ADMIN, exempt_rbac_writes=True) == []
    assert unsafe_rules([{"apiGroups": [rbac], "resources": ["roles", "clusterroles"], "verbs": ["patch"]}],
                        exempt_rbac_writes=True) == ["it may patch clusterroles"]
    assert unsafe_rules([{"apiGroups": [rbac], "resources": ["*"], "verbs": ["create"]}], exempt_rbac_writes=True) == [
        "it may create *"]
    # userextras/<name> is a subresource, and "*/<name>" names it too.
    assert unsafe_rules([{"apiGroups": ["authentication.k8s.io"], "resources": ["*/scopes"], "verbs": ["impersonate"]}])
    # Rules that are not rules are a finding, never "no rule".
    assert unsafe_rules(None) == []
    assert unsafe_rules({"invalid": True}) and unsafe_rules([None]) and unsafe_rules([{"verbs": "*"}])
    assert scc_role_problem({"rules": [None]}, "anyuid")
    assert scc_role_problem({**scc_role("anyuid"), "aggregationRule": {}}, "anyuid")


def test_cluster_admin_is_refused_by_its_rules_even_on_the_allowlist(sa_world):
    """Why access.yaml's loader does not refuse the name: an allowlist that names cluster-admin still grants nothing, since the
    role is read live and its rules refuse it. (This passes before the review's fixes too: it holds the ruling.)"""
    from cmapi.core.access import Allowlist
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    kube.objects[("ClusterRole", "", "cluster-admin")] = {
        "kind": "ClusterRole", "metadata": {"name": "cluster-admin"},
        "rules": [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}, {"nonResourceURLs": ["*"], "verbs": ["*"]}]}
    object.__setattr__(ctx.cfg.access, "environments", {"dev": Allowlist(cluster_roles=("view", "cluster-admin"))})
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts/payments-deployer/grants",
                           {"kind": "ClusterRole", "name": "cluster-admin"})
    assert status == 422 and {e["code"] for e in body["errors"]} == {"role_unsafe"}, body


def test_a_grant_does_not_take_over_a_rolebinding_that_only_the_cluster_holds(sa_world):
    """The grant's RoleBinding name was checked in Git alone. One of that name made on the cluster by hand, with the same role,
    would have its subjects replaced by the apply (subjects is an atomic list). Refused at the plan, as a ServiceAccount is."""
    from cmapi.core.access import binding_doc
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    name = SA["name"] + "-view"
    kube.objects[("RoleBinding", "payments-dev", name)] = binding_doc("payments-dev", name, "legacy", "ClusterRole", "view", {},
                                                                     "other")
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts/{SA['name']}/grants", {"kind": "ClusterRole", "name": "view"})
    assert status == 409 and body["code"] == "grant-exists" and body["grant"] == name, body
    assert binding(kube, name)["subjects"][0]["name"] == "legacy"
    # Another name is free.
    status, body = refusal(client, keys, f"{BASE}/serviceaccounts/{SA['name']}/grants", {"kind": "ClusterRole", "name": "edit"})
    assert status == 200, body


def test_a_binding_whose_role_differs_on_the_cluster_is_listed_as_two_grants():
    from cmapi.core.access import AccessFolder, binding_doc
    from cmapi.plugins.serviceaccounts.router import _rows
    desired = binding_doc("dev", "reader", "bot", "ClusterRole", "view", {"cmapi.net/managed": "true"}, "nonprod")
    actual = {**desired, "roleRef": {**desired["roleRef"], "name": "edit"}}
    rows = _rows(AccessFolder("dev", [], [desired]), [actual], "dev", "bot", of_scc=False)
    assert [(r["ref"]["name"], r["onCluster"], r["inGit"], r["managed"]) for r in rows] == [
        ("edit", True, False, False), ("view", False, True, True)]
    same = _rows(AccessFolder("dev", [], [desired]), [desired], "dev", "bot", of_scc=False)
    assert [(r["ref"]["name"], r["onCluster"], r["inGit"], r["managed"]) for r in same] == [("view", True, True, True)]


def test_the_revert_of_a_namespace_delete_judges_the_grants_it_gives_back(sa_world):
    """The revert of a namespace's delete writes the folder back, its ServiceAccounts and grants too, as a namespace's create:
    in dev that create is auto-approved (baseline-rnd-namespace). The grants are judged as new ones now: the admin rule seats
    approver-platform, and a grant that today's allowlist refuses stops the revert."""
    from sqlalchemy import text

    from cmapi.core.access import Allowlist
    from cmapi.core.errors import Problem
    from test_revert_inverse_policy import facts_of, revert_once, view
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    deliver(client, ctx, keys, "POST", f"{BASE}/serviceaccounts/{SA['name']}/grants", {"kind": "ClusterRole", "name": "admin"},
            approvers=(("amy", AMY), ("pat", PAT)))
    gone = client.delete(BASE, headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)}).json()["requestId"]
    approve_all(client, ctx, keys, gone, ("amy", AMY))
    child = revert_once(sa_world, gone)
    facts, approval = facts_of(sa_world, child), view(sa_world, child)["approval"]
    assert view(sa_world, child)["action"] == "create" and facts["plugin"] == "namespaces", facts
    assert facts["clusterRoles"] == ["admin"], facts
    assert approval["auto"] is None and {s["group"]: s["count"] for s in approval["slots"]} == {"approver-platform": 2}, approval

    # The same revert once admin is off the dev allowlist: refused, and the delete stays sync_failed.
    with ctx.db.session() as s:
        s.execute(text("update change_requests set status='cancelled' where request_id=:r"), {"r": child})
        s.execute(text("update change_requests set status='sync_failed' where request_id=:r"), {"r": gone})
    object.__setattr__(ctx.cfg.access, "environments", {"dev": Allowlist(cluster_roles=("view", "edit"))})
    assert client.post(f"/api/v1/requests/{gone}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    with pytest.raises(Problem) as refused:
        run_jobs(ctx, limit=10)
    assert [e["code"] for e in refused.value.errors] == ["not_allowlisted"], refused.value.errors
    assert view(sa_world, gone)["status"] == "sync_failed"


def test_a_revert_reads_the_role_it_gives_back_as_the_cluster_holds_it_now(sa_world):
    """A grant given back is judged as a new one: the role is read live again. A Role that binds now is refused, where the
    revert checked the allowlist alone and no Role at all."""
    from sqlalchemy import text

    from cmapi.core.errors import Problem
    from test_revert_inverse_policy import facts_of, revert_once, view
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    role(kube, "deployer", VIEW)
    grants = f"{BASE}/serviceaccounts/{SA['name']}/grants"
    deliver(client, ctx, keys, "POST", grants, {"kind": "Role", "name": "deployer"})
    gone = deliver(client, ctx, keys, "DELETE", f"{grants}/{SA['name']}-role-deployer", approvers=(),
                   headers={"If-Match": etag(client, keys)})["requestId"]
    # With the Role as it was, the revert opens, as the sa-grants plugin's.
    child = revert_once(sa_world, gone)
    assert child is not None and facts_of(sa_world, child)["plugin"] == "sa-grants"

    # The same revert once the Role lets its holder write RoleBindings: refused, and the removal stays sync_failed.
    with ctx.db.session() as s:
        s.execute(text("update change_requests set status='cancelled' where request_id=:r"), {"r": child})
        s.execute(text("update change_requests set status='sync_failed' where request_id=:r"), {"r": gone})
    role(kube, "deployer", [*VIEW, {"apiGroups": ["rbac.authorization.k8s.io"], "resources": ["rolebindings"],
                                    "verbs": ["create"]}])
    assert client.post(f"/api/v1/requests/{gone}:revert", headers=auth(keys, "opal", **OPAL)).status_code == 200
    with pytest.raises(Problem) as refused:
        run_jobs(ctx, limit=10)
    assert [e["code"] for e in refused.value.errors] == ["role_unsafe"], refused.value.errors
    assert view(sa_world, gone)["status"] == "sync_failed"


def test_the_revert_of_a_metadata_change_is_judged_on_the_serviceaccounts_keys(sa_world):
    """The revert's key facts were the Namespace's, which a ServiceAccount's revert does not change: no key class, so the
    shipped team-metadata policy auto-approved the revert of a change of cmapi.net/team, a governed and sensitive key."""
    from test_revert_inverse_policy import facts_of, revert_once, view
    client, ctx, git, kube, validator, keys = sa_world
    with_sa(sa_world)
    path = f"{BASE}/serviceaccounts/{SA['name']}/metadata"
    planned = client.patch(f"{path}?dryRun=true", json={"labels": {"cmapi.net/team": "finance"}},
                           headers={**auth(keys, "ola", **OLA), "If-Match": etag(client, keys)}).json()
    seats = [(("amy", AMY), ("pat", PAT))[i] for i in range(sum(s["count"] for s in planned["approval"]["slots"]))]
    change = deliver(client, ctx, keys, "PATCH", path, {"labels": {"cmapi.net/team": "finance"}}, approvers=tuple(seats),
                     headers={"If-Match": etag(client, keys)})
    child = revert_once(sa_world, change["requestId"])
    facts, approval = facts_of(sa_world, child), view(sa_world, child)["approval"]
    assert approval["auto"] is None and approval["slots"], approval
    assert facts["plugin"] == "metadata" and facts["sensitiveKeyChanged"] is True and facts["keyClasses"] == ["governed"], facts


def test_a_role_in_the_folder_is_not_applied_or_pruned():
    """Role and ClusterRole are in the client's table of kinds for the live read of a grant's role. That table is also what
    the apply and the prune take as "a kind cmapi writes": a Role that a folder holds was refused before, and still is."""
    from cmapi.core.sync import ApplyRefused, _outside, scoped_documents
    doc = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "Role",
           "metadata": {"name": "read-only", "namespace": "dev"}, "rules": []}
    with pytest.raises(ApplyRefused, match="Role/read-only: kind-not-written"):
        scoped_documents({"role.yaml": yaml.safe_dump(doc)}, "dev")
    assert "no API path for Role" in _outside("dev", "Role", "dev", "read-only")            # the prune asks the same question
    assert _outside("dev", "RoleBinding", "dev", "reader") is None


def test_the_reads_serve_only_a_namespace_that_cmapi_manages(sa_world):
    """The reader lists ServiceAccounts and RoleBindings in every namespace of the cluster. The reads answered for any
    namespace that had a ServiceAccount, and every namespace has `default`: a viewer of the environment read who holds which
    role in kube-system or in another tenant's namespace. Now only a namespace whose folder Git holds, as the writes."""
    client, ctx, git, kube, validator, keys = sa_world
    kube.objects[("ServiceAccount", "kube-system", "default")] = {"kind": "ServiceAccount",
                                                                  "metadata": {"name": "default", "namespace": "kube-system"}}
    kube.objects[("RoleBinding", "kube-system", "ops")] = {
        "kind": "RoleBinding", "metadata": {"name": "ops", "namespace": "kube-system"},
        "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "admin"},
        "subjects": [{"kind": "ServiceAccount", "name": "default", "namespace": "kube-system"}]}
    h = auth(keys, "viewer", **VIEWER)
    other = "/api/v1/clusters/CRC/namespaces/kube-system/serviceaccounts"
    for path in (other, f"{other}/default", f"{other}/default/grants", f"{other}/default/scc", f"{other}/default/metadata"):
        got = client.get(path, headers=h)
        assert got.status_code == 404 and got.json()["code"] == "object-not-found", (path, got.text)
    assert client.get(f"{BASE}/serviceaccounts", headers=h).status_code == 200          # a managed namespace still answers
