"""One namespace's sub-resources (stories #22 and #25, docs/02's endpoint catalog): GET, PUT and PATCH of .../quota and
.../limitrange, GET, PATCH and PUT of .../metadata, and GET .../expiration.

Each read answers with the namespace's ETag, the one that its writes send as If-Match. Each write is a namespace change
request planned by the namespace's pipeline under the route's plugin and permission. The tests run the API on the fakes of
conftest.py.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
import yaml

from test_flow import AMY, NS, OLA, auth, run_jobs

URL = "/api/v1/clusters/CRC/namespaces"
NAME = NS["namespace"]
ONE = f"{URL}/{NAME}"
VIEWER = dict(roles=["cmapi-viewer"], groups=["/cmapi/app-cmapi-rbac-viewer"])
PLATFORM = ("amy", "pat", "pia")
SMALL = {"requests.cpu": "8", "requests.memory": "16Gi", "pods": "50"}
MEDIUM = {"requests.cpu": "16", "requests.memory": "32Gi", "pods": "100"}
SIZES = {"requests.cpu": "4", "requests.memory": "8Gi", "pods": "20"}
LIMITS = {"container": {"default": {"cpu": "1", "memory": "1Gi"}, "max": {"cpu": "4", "memory": "8Gi"}}}
RQ = f"resourcequota-{NAME}-quota.yaml"


def created(world, body: dict = NS) -> str:
    """Create the namespace, approve it as its rule asks and sync it, with the watch cache listed again. Its etag."""
    client, ctx, git, kube, validator, keys = world
    r = client.post(URL, json=body, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    rid, needed = r.json()["requestId"], sum(x["needed"] for x in r.json()["approval"]["remaining"])
    for approver in PLATFORM[:needed]:
        a = client.post(f"/api/v1/requests/{rid}:approve", json={}, headers=auth(keys, approver, **AMY))
        assert a.status_code == 200, a.text
    run_jobs(ctx)
    assert client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "ola", **OLA)).json()["status"] == "synced"
    relist(ctx)
    return client.get(ONE, headers=auth(keys, "ola", **OLA)).json()["etag"]


def relist(ctx) -> None:
    for kind in ("Namespace", "ResourceQuota", "LimitRange"):
        ctx.registry.cache("CRC")._list(kind)


def write(world, method: str, path: str, body: dict, etag: str | None, *, dry_run: bool = True, who=("ola", OLA)):
    client, ctx, git, kube, validator, keys = world
    headers = auth(keys, who[0], **who[1])
    if etag is not None:
        headers["If-Match"] = f'"{etag}"'
    return client.request(method, f"{ONE}/{path}" + ("?dryRun=true" if dry_run else ""), json=body, headers=headers)


def rendered(plan: dict, name: str) -> dict:
    return yaml.safe_load(next(text for path, text in plan["files"].items() if path.endswith("/" + name)))


def get(world, path: str):
    client, ctx, git, kube, validator, keys = world
    return client.get(f"{ONE}/{path}", headers=auth(keys, "ola", **OLA))


# ---- the quota (story #22)

def test_the_quota_read_gives_git_and_the_cluster_with_the_namespace_etag(world):
    etag = created(world)
    r = get(world, "quota")
    assert r.status_code == 200, r.text
    view = r.json()
    assert r.headers["ETag"] == f'"{etag}"' and view["etag"] == etag
    assert view["tier"] == "small" and view["custom"] is False and view["env"] == "dev"
    assert view["resourceQuota"] == f"{NAME}-quota"
    assert view["resourceQuotas"] == [{"name": f"{NAME}-quota", "hard": view["hard"], "scoped": False}]
    assert {k: view["hard"][k] for k in SMALL} == SMALL
    assert view["sizable"] == ["requests.cpu", "requests.memory", "pods"]
    assert view["live"]["hard"] == view["hard"] and view["live"]["fresh"] is True
    assert view["tierOutdated"] is False and view["beyondTier"] == [] and view["openRequest"] is None


def test_sizes_equal_to_a_named_tier_move_the_namespace_to_it(world):
    etag = created(world)
    r = write(world, "PUT", "quota", {"hard": MEDIUM}, etag)
    assert r.status_code == 200, r.text
    namespace = rendered(r.json(), "namespace.yaml")
    assert namespace["metadata"]["labels"]["cmapi.net/tier"] == "medium"
    hard = rendered(r.json(), RQ)["spec"]["hard"]
    assert {k: hard[k] for k in MEDIUM} == MEDIUM and hard["persistentvolumeclaims"] == "30"   # the tier's own values too


def test_a_patch_merges_over_git_and_other_sizes_put_the_namespace_on_custom(world):
    etag = created(world)
    r = write(world, "PATCH", "quota", {"hard": {"pods": "60"}}, etag)
    assert r.status_code == 200, r.text
    assert rendered(r.json(), "namespace.yaml")["metadata"]["labels"]["cmapi.net/tier"] == "custom"
    hard = rendered(r.json(), RQ)["spec"]["hard"]
    assert {k: hard[k] for k in SMALL} == {**SMALL, "pods": "60"}


@pytest.mark.parametrize("method,body,code", [
    ("PUT", {"hard": {"requests.cpu": "4", "requests.memory": "8Gi"}}, "custom-quota-required"),
    ("PUT", {"hard": {**SIZES, "requests.storage": "100Gi"}}, "quota-key-not-sizable"),
    ("PATCH", {"hard": {"limits.cpu": "4"}}, "quota-key-not-sizable"),
    ("PATCH", {"hard": {"pods": "15"}}, "custom-out-of-bounds"),            # off the step of 10
])
def test_a_quota_that_breaks_a_rule_is_refused_with_its_item(world, method, body, code):
    etag = created(world)
    r = write(world, method, "quota", body, etag)
    assert r.status_code == 422 and r.json()["code"] == "policy-violation", r.text
    assert [e["code"] for e in r.json()["errors"]] == [code], r.text


def test_a_value_that_is_not_a_quantity_or_null_is_not_valid(world):
    etag = created(world)
    r = write(world, "PATCH", "quota", {"hard": {"pods": "many"}}, etag)
    assert r.status_code == 422 and r.json()["code"] == "validation-failed", r.text
    r = write(world, "PATCH", "quota", {"hard": {"pods": None}}, etag)
    assert r.status_code == 422 and r.json()["code"] == "validation-failed", r.text


def test_the_quota_write_needs_if_match_the_key_and_quotas_write(world):
    etag = created(world)
    assert write(world, "PUT", "quota", {"hard": MEDIUM}, None).status_code == 428
    stale = write(world, "PUT", "quota", {"hard": MEDIUM}, "0123456789abcdef")
    assert stale.status_code == 412 and stale.json()["etag"] == etag, stale.text
    viewer = write(world, "PUT", "quota", {"hard": MEDIUM}, etag, who=("vic", VIEWER))
    assert viewer.status_code == 403 and "quotas:write" in viewer.json()["detail"], viewer.text
    client, ctx, git, kube, validator, keys = world
    headers = {**auth(keys, "ola", **OLA), "If-Match": f'"{etag}"'}
    headers.pop("Idempotency-Key")
    assert client.put(f"{ONE}/quota", json={"hard": MEDIUM}, headers=headers).status_code == 400


def test_a_quota_change_is_a_request_of_the_quotas_plugin_that_reaches_the_cluster(world):
    client, ctx, git, kube, validator, keys = world
    etag = created(world)
    headers = {**auth(keys, "ola", **OLA), "If-Match": f'"{etag}"'}
    r = client.put(f"{ONE}/quota", json={"hard": MEDIUM, "justification": "More pods"}, headers=headers)
    assert r.status_code == 202, r.text
    req = r.json()
    assert req["plugin"] == "quotas" and req["action"] == "update", req
    # the same key and body: the same request; the same key on the PATCH: another request, so a conflict
    assert client.put(f"{ONE}/quota", json={"hard": MEDIUM, "justification": "More pods"},
                      headers=headers).json()["requestId"] == req["requestId"]
    other = client.patch(f"{ONE}/quota", json={"hard": MEDIUM, "justification": "More pods"}, headers=headers)
    assert other.status_code == 409 and other.json()["code"] == "idempotency-replay", other.text
    held = write(world, "PATCH", "quota", {"hard": {"pods": "60"}}, etag, dry_run=False)
    assert held.status_code == 409 and held.json()["code"] == "change-pending", held.text
    for approver in PLATFORM[:sum(x["needed"] for x in req["approval"]["remaining"])]:
        assert client.post(f"/api/v1/requests/{req['requestId']}:approve", json={},
                           headers=auth(keys, approver, **AMY)).status_code == 200
    run_jobs(ctx)
    assert client.get(f"/api/v1/requests/{req['requestId']}", headers=auth(keys, "ola", **OLA)).json()["status"] == "synced"
    assert {k: v for k, v in kube.objects[("ResourceQuota", NAME, f"{NAME}-quota")]["spec"]["hard"].items()
            if k in MEDIUM} == MEDIUM
    relist(ctx)
    view = get(world, "quota").json()
    assert view["tier"] == "medium" and view["etag"] != etag and {k: view["live"]["hard"][k] for k in MEDIUM} == MEDIUM


def test_a_custom_namespace_with_overrides_stays_custom_when_its_sizes_equal_a_tier(world):
    etag = created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
    r = write(world, "PUT", "quota", {"hard": SMALL}, etag)
    assert r.status_code == 200, r.text
    # Only the quota changes: the Namespace keeps cmapi.net/tier: custom, and the LimitRanges keep the approved overrides.
    assert [p.rsplit("/", 1)[1] for p in r.json()["changes"]] == [RQ], r.json()["changes"]
    hard = rendered(r.json(), RQ)["spec"]["hard"]
    assert {k: hard[k] for k in SMALL} == SMALL and rendered(r.json(), RQ)["metadata"]["labels"]["cmapi.net/tier"] == "custom"


# ---- the limits (story #22, #211)

def test_the_limits_read_gives_the_values_the_tier_and_the_overrides(world):
    etag = created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
    r = get(world, "limitrange")
    assert r.status_code == 200, r.text
    view = r.json()
    assert r.headers["ETag"] == f'"{etag}"' and view["etag"] == etag and view["custom"] is True
    assert view["limitRange"]["container"]["max"] == {"cpu": "4", "memory": "8Gi"}
    assert view["tierLimitRange"]["container"]["max"] == {"cpu": "2", "memory": "4Gi"}
    assert view["overrides"] == ["limitRange.container.default.cpu", "limitRange.container.default.memory",
                                 "limitRange.container.max.cpu", "limitRange.container.max.memory"]
    assert view["limitRanges"] == [f"{NAME}-limits-cpu", f"{NAME}-limits-memory"]
    assert view["live"]["limitRange"]["container"]["max"] == {"cpu": "4", "memory": "8Gi"}
    assert view["storageLimitRange"] is False and "limitRange.container.max.cpu" in view["overridable"]


def test_a_null_removes_one_override_and_keeps_the_others(world):
    etag = created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
    r = write(world, "PATCH", "limitrange", {"limitRange": {"container": {"max": {"cpu": None}}}}, etag)
    assert r.status_code == 200, r.text
    cpu = rendered(r.json(), f"limitrange-{NAME}-limits-cpu.yaml")["spec"]["limits"][0]
    assert cpu["max"] == {"cpu": "2"} and cpu["default"] == {"cpu": "1"}       # back to the tier; the default override kept
    # The memory overrides stay as Git holds them, so their object is not changed.
    assert [p.rsplit("/", 1)[1] for p in r.json()["changes"]] == [f"limitrange-{NAME}-limits-cpu.yaml"], r.json()["changes"]


def test_a_put_replaces_every_override(world):
    etag = created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
    r = write(world, "PUT", "limitrange", {"limitRange": {"container": {"max": {"memory": "6Gi"}}}}, etag)
    assert r.status_code == 200, r.text
    cpu = rendered(r.json(), f"limitrange-{NAME}-limits-cpu.yaml")["spec"]["limits"][0]
    memory = rendered(r.json(), f"limitrange-{NAME}-limits-memory.yaml")["spec"]["limits"][0]
    assert cpu["max"] == {"cpu": "2"} and cpu["default"] == {"cpu": "500m"}
    assert memory["max"] == {"memory": "6Gi"} and memory["default"] == {"memory": "512Mi"}
    assert [k["key"] for k in r.json()["beyondTier"]["keys"]] == ["limitRange.container.max.memory"]
    r = write(world, "PUT", "limitrange", {"limitRange": {}}, etag)
    assert r.status_code == 200 and r.json()["beyondTier"] is None, r.text
    assert rendered(r.json(), f"limitrange-{NAME}-limits-cpu.yaml")["spec"]["limits"][0]["max"] == {"cpu": "2"}


def test_a_named_tier_takes_no_limits(world):
    etag = created(world)
    r = write(world, "PATCH", "limitrange", {"limitRange": LIMITS}, etag)
    assert r.status_code == 422 and [e["code"] for e in r.json()["errors"]] == ["limits-with-named-tier"], r.text


def test_a_limits_change_is_a_request_of_the_quotas_plugin(world):
    etag = created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
    r = write(world, "PATCH", "limitrange", {"limitRange": {"container": {"max": {"cpu": None}}}}, etag, dry_run=False)
    assert r.status_code == 202 and r.json()["plugin"] == "quotas", r.text


# ---- the metadata (Epic #481)

def test_the_metadata_read_gives_each_key_with_its_owner(world):
    etag = created(world)
    r = get(world, "metadata")
    assert r.status_code == 200, r.text
    view = r.json()
    assert r.headers["ETag"] == f'"{etag}"' and view["etag"] == etag and view["liveFresh"] is True
    assert view["labels"]["cmapi.net/team"] == {"value": "payments", "git": "payments", "owner": "governed"}
    assert view["labels"]["cmapi.net/managed"] == {"value": "true", "git": "true", "owner": "system"}
    assert view["annotations"]["cmapi.net/team-dl"]["owner"] == "governed"


def test_a_key_on_the_cluster_that_git_does_not_hold_is_unmanaged(world):
    client, ctx, git, kube, validator, keys = world
    created(world)
    kube.objects[("Namespace", "", NAME)]["metadata"]["labels"]["hand.ephico2real.com/added"] = "yes"
    relist(ctx)
    view = get(world, "metadata").json()
    assert view["labels"]["hand.ephico2real.com/added"] == {"value": "yes", "git": None, "owner": "unmanaged"}


def test_a_metadata_patch_removes_a_key_with_null(world):
    etag = created(world)
    r = write(world, "PATCH", "metadata", {"labels": {"cmapi.net/cost-center": None}}, etag)
    assert r.status_code == 200, r.text
    assert r.json()["metadataDiff"]["labels"] == {"cmapi.net/cost-center": {"before": "cc-4410", "after": None,
                                                                             "source": "request"}}


def test_a_metadata_put_removes_the_governed_and_team_keys_it_leaves_out(world):
    etag = created(world)
    body = {"labels": {"cmapi.net/team": "payments", "app.ephico2real.com/component": "api"},
            "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}}
    r = write(world, "PUT", "metadata", body, etag)
    assert r.status_code == 200, r.text
    diff = r.json()["metadataDiff"]["labels"]
    assert diff["cmapi.net/cost-center"]["after"] is None and diff["app.ephico2real.com/component"]["after"] == "api"
    labels = rendered(r.json(), "namespace.yaml")["metadata"]["labels"]
    assert labels["cmapi.net/managed"] == "true" and labels["cmapi.net/tier"] == "small"     # system keys stay


def test_a_metadata_put_that_leaves_out_a_required_key_is_refused(world):
    etag = created(world)
    r = write(world, "PUT", "metadata", {"labels": {"cmapi.net/cost-center": "cc-4410"},
                                         "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}}, etag)
    assert r.status_code == 422 and r.json()["code"] == "policy-violation", r.text
    assert {(e["code"], e["key"]) for e in r.json()["errors"]} >= {("missing_required_key", "cmapi.net/team")}, r.text


def test_a_metadata_change_is_a_request_of_the_metadata_plugin(world):
    etag = created(world)
    r = write(world, "PATCH", "metadata", {"labels": {"app.ephico2real.com/component": "api"}}, etag, dry_run=False)
    assert r.status_code == 202 and r.json()["plugin"] == "metadata", r.text


# ---- the expiration (story #25)

def test_the_expiration_read_gives_the_date_in_git_its_state_and_the_etag(world):
    client, ctx, git, kube, validator, keys = world
    from cmapi.plugins.expiration import router as expiration
    day = expiration.today()
    etag = created(world, {**NS, "expiresAt": (day + timedelta(days=20)).isoformat()})
    r = get(world, "expiration")
    assert r.status_code == 200, r.text
    view = r.json()
    assert r.headers["ETag"] == f'"{etag}"' and view["etag"] == etag
    assert view["expiresAt"] == (day + timedelta(days=20)).isoformat() == view["liveExpiresAt"]
    assert view["daysLeft"] == 20 and view["state"] == "active" and view["enabled"] is True
    assert view["actions"] == ["extend", "makePermanent"] and view["notices"] == []
    assert view["rules"]["maxExtensionDays"] == 30 and view["today"] == day.isoformat()
    assert view["graceEnds"] == (day + timedelta(days=20 + view["rules"]["graceDays"])).isoformat()


def test_a_permanent_namespace_takes_set(world):
    created(world)
    view = get(world, "expiration").json()
    assert view["expiresAt"] is None and view["state"] == "permanent" and view["actions"] == ["set"]
    assert view["daysLeft"] is None and view["graceEnds"] is None


# ---- every read

@pytest.mark.parametrize("path", ["quota", "limitrange", "metadata", "expiration"])
def test_each_read_needs_objects_read_and_a_namespace(world, path):
    client, ctx, git, kube, validator, keys = world
    created(world)
    missing = client.get(f"{URL}/nowhere-dev/{path}", headers=auth(keys, "ola", **OLA))
    assert missing.status_code == 404 and missing.json()["code"] == "object-not-found", missing.text
    assert client.get(f"{ONE}/{path}").status_code == 401
    assert client.get(f"{ONE}/{path}", headers=auth(keys, "vic", **VIEWER)).status_code == 200


@pytest.mark.parametrize("path", [ONE, URL, *(f"{ONE}/{sub}" for sub in ("quota", "limitrange", "metadata", "expiration"))])
def test_an_import_without_an_environment_requires_unrestricted_read(world, path):
    from cmapi.core.authz import RolePolicy

    client, ctx, _, _, _, keys = world
    created(world)
    ctx.cfg.roles = RolePolicy({"roles": {"dev-only": {"permissions": ["objects:read"], "environments": ["dev"]}}})
    ctx.registry.get("CRC").policy = None
    response = client.get(path, headers=auth(keys, "dev", roles=["dev-only"]))
    assert response.status_code == 403 and response.json()["code"] == "environment-forbidden"
    assert client.get(path, headers=auth(keys, "ola", **OLA)).status_code == 200


def test_replaying_a_quota_request_checks_todays_environment_grant(world):
    from cmapi.core.authz import RolePolicy

    client, ctx, _, _, _, keys = world
    etag = created(world)
    headers = {**auth(keys, "ola", **OLA), "If-Match": f'"{etag}"'}
    assert client.put(f"{ONE}/quota", json={"hard": MEDIUM}, headers=headers).status_code == 202
    ctx.cfg.roles = RolePolicy({"roles": {"cmapi-requester": {"environments": ["rnd"]}}})
    response = client.put(f"{ONE}/quota", json={"hard": MEDIUM}, headers=headers)
    assert response.status_code == 403 and response.json()["code"] == "environment-forbidden"


def test_replaying_a_namespace_patch_checks_todays_environment_grant(world):
    """N3 of the #908 review: the namespace's own writes check the route's permission on a replay too, in the request's
    environment, as change_write does (H2). Before it, the replay returned the request to a caller whose roles no longer
    grant the write there."""
    from cmapi.core.authz import RolePolicy
    client, ctx, _, _, _, keys = world
    etag = created(world)
    headers = {**auth(keys, "ola", **OLA), "If-Match": f'"{etag}"'}
    body = {"labels": {"app.ephico2real.com/component": "api"}}
    assert client.patch(ONE, json=body, headers=headers).status_code == 202
    ctx.cfg.roles = RolePolicy({"roles": {"cmapi-requester": {"environments": ["rnd"]}}})
    response = client.patch(ONE, json=body, headers=headers)
    assert response.status_code == 403 and response.json()["code"] == "environment-forbidden"


def test_replaying_a_namespace_create_or_delete_checks_todays_environment_grant(world):
    """N3: the create (namespaces:create) and the delete (namespaces:write) check the permission on a replay as well."""
    from cmapi.core.authz import RolePolicy
    client, ctx, _, _, _, keys = world
    create = auth(keys, "ola", **OLA)
    other = {**NS, "namespace": "ledger-dev"}
    assert client.post(URL, json=other, headers=create).status_code == 202
    etag = created(world)
    delete = {**auth(keys, "ola", **OLA), "If-Match": f'"{etag}"'}
    assert client.delete(ONE, headers=delete).status_code == 202
    ctx.cfg.roles = RolePolicy({"roles": {"cmapi-requester": {"environments": ["rnd"]}}})
    for response in (client.post(URL, json=other, headers=create), client.delete(ONE, headers=delete)):
        assert response.status_code == 403 and response.json()["code"] == "environment-forbidden", response.text


@pytest.mark.parametrize("keep_own", [False, True])
@pytest.mark.parametrize("method", ["PUT", "PATCH"])
def test_sizing_with_several_quotas_refuses_before_normalising(world, method, keep_own):
    from test_multidoc_quota_250 import COMPUTE, EXTRA, one_file

    created(world)
    one_file(world, [EXTRA] if keep_own else [COMPUTE, EXTRA], keep_own=keep_own)
    tag = get(world, "quota").json()["etag"]
    r = write(world, method, "quota", {"hard": SMALL if method == "PUT" else {"pods": SMALL["pods"]}}, tag)
    assert r.status_code == 409 and r.json()["code"] == "several-resource-quotas"


def test_sizing_a_lone_adopted_quota_can_restore_the_current_named_tier(world):
    from test_multidoc_quota_250 import COMPUTE, one_file

    created(world)
    one_file(world, [COMPUTE], keep_own=False)
    tag = get(world, "quota").json()["etag"]
    r = write(world, "PUT", "quota", {"hard": SMALL}, tag)
    assert r.status_code == 200, r.text
    hard = rendered(r.json(), RQ)["spec"]["hard"]
    assert {k: hard[k] for k in SMALL} == SMALL


def test_empty_limits_put_requires_custom_tier(world):
    tag = created(world)
    r = write(world, "PUT", "limitrange", {"limitRange": {}}, tag)
    assert r.status_code == 422 and r.json()["errors"][0]["code"] == "limits-with-named-tier"


def test_quota_sizing_preserves_approved_limits_when_the_quota_is_missing(world):
    _, _, git, _, _, _ = world
    created(world, {**NS, "tier": "custom", "quota": SIZES, "limitRange": LIMITS})
    del git.branches["main"][f"clusters/CRC/namespaces/{NAME}/{RQ}"]
    git._sha("main")
    r = write(world, "PUT", "quota", {"hard": SMALL}, get(world, "quota").json()["etag"])
    assert r.status_code == 200, r.text
    assert all("/limitrange-" not in path for path in r.json()["changes"])


def test_equal_metadata_cannot_open_a_quota_only_rerender(world):
    _, _, git, _, _, _ = world
    created(world)
    tree = git.branches["main"]
    path = f"clusters/CRC/namespaces/{NAME}/{RQ}"
    rq = yaml.safe_load(tree[path])
    rq["spec"]["hard"]["requests.cpu"] = "6"
    tree[path] = yaml.safe_dump(rq)
    git._sha("main")
    tag = get(world, "metadata").json()["etag"]
    r = write(world, "PATCH", "metadata", {"labels": {"cmapi.net/team": "payments"}}, tag)
    assert r.status_code == 422 and r.json()["code"] == "no-change"


def test_sizing_to_a_named_tier_keeps_its_tier_change_approval(world):
    from cmapi.core.expression import Expression

    _, ctx, _, _, _, _ = world
    tag = created(world)
    ctx.cfg.approvals.thresholds.append((Expression('tierChange == "up"'), {"add": 1, "group": "approver-platform"}))
    r = write(world, "PUT", "quota", {"hard": MEDIUM}, tag, dry_run=False)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "pending_approval"
    assert any('tierChange' in reason for reason in r.json()["approval"]["reasons"])


@pytest.mark.parametrize("cpu", [{"cpu": "4"}, {"cpu": "4", "requests.cpu": "8"}])
def test_a_pods_patch_preserves_the_binding_cpu_in_git(world, cpu):
    from test_multidoc_quota_250 import one_file, quota

    created(world)
    one_file(world, [quota("compute", {**cpu, "requests.memory": "16Gi", "pods": "50"})], keep_own=False)
    tag = get(world, "quota").json()["etag"]
    r = write(world, "PATCH", "quota", {"hard": {"pods": "60"}}, tag)
    assert r.status_code == 200, r.text
    hard = rendered(r.json(), RQ)["spec"]["hard"]
    assert hard["requests.cpu"] == "4" and hard["pods"] == "60"


def outdated(world) -> str:
    """The namespace with a quota that the catalog has outgrown: Git holds 6 cores where tier small now gives 8, so the next
    plan renders the tier again and raises it (#710). The namespace's etag."""
    _, _, git, _, _, _ = world
    created(world)
    path = f"clusters/CRC/namespaces/{NAME}/{RQ}"
    rq = yaml.safe_load(git.branches["main"][path])
    rq["spec"]["hard"]["requests.cpu"] = "6"
    git.branches["main"][path] = yaml.safe_dump(rq)
    git._sha("main")
    return get(world, "metadata").json()["etag"]


def needs_a_person(ctx) -> None:
    """A change needs one approver in the cluster's environment, as in qa, uat and prod of the reference rules."""
    ctx.cfg.approvals.environments[ctx.registry.get("CRC").environment]["change"] = 1


TEAM_KEY = {"labels": {"app.ephico2real.com/component": "api"}}


def test_a_metadata_change_that_renders_the_tier_again_is_approved_as_a_quota_change(world):
    """docs/02, "Changing a tier": "the approval rules apply as for any quota change". The reference team-metadata policy
    auto-approves team keys in every environment; it must not approve the quota that the same plan raises."""
    _, ctx, _, _, _, _ = world
    tag = outdated(world)
    needs_a_person(ctx)
    r = write(world, "PATCH", "metadata", TEAM_KEY, tag)
    assert r.status_code == 200, r.text
    plan = r.json()
    assert rendered(plan, RQ)["spec"]["hard"]["requests.cpu"] == "8" and any(p.endswith(RQ) for p in plan["changes"])
    approval = plan["approval"]
    assert approval["auto"] is None and approval["autoFallback"] == "warnings", approval
    assert sum(slot["count"] for slot in approval["slots"]) == 1, approval
    assert [f["severity"] for f in plan["findings"] if f["rule"] == "objects_rendered_again"] == ["warning"], plan["findings"]


def test_a_team_key_change_alone_is_still_approved_by_the_metadata_policy(world):
    """The other side of the guard: with the tier up to date the plan changes namespace.yaml only, and team-metadata decides."""
    _, ctx, _, _, _, _ = world
    tag = created(world)
    needs_a_person(ctx)
    r = write(world, "PATCH", "metadata", TEAM_KEY, tag)
    assert r.status_code == 200, r.text
    plan = r.json()
    assert list(plan["changes"]) == [f"clusters/CRC/namespaces/{NAME}/namespace.yaml"], plan["changes"]
    assert plan["findings"] == [] and plan["approval"]["auto"] == "auto:team-metadata", plan["approval"]


def test_the_namespace_patch_of_the_same_team_key_names_its_own_plugin_and_needs_a_person(world):
    """#930: the namespace PATCH of the same labels names the namespaces plugin, which team-metadata does not match, so a
    portal that sends a labels-only change there waits for a person where the metadata route is auto-approved."""
    client, ctx, _, _, _, keys = world
    tag = created(world)
    needs_a_person(ctx)
    r = client.patch(f"{ONE}?dryRun=true", json=TEAM_KEY, headers={**auth(keys, "ola", **OLA), "If-Match": f'"{tag}"'})
    assert r.status_code == 200, r.text
    approval = r.json()["approval"]
    assert approval["auto"] is None and sum(slot["count"] for slot in approval["slots"]) == 1, approval


def test_a_governed_key_through_the_metadata_route_is_not_approved_by_the_team_policy(world):
    """#930 sends the portal's change to this route, so its other side is held here: cmapi.net/cost-center is declared in
    extraLabels.keys, so it is a governed key (MetadataKeys.classify), not a team key. Alone or beside a team key it leaves
    team-metadata (keyClasses: [team]) unmatched, and the environment's approver decides."""
    _, ctx, _, _, _, _ = world
    tag = created(world)
    needs_a_person(ctx)
    for body in ({"labels": {"cmapi.net/cost-center": "cc-4411"}},
                 {"labels": {"cmapi.net/cost-center": "cc-4411", **TEAM_KEY["labels"]}}):
        r = write(world, "PATCH", "metadata", body, tag)
        assert r.status_code == 200, r.text
        approval = r.json()["approval"]
        assert approval["auto"] is None and sum(slot["count"] for slot in approval["slots"]) == 1, (body, approval)


def test_a_null_map_in_a_metadata_patch_is_a_map_left_out(world):
    """The contract's own example of MetadataPatch sends `annotations: null` for "no annotations in this patch", as the
    namespace PATCH always read it: it must not come to mean the removal of every annotation."""
    tag = created(world)
    r = write(world, "PATCH", "metadata", {**TEAM_KEY, "annotations": None}, tag)
    assert r.status_code == 200, r.text
    assert r.json()["metadataDiff"]["annotations"] == {}, r.json()["metadataDiff"]
