"""The sample request and response of each operation, taken from a run and not written by hand (docs/04, the OpenAPI examples).

One scenario walks the whole API on the service suite's world: a namespace from a dry run to synced, a change that
needs an approval, a rejection, a cancellation, a failed request and its retry, a sync failure and its revert, a delete
to its prune, and each read. A recorder keeps one sample for each operationId and one for each problem code it meets.

cmapi/src/cmapi/contract/samples.json holds them. Values such as request IDs, times, etags and cursors differ at each
run, so this test compares those by shape (keys and types) with the committed file. It compares exactly what must not
change from run to run: the method, the path, the status, the media type and the fields of a problem. It fails when an
operation has no sample. To write the file again after a change to the API: CMAPI_WRITE_SAMPLES=1 with this test,
then CMAPI_WRITE_CONTRACT=1 with test_api_docs.py (the examples are in the OpenAPI document), then scripts/api-examples-doc.py.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from cmapi.core.identity.claims import Person
from cmapi.core.identity.directory import CachedDirectory, InMemoryDirectory
from test_flow import AMY, NS, OLA, OPAL, run_jobs

SAMPLES = Path(__file__).resolve().parents[2] / "src" / "cmapi" / "contract" / "samples.json"
ADMIN = dict(roles=["cmapi-admin"], groups=["/cmapi/app-cmapi-rbac-admin"])


class Recorder:
    def __init__(self, client, keys):
        self.client, self.keys = client, keys
        self.operations: dict[str, dict[str, Any]] = {}
        self.problems: dict[str, dict[str, Any]] = {}
        # A problem code that a second operation answers (#485): one sample for each operation, keyed "<operationId>:<code>".
        self.operation_problems: dict[str, dict[str, Any]] = {}

    def call(self, op: str, method: str, path: str, who: tuple[str, dict] | None, *, json_body: Any = None,
             headers: dict[str, str] | None = None, key: bool = False, keep: bool = True, content: bytes | None = None):
        """One call. The token never goes into a sample: the Authorization header is recorded as `Bearer $TOKEN`. `content` is a
        body sent as these bytes, for a call whose headers sign the exact bytes (the Git webhook, #783); it is recorded as JSON."""
        sent = dict(headers or {})
        if "Authorization" in sent:
            # A credential the call sends itself (the Argo CD webhook's bearer token): recorded as a placeholder, never its value.
            sent["Authorization"] = "Bearer $TOKEN"
        if key:
            sent["Idempotency-Key"] = str(uuid.uuid4())
        real = {**sent, **({"Authorization": headers["Authorization"]} if headers and "Authorization" in headers else {})}
        if who is not None:
            real["Authorization"] = f"Bearer {self.keys.token(who[0], **who[1])}"
            sent = {"Authorization": "Bearer $TOKEN", **sent}
        if content is not None:
            json_body = json.loads(content)
            r = self.client.request(method, path, content=content, headers={"Content-Type": "application/json", **real})
        else:
            r = self.client.request(method, path, json=json_body, headers=real)
        kind = r.headers.get("content-type", "").split(";")[0]
        body: Any = r.json() if kind.endswith("json") else r.text
        sample = {"request": {"method": method, "path": path, "headers": sent, **({"body": json_body} if json_body is not None else {})},
                  "response": {"status": r.status_code, "contentType": kind,
                               "headers": {k: r.headers[k] for k in ("etag", "www-authenticate", "content-disposition") if k in r.headers},
                               "body": body}}
        if kind == "application/problem+json":
            first = self.problems.setdefault(body["code"], {"operationId": op, **sample})
            if first["operationId"] != op:
                self.operation_problems.setdefault(f"{op}:{body['code']}", {"operationId": op, **sample})
        elif keep:
            self.operations.setdefault(op, sample)
        return r

    def operation_ids(self) -> set[str]:
        """Every called operation, including one whose only answer repeats another operation's problem code."""
        return ({k.split(":")[0] for k in self.operations}
                | {p["operationId"] for p in [*self.problems.values(), *self.operation_problems.values()]})


def test_a_repeated_problem_counts_both_operations_as_recorded():
    import httpx

    def refuse(request):
        return httpx.Response(404, json={"code": "object-not-found"},
                              headers={"content-type": "application/problem+json"})

    with httpx.Client(transport=httpx.MockTransport(refuse), base_url="https://cmapi.test") as client:
        rec = Recorder(client, None)
        rec.call("first", "GET", "/first", None)
        rec.call("second", "GET", "/second", None)
    assert rec.operations == {}
    assert rec.problems["object-not-found"]["operationId"] == "first"
    assert rec.operation_problems["second:object-not-found"]["operationId"] == "second"
    assert rec.operation_ids() == {"first", "second"}


KINDS = ("operations", "problems", "operationProblems")

# GET /admin/kpi reports each figure as a number, or as the text "unavailable" where the machine cannot measure it (a Mac has no
# cgroup files, a Linux runner does). So for that one sample only the keys are compared, not the type of each value.
MEASURED_OR_UNAVAILABLE = {"admin_kpi"}


def shape(value: Any, keys_only: bool = False) -> Any:
    """Keys and types, without the values: what a sample must keep from one run to the next."""
    if isinstance(value, dict):
        return {k: shape(v, keys_only) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [shape(value[0], keys_only)] if value else []
    return "value" if keys_only else type(value).__name__


def shapes(data: dict[str, Any]) -> dict[str, Any]:
    return {kind: {name: shape(sample, keys_only=name in MEASURED_OR_UNAVAILABLE) for name, sample in data[kind].items()}
            for kind in KINDS}


def differences(a: Any, b: Any, path: str = "") -> list[str]:
    """Where two shapes differ, as paths: the assertion's own diff of two large dicts does not show it."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = [f"{path}.{k}: only in the committed file" for k in a.keys() - b.keys()]
        out += [f"{path}.{k}: only in this run" for k in b.keys() - a.keys()]
        for k in a.keys() & b.keys():
            out += differences(a[k], b[k], f"{path}.{k}")
        return sorted(out)
    if isinstance(a, list) and isinstance(b, list) and a and b:
        return differences(a[0], b[0], f"{path}[0]")
    return [] if a == b else [f"{path}: committed {a!r}, this run {b!r}"]


REQUEST_ID = re.compile(r"req-\d{8}-\d{4}")
OPERATION_ID = re.compile(r"op-\d{8}-[0-9a-f]{8}")
RECOMMENDATION_ID = re.compile(r"(?<=/recommendations/)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def fixed(sample: dict[str, Any]) -> dict[str, Any]:
    """What a sample must keep exactly from one run to the next (#183): the method, the path, the status, the media type and,
    for a problem, its type, title, status and code, and for a create's dry run its metadata: each final value with its source,
    the same at each run (#479, R9). A request ID in the path has the date and a counter, and an operation ID the date and a
    random part (#26), and a recommendation ID is a random UUID (#29), so each is made neutral.
    The other values differ at each run (IDs, times, etags, cursors) and are held by their shape only."""
    request, response = sample["request"], sample["response"]
    path = RECOMMENDATION_ID.sub("<id>", OPERATION_ID.sub("op-<id>", REQUEST_ID.sub("req-<id>", request["path"])))
    out = {"method": request["method"], "path": path,
           "status": response["status"], "contentType": response["contentType"]}
    if request["method"] == "POST" and request["path"].endswith("/namespaces?dryRun=true") and response["status"] == 200:
        out["metadata"] = response["body"]["metadata"]
    if response["contentType"] == "application/problem+json":
        out["problem"] = {k: response["body"].get(k) for k in ("type", "title", "status", "code")}
    return out


def compare(committed: dict[str, Any], run: dict[str, Any]) -> list[str]:
    """Where the samples of a run differ from the committed ones: exactly for the fixed part, by shape for the rest."""
    def exact(data: dict[str, Any]) -> dict[str, Any]:
        return {kind: {name: fixed(sample) for name, sample in data[kind].items()} for kind in KINDS}

    return differences(exact(committed), exact(run), "exact") + differences(shapes(committed), shapes(run), "shape")


def test_a_changed_status_media_type_method_or_code_fails_the_comparison():
    """The comparison of shapes alone turned 202 into "int" and a problem code into "str", so each of these changes passed (#183)."""
    committed = json.loads(SAMPLES.read_text())
    assert compare(committed, copy.deepcopy(committed)) == []

    def changed(kind: str, name: str, change) -> list[str]:
        run = copy.deepcopy(committed)
        change(run[kind][name])
        return compare(committed, run)

    def set_(target: dict, key: str, value: Any) -> None:
        target[key] = value

    cases = {
        "the status of a write": changed("operations", "namespaces_create_namespace", lambda s: set_(s["response"], "status", 200)),
        "the media type of a response": changed("operations", "quotas_export", lambda s: set_(s["response"], "contentType", "application/json")),
        "the method of a request": changed("operations", "namespaces_update_namespace", lambda s: set_(s["request"], "method", "PUT")),
        "the path of a request": changed("operations", "requests_approve", lambda s: set_(s["request"], "path", s["request"]["path"].replace(":approve", ":accept"))),
        "the code of a problem": changed("problems", "namespace-exists", lambda s: set_(s["response"]["body"], "code", "change-pending")),
        "the status in the body of a problem": changed("problems", "precondition-required", lambda s: set_(s["response"]["body"], "status", 412)),
        "the status of a problem": changed("problems", "idempotency-key-required", lambda s: set_(s["response"], "status", 422)),
        "the type of a problem": changed("problems", "forbidden", lambda s: set_(s["response"]["body"], "type", "about:blank")),
    }
    passed = [name for name, found in cases.items() if not found]
    assert passed == [], f"the comparison does not see a change of: {passed}"
    # A value that differs at each run does not fail it: another request ID, in a path and in a body.
    again = copy.deepcopy(committed)
    sample = again["operations"]["requests_get_request"]
    sample["request"]["path"] = "/api/v1/requests/req-20270101-0042"
    sample["response"]["body"]["requestId"] = "req-20270101-0042"
    assert compare(committed, again) == []


def test_each_operation_has_a_sample_from_a_run(world, monkeypatch, tmp_path):
    client, ctx, git, kube, validator, keys = world
    # The answering process's pod is the machine's host name outside a cluster: the sample names a pod as a cluster would.
    monkeypatch.setattr("cmapi.core.kpi.pod_name", lambda: "cmapi-api-7d9f8b6c5-x2k4q")
    people = [Person(username="ola", email="ola@ephico2real.com", sub="sub-ola", given_name="Ola", family_name="Adeyemi", employee_id="1001"),
              Person(username="amy", email="amy@ephico2real.com", sub="sub-amy", given_name="Amy", family_name="Lee", employee_id="1002")]
    ctx.directory = ctx.pipeline.directory = CachedDirectory(InMemoryDirectory(people))
    rec = Recorder(client, keys)
    ola, amy, opal, admin = ("ola", OLA), ("amy", AMY), ("opal", OPAL), ("ada", ADMIN)
    base = "/api/v1/clusters/CRC/namespaces"

    # ---- reads that need nothing
    rec.call("core_version", "GET", "/api/v1/version", None)
    rec.call("core_me", "GET", "/api/v1/me", ola)
    rec.call("core_clusters", "GET", "/api/v1/clusters", ola)
    rec.call("core_probe", "POST", "/api/v1/clusters/CRC:probe", opal)
    rec.call("tiers_tiers", "GET", "/api/v1/tiers?environment=dev", ola)
    rec.call("core_metadata_keys", "GET", "/api/v1/metadata-keys", ola)
    rec.call("directory_search", "GET", "/api/v1/directory/users?q=ola", ola)
    rec.call("directory_get_user", "GET", "/api/v1/directory/users/ola", ola)
    rec.call("admin_integrations", "GET", "/api/v1/admin/integrations", ola)
    rec.call("admin_plugins", "GET", "/api/v1/admin/plugins", ola)
    rec.call("admin_switch_state", "GET", "/api/v1/admin/auto-approval", ola)

    # ---- a namespace: the dry run, the create, then the worker to synced
    # The dry run is of a custom-tier request with values beyond the tier (#211), so the sample shows `beyondTier` and the
    # approval that it adds. The create below is the small tier, which the baseline policy approves. No pvc value: the
    # storage switch of the instances' tiers.yaml is off, and the sample is a request that the instance takes (#253).
    sized = {**NS, "tier": "custom", "quota": {"requests.cpu": "4", "requests.memory": "8Gi", "pods": "20", "requests.storage": "500Gi"},
             "limitRange": {"container": {"default": {"cpu": "1", "memory": "1Gi"}, "max": {"cpu": "4", "memory": "8Gi"}}}}
    dry = rec.call("namespaces_create_namespace:dryRun", "POST", f"{base}?dryRun=true", ola, json_body=sized)
    assert dry.status_code == 200 and dry.json()["beyondTier"]["approvals"], dry.text
    # A refused dry run (#336): its errors name each key, as the portal's New namespace form maps them to its fields.
    refused = rec.call("namespaces_create_namespace", "POST", f"{base}?dryRun=true", ola,
                       json_body={**NS, "labels": {"cmapi.net/team": "Payments"}, "annotations": {}})
    assert refused.status_code == 422 and [(e["code"], e["key"]) for e in refused.json()["errors"]] == [
        ("invalid_value", "cmapi.net/team"), ("missing_required_key", "cmapi.net/team-dl")], refused.text
    created = rec.call("namespaces_create_namespace", "POST", base, ola, json_body=NS, key=True)
    assert created.status_code == 202, created.text
    rid = created.json()["requestId"]
    run_jobs(ctx)
    rec.call("requests_get_request", "GET", f"/api/v1/requests/{rid}", ola)
    rec.call("requests_get_events", "GET", f"/api/v1/requests/{rid}/events", ola)
    rec.call("requests_approval_status", "GET", f"/api/v1/requests/{rid}/approval-status", ola)
    for kind in ("Namespace", "ResourceQuota"):               # the fake cluster's watch does not stream: read the cache's lists again, as test_flow does
        ctx.registry.cache("CRC")._list(kind)
    # The lookup of #481: the sample shows total and facets beside the items, which the list without parameters has too.
    rec.call("namespaces_list_namespaces", "GET", f"{base}?q=pay&limit=10", ola)
    one = rec.call("namespaces_get_namespace", "GET", f"{base}/payments-dev", ola)
    etag = one.json()["etag"]
    rec.call("quotas_quotas", "GET", "/api/v1/quotas?limit=25", ola)
    rec.call("quotas_suggest", "GET", "/api/v1/quotas:suggest?q=pay", ola)
    rec.call("quotas_export", "GET", "/api/v1/quotas:export", ola)
    rec.call("admin_git_log", "GET", "/api/v1/admin/git-log", opal)
    rec.call("admin_kpi", "GET", "/api/v1/admin/kpi", opal)

    # ---- a change that needs an approval, and its approval
    change = rec.call("namespaces_update_namespace", "PATCH", f"{base}/payments-dev", ola, json_body={"tier": "large", "justification": "Load test next sprint"},
                      headers={"If-Match": f'"{etag}"'}, key=True)
    assert change.status_code == 202 and change.json()["status"] == "pending_approval", change.text
    rec.call("requests_list_requests", "GET", "/api/v1/requests?status=pending_approval&approver=me", amy)
    approved = rec.call("requests_approve", "POST", f"/api/v1/requests/{change.json()['requestId']}:approve", amy, json_body={"comment": "sizing reviewed"})
    assert approved.status_code == 200, approved.text
    run_jobs(ctx)

    # ---- one namespace's sub-resources (stories #22 and #25): each read, then a write of each, planned or requested
    def reread() -> str:
        for kind in ("Namespace", "ResourceQuota", "LimitRange"):
            ctx.registry.cache("CRC")._list(kind)
        return client.get(f"{base}/payments-dev", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()["etag"]

    def settle(r) -> None:
        """Approve the request as its rule asks, by approver-platform people, and run the worker to synced."""
        rid = r.json()["requestId"]
        for approver in ("amy", "pat", "pia"):
            status = client.get(f"/api/v1/requests/{rid}", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()
            if status["status"] != "pending_approval":
                break
            client.post(f"/api/v1/requests/{rid}:approve", json={}, headers={"Authorization": f"Bearer {keys.token(approver, **AMY)}"})
        run_jobs(ctx)
        done = client.get(f"/api/v1/requests/{rid}", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()
        assert done["status"] == "synced", done["status"]

    sub = f"{base}/payments-dev"
    etag = reread()
    rec.call("quotas_get_quota", "GET", f"{sub}/quota", ola)
    rec.call("quotas_get_limitrange", "GET", f"{sub}/limitrange", ola)
    rec.call("metadata_get_metadata", "GET", f"{sub}/metadata", ola)
    rec.call("quotas_put_quota:dryRun", "PUT", f"{sub}/quota?dryRun=true", ola,
             json_body={"hard": {"requests.cpu": "16", "requests.memory": "32Gi", "pods": "100"}}, headers={"If-Match": f'"{etag}"'})
    rec.call("quotas_patch_quota:dryRun", "PATCH", f"{sub}/quota?dryRun=true", ola, json_body={"hard": {"pods": "220"}},
             headers={"If-Match": f'"{etag}"'})
    sized = rec.call("quotas_patch_quota", "PATCH", f"{sub}/quota", ola,
                     json_body={"hard": {"pods": "220"}, "justification": "More pods for the load test"},
                     headers={"If-Match": f'"{etag}"'}, key=True)
    assert sized.status_code == 202, sized.text
    settle(sized)
    etag = reread()
    resized = rec.call("quotas_put_quota", "PUT", f"{sub}/quota", ola,
                       json_body={"hard": {"requests.cpu": "30", "requests.memory": "64Gi", "pods": "220"},
                                  "justification": "Two cores back after the load test"},
                       headers={"If-Match": f'"{etag}"'}, key=True)
    assert resized.status_code == 202, resized.text
    settle(resized)
    etag = reread()
    rec.call("quotas_put_limitrange:dryRun", "PUT", f"{sub}/limitrange?dryRun=true", ola,
             json_body={"limitRange": {"container": {"max": {"cpu": "4", "memory": "8Gi"}}}}, headers={"If-Match": f'"{etag}"'})
    rec.call("quotas_patch_limitrange:dryRun", "PATCH", f"{sub}/limitrange?dryRun=true", ola,
             json_body={"limitRange": {"container": {"max": {"cpu": "4"}}}}, headers={"If-Match": f'"{etag}"'})
    limited = rec.call("quotas_patch_limitrange", "PATCH", f"{sub}/limitrange", ola,
                       json_body={"limitRange": {"container": {"max": {"cpu": "4"}}}, "justification": "Batch jobs need 4 cores"},
                       headers={"If-Match": f'"{etag}"'}, key=True)
    assert limited.status_code == 202, limited.text
    settle(limited)
    etag = reread()
    relimited = rec.call("quotas_put_limitrange", "PUT", f"{sub}/limitrange", ola,
                         json_body={"limitRange": {"container": {"max": {"cpu": "4", "memory": "8Gi"}}},
                                    "justification": "Batch jobs need 8Gi too"},
                         headers={"If-Match": f'"{etag}"'}, key=True)
    assert relimited.status_code == 202, relimited.text
    settle(relimited)
    etag = reread()
    rec.call("metadata_put_metadata:dryRun", "PUT", f"{sub}/metadata?dryRun=true", ola,
             json_body={"labels": {"cmapi.net/team": "payments"},
                        "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}}, headers={"If-Match": f'"{etag}"'})
    rec.call("metadata_patch_metadata:dryRun", "PATCH", f"{sub}/metadata?dryRun=true", ola,
             json_body={"labels": {"app.ephico2real.com/component": "api"}}, headers={"If-Match": f'"{etag}"'})
    tagged = rec.call("metadata_patch_metadata", "PATCH", f"{sub}/metadata", ola,
                      json_body={"labels": {"app.ephico2real.com/component": "api"}, "justification": "Name the component"},
                      headers={"If-Match": f'"{etag}"'}, key=True)
    assert tagged.status_code == 202 and tagged.json()["plugin"] == "metadata", tagged.text
    settle(tagged)
    etag = reread()
    # The whole set: the keys that Git holds and one more. Leaving one out would remove it (cost-center is read again below).
    replaced = rec.call("metadata_put_metadata", "PUT", f"{sub}/metadata", ola,
                        json_body={"labels": {"cmapi.net/team": "payments", "cmapi.net/cost-center": "cc-4410",
                                              "app.ephico2real.com/component": "api", "app.ephico2real.com/owner": "payments"},
                                   "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"},
                                   "justification": "Name the owner"},
                        headers={"If-Match": f'"{etag}"'}, key=True)
    assert replaced.status_code == 202, replaced.text
    settle(replaced)

    # ---- a namespace with an expiry, and an extension of it; then a request that is rejected, and one that its requester cancels
    from datetime import date, timedelta
    from cmapi.plugins.expiration.rules import utc_today
    sprint = client.post(base, json={**NS, "namespace": "sprint-dev", "expiresAt": (utc_today() + timedelta(days=20)).isoformat()},
                         headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    assert sprint.status_code == 202, sprint.text
    if sprint.json()["status"] == "pending_approval":
        client.post(f"/api/v1/requests/{sprint.json()['requestId']}:approve", json={}, headers={"Authorization": f"Bearer {keys.token('amy', **AMY)}"})
    run_jobs(ctx)
    etag = client.get(f"{base}/sprint-dev", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()["etag"]
    ctx.registry.cache("CRC")._list("Namespace")
    rec.call("expiration_get_expiration", "GET", f"{base}/sprint-dev/expiration", ola)
    ext = rec.call("namespaces_extend", "POST", f"{base}/sprint-dev/expiration:extend", ola, json_body={"days": 7, "justification": "Another sprint"},
                   headers={"If-Match": f'"{etag}"'}, key=True)
    assert ext.status_code == 202, ext.text
    if ext.json()["status"] == "pending_approval":
        rec.call("requests_reject", "POST", f"/api/v1/requests/{ext.json()['requestId']}:reject", amy, json_body={"comment": "Ask again nearer the date"})
    run_jobs(ctx)
    second = client.post(base, json={**NS, "namespace": "ledger-dev", "tier": "large"},
                         headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    assert second.status_code == 202 and second.json()["status"] == "pending_approval", second.text
    if "requests_reject" not in rec.operations:
        third = client.post(base, json={**NS, "namespace": "billing-dev", "tier": "large"},
                            headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
        rec.call("requests_reject", "POST", f"/api/v1/requests/{third.json()['requestId']}:reject", amy, json_body={"comment": "Use the medium tier"})
    rec.call("requests_cancel", "POST", f"/api/v1/requests/{second.json()['requestId']}:cancel", ola)

    # ---- the kill switch
    rec.call("admin_pause", "POST", "/api/v1/admin/auto-approval:pause", admin, json_body={"reason": "incident 1234"})
    rec.call("admin_resume", "POST", "/api/v1/admin/auto-approval:resume", admin, json_body={"reason": "incident 1234 closed"})

    # ---- a request whose pull request was changed by someone else fails; an operator retries it
    run_jobs(ctx)
    failing = client.post(base, json={**NS, "namespace": "search-dev"},
                          headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    frid = failing.json()["requestId"]
    if failing.json()["status"] == "pending_approval":        # the day's auto-approvals for the team are used up
        client.post(f"/api/v1/requests/{frid}:approve", json={}, headers={"Authorization": f"Bearer {keys.token('amy', **AMY)}"})
    for _ in range(6):                                        # one job at a time, until the pull request is open and not yet checked
        ran = run_jobs(ctx, limit=1)
        if ran == ["open_pr"] or not ran:
            break
    view = client.get(f"/api/v1/requests/{frid}", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()
    assert view["pr"], view["status"]
    path = "clusters/CRC/namespaces/search-dev/resourcequota-search-dev-quota.yaml"
    git.tamper(view["pr"]["branch"], path, git.branches[view["pr"]["branch"]][path].replace("requests.cpu: '8'", "requests.cpu: '80'"))
    run_jobs(ctx)
    retried = rec.call("requests_retry", "POST", f"/api/v1/requests/{frid}:retry", opal)
    assert retried.status_code == 200, retried.text
    run_jobs(ctx)

    # ---- revert is only for a request whose sync failed: on a synced one it is refused, and that refusal is the sample of invalid-transition
    rec.call("requests_revert", "POST", f"/api/v1/requests/{frid}:revert", opal)

    # ---- a delete: approved, merged, then the prune that an operator confirms
    etag = client.get(f"{base}/search-dev", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()["etag"]
    planned_delete = rec.call("namespaces_delete_namespace:dryRun", "DELETE", f"{base}/search-dev?dryRun=true", ola,
                              headers={"If-Match": f'"{etag}"'})
    assert planned_delete.status_code == 200, planned_delete.text
    deleted = rec.call("namespaces_delete_namespace", "DELETE", f"{base}/search-dev", ola, headers={"If-Match": f'"{etag}"'}, key=True)
    assert deleted.status_code == 202, deleted.text
    client.post(f"/api/v1/requests/{deleted.json()['requestId']}:approve", json={}, headers={"Authorization": f"Bearer {keys.token('amy', **AMY)}"})
    run_jobs(ctx)
    pruned = rec.call("admin_prune_confirm", "POST", "/api/v1/admin/prune:confirm", opal, json_body={"namespace": "search-dev", "clusterId": "CRC"})
    assert pruned.status_code == 200, pruned.text
    run_jobs(ctx)

    # ---- a request whose sync fails, and its revert: another party makes the namespace on the cluster after the plan, so the
    # delivery refuses to take it over (jobs/watch_sync.py), and an operator reverts the request
    lost = client.post(base, json={**NS, "namespace": "orders-dev"},
                       headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    assert lost.status_code == 202, lost.text
    lrid = lost.json()["requestId"]
    if lost.json()["status"] == "pending_approval":
        client.post(f"/api/v1/requests/{lrid}:approve", json={}, headers={"Authorization": f"Bearer {keys.token('amy', **AMY)}"})
    # Since #286 apply mode applies before the merge, and a refusal there fails the request with nothing in Git to revert:
    # the sample takes the merge-first path (a PR merged on the host), where watch_sync refuses and the request is sync_failed.
    from test_review_d_delivery import run_until_merged
    run_until_merged(ctx)
    kube.add_unmanaged_namespace("orders-dev")
    run_jobs(ctx)
    state = client.get(f"/api/v1/requests/{lrid}", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()
    assert state["status"] == "sync_failed", state["status"]
    reverted = rec.call("requests_revert", "POST", f"/api/v1/requests/{lrid}:revert", opal)
    assert reverted.status_code == 200, reverted.text
    run_jobs(ctx)

    # ---- the dry run of a change: the plan of a PATCH, with nothing written
    etag = client.get(f"{base}/payments-dev", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()["etag"]
    planned = rec.call("namespaces_update_namespace:dryRun", "PATCH", f"{base}/payments-dev?dryRun=true", ola,
                       json_body={"tier": "medium", "labels": {"cmapi.net/cost-center": None},
                                  "annotations": {"runbook.ephico2real.com/url": "https://wiki.ephico2real.com/payments/runbook"},
                                  "justification": "A smaller size after the load test, with the metadata tidied"},
                       headers={"If-Match": f'"{etag}"'})
    assert planned.status_code == 200, planned.text
    # #481: the merge patch's effective changes, a removal and an addition, each with its source.
    assert set(planned.json()["metadataDiff"]["labels"]) == {"cmapi.net/cost-center"}, planned.text

    # ---- the refusals a client meets most
    rec.call("core_me", "GET", "/api/v1/me", None)                                                            # 401
    rec.call("admin_pause", "POST", "/api/v1/admin/auto-approval:pause", ola, json_body={"reason": "x"})     # 403
    rec.call("admin_pause", "POST", "/api/v1/admin/auto-approval:pause?dryRun=true", admin, json_body={"reason": "x"})  # 400: no dry run
    rec.call("requests_get_request", "GET", "/api/v1/requests/req-00000000-0000", ola)                        # 404
    rec.call("namespaces_create_namespace", "POST", base, ola, json_body=NS)                                  # 400: no Idempotency-Key
    rec.call("namespaces_create_namespace", "POST", base, ola, json_body=NS, key=True)                        # 409: exists
    rec.call("namespaces_update_namespace", "PATCH", f"{base}/payments-dev", ola, json_body={"tier": "small"}, key=True)   # 428
    rec.call("namespaces_update_namespace", "PATCH", f"{base}/payments-dev", ola, json_body={"tier": "small"}, headers={"If-Match": '"stale"'}, key=True)  # 412
    rec.call("namespaces_create_namespace", "POST", base, ola, json_body={**NS, "namespace": "kube-tools"}, key=True)      # 422 reserved
    rec.call("quotas_quotas", "GET", "/api/v1/quotas?sort=nope", ola)                                         # 400 invalid-sort
    rec.call("quotas_export", "GET", "/api/v1/quotas:export?sort=nope", ola)                                  # 400 invalid-sort

    # ---- expiry (#318): the dry run of each write, a date for a permanent namespace, a date made permanent, then the list
    def etag_of(ns: str) -> str:
        return client.get(f"{base}/{ns}", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()["etag"]

    until = (utc_today() + timedelta(days=21)).isoformat()
    fresh = client.post(base, json={**NS, "namespace": "notes-dev"},
                        headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    assert fresh.status_code == 202, fresh.text
    if fresh.json()["status"] == "pending_approval":
        client.post(f"/api/v1/requests/{fresh.json()['requestId']}:approve", json={}, headers={"Authorization": f"Bearer {keys.token('amy', **AMY)}"})
    run_jobs(ctx)
    rec.call("namespaces_extend:dryRun", "POST", f"{base}/sprint-dev/expiration:extend?dryRun=true", ola, json_body={"days": 7},
             headers={"If-Match": f'"{etag_of("sprint-dev")}"'})
    rec.call("namespaces_set_expiry", "POST", f"{base}/sprint-dev/expiration:set", ola, json_body={"until": until},
             headers={"If-Match": f'"{etag_of("sprint-dev")}"'}, key=True)                                  # 422 expiration-already-set
    rec.call("namespaces_set_expiry:dryRun", "POST", f"{base}/notes-dev/expiration:set?dryRun=true", ola,
             json_body={"until": until, "justification": "A load test this sprint"}, headers={"If-Match": f'"{etag_of("notes-dev")}"'})
    dated = rec.call("namespaces_set_expiry", "POST", f"{base}/notes-dev/expiration:set", ola,
                     json_body={"until": until, "justification": "A load test this sprint"}, headers={"If-Match": f'"{etag_of("notes-dev")}"'}, key=True)
    assert dated.status_code == 202, dated.text
    run_jobs(ctx)
    rec.call("namespaces_make_permanent:dryRun", "POST", f"{base}/sprint-dev/expiration:makePermanent?dryRun=true", ola,
             json_body={"justification": "In production use"}, headers={"If-Match": f'"{etag_of("sprint-dev")}"'})
    permanent = rec.call("namespaces_make_permanent", "POST", f"{base}/sprint-dev/expiration:makePermanent", ola,
                         json_body={"justification": "In production use"}, headers={"If-Match": f'"{etag_of("sprint-dev")}"'}, key=True)
    assert permanent.status_code == 202 and permanent.json()["status"] == "pending_approval", permanent.text
    ctx.registry.cache("CRC")._list("Namespace")
    listed = rec.call("expiration_expirations", "GET", "/api/v1/expirations?limit=25", ola)
    rows = {i["name"]: (i["expiresAt"], i["state"], i["openRequest"]) for i in listed.json()["items"]}
    assert rows["notes-dev"] == (until, "active", None) and rows["sprint-dev"][2] == permanent.json()["requestId"], listed.text

    # ---- policies (#302): Kyverno v1.20 on the cluster in audit, one namespace failing a rendered policy, and the refusals
    # above (the reserved name kube-tools) as cmapi stored them
    from test_policies_302 import KYVERNO, live_bundle, ns_report, pick, result
    kube.served_groups = set(KYVERNO)
    live_bundle(kube, ctx)
    ns_report(kube, "payments-dev", [result(pick(ctx, "prefix"), "fail", "the label keys other.example/x are not declared in "
                                     "metadata-keys.yaml, and are outside extraLabels.allowOther.prefixes"),
                                     result(pick(ctx, "max"), "pass")])
    ctx.registry.cache("CRC")._list("Namespace")
    ctx.registry.clusters["CRC"].reports.sync()
    found = rec.call("policies_results", "GET", "/api/v1/policies/results?limit=25", ola)
    assert found.status_code == 200 and found.json()["items"], found.text
    refused = rec.call("policies_rejections", "GET", "/api/v1/policies/rejections?since=7d", ola)
    assert refused.status_code == 200 and refused.json()["items"], refused.text
    bundle = rec.call("policies_bundle", "GET", "/api/v1/policies?clusterId=CRC", ola)
    assert bundle.status_code == 200 and any(p["failing"] for p in bundle.json()["policies"]), bundle.text

    # ---- one tier and the namespaces on it (docs/02, "Tiers")
    rec.call("tiers_tier", "GET", "/api/v1/tiers/small?environment=dev", ola)
    rec.call("tiers_tier", "GET", "/api/v1/tiers/xlarge", ola)                                               # 404 tier-not-found
    on_tier = rec.call("tiers_tier_namespaces", "GET", "/api/v1/tiers/small/namespaces?limit=25", ola)
    assert on_tier.status_code == 200 and on_tier.json()["items"], on_tier.text

    # ---- capacity (#302): the managed quotas of the namespaces above against CRC's simulated size, with the allocatable of
    # one node as measured on CRC beside it
    from test_capacity_ledger_302 import node
    kube.objects[("Node", "", "crc")] = node("crc", cpu="7800m", memory="20013044Ki")
    ctx.registry.cache("CRC")._list("ResourceQuota")
    ctx.registry.clusters["CRC"].nodes.sync()
    capacity = rec.call("capacity_capacity", "GET", "/api/v1/capacity", ola)
    assert capacity.status_code == 200 and capacity.json()["clusters"][0]["state"] == "ok", capacity.text

    # ---- the snapshots and placement (#21, #303): a run of CRC's snapshot, its rows, then a placement and the creates that
    # refuse a placement of another target or none
    run = rec.call("capacity_run_snapshot", "POST", "/api/v1/clusters/CRC/capacity/snapshots:run", opal)
    assert run.status_code == 202 and "capacity_snapshot" in run_jobs(ctx), run.text
    rec.call("capacity_cluster_capacity", "GET", "/api/v1/clusters/CRC/capacity", ola)
    rec.call("capacity_cluster_capacity", "GET", "/api/v1/clusters/NOPE/capacity", ola)                         # 404
    ask = {"environment": "dev", "team": "payments", "tier": "small", "constraints": {"region": "us-central"}}
    dry = rec.call("capacity_place:dryRun", "POST", "/api/v1/capacity:place?dryRun=true", ola, json_body=ask)
    assert dry.status_code == 200 and dry.json()["ranked"], dry.text
    placed = rec.call("capacity_place", "POST", "/api/v1/capacity:place", ola, json_body={**ask, "team": "billing"})
    assert placed.status_code == 201, placed.text
    rec.call("capacity_place", "POST", "/api/v1/capacity:place", ola,
             json_body={**ask, "constraints": {"region": "eu-west"}})                                             # 422 no-placement
    other = {**NS, "namespace": "payments-placed", "placementId": placed.json()["placementId"]}
    rec.call("namespaces_create_namespace", "POST", f"{base}?dryRun=true", ola, json_body=other)                 # 422 mismatch
    rec.call("namespaces_create_namespace", "POST", f"{base}?dryRun=true", ola,
             json_body={**other, "placementId": "pl-20260101-00000000"})                                           # 422 not found

    # ---- the reports of story #27: the namespaces made above, a usage sweep's quota efficiency, the namespaces that cmapi does not
    # manage, the monthly KPI export (last month's, which the run has no request in: each value null), and the requests decided
    # in the last week (#304)
    from datetime import datetime, timezone
    from test_reports_27 import run_jobs_of, seed_sweep
    rec.call("reports_namespaces", "GET", "/api/v1/reports/namespaces?createdSince=30d&limit=2", opal)
    seed_sweep(ctx, datetime.now(timezone.utc).date(), {"payments-dev": {"cpu": (0.6, 2.0), "memory": (2**30, 4 * 2**30)},
                                                        "notes-dev": {"cpu": (None, None), "memory": (None, None)}})
    rec.call("reports_quota_efficiency_report", "GET", "/api/v1/reports/quota-efficiency", opal)
    kube.add_unmanaged_namespace("legacy-app")
    ctx.registry.cache("CRC")._list("Namespace")
    rec.call("reports_unmanaged", "GET", "/api/v1/reports/unmanaged-namespaces", opal)
    assert run_jobs_of(ctx, "kpi_export") == 1
    rec.call("reports_kpi_export", "GET", "/api/v1/reports/kpis", opal)
    rec.call("requests_list_requests:decidedSince", "GET", "/api/v1/requests?decidedSince=7d&limit=2", opal)

    # ---- usage, analysis and rightsizing (#27, #29): payments-dev judged from a stand-in Thanos (usage_fake), its pods requesting
    # half of its quota and using far less; its quota last changed 40 days ago, past docs/03's 30 quiet days. Then the
    # capacity history, forecast and check over the snapshot above, and the stored backtest. The recommendation is applied and
    # another one dismissed at the end of the walk, where the request it opens holds no namespace that a later step changes.
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from sqlalchemy import update
    from cmapi.capacity.usage import PromUsage
    from cmapi.core.db.models import ChangeRequestRow
    from cmapi.core.db.repo import JobRepo
    from usage_fake import GiB, Fake, FakeMetrics

    def wasteful(ns: str) -> Fake:
        """Pods requesting 4 cores and 6 GiB of the small tier's 8 and 16, and using 0.3 cores and 1.5 GiB at most."""
        held_quota = kube.objects[("ResourceQuota", ns, f"{ns}-quota")]
        held_quota["status"]["used"].update({"requests.cpu": "4", "requests.memory": "6Gi"})
        with ctx.db.session() as s:
            s.execute(update(ChangeRequestRow).where(ChangeRequestRow.namespace == ns)
                      .values(merged_at=_dt.now(_tz.utc) - _td(days=40)))
        return Fake(cpu=(0.3, 0.3, 0.3, 0.5, None), memory=(GiB, GiB, GiB, 1.5 * GiB, None),
                    quota={"cpu": (0.5, 0.0, 0.6), "memory": (0.4, 0.0, 0.5)},
                    pods={"cpu": (4.0, 8.0), "memory": (6 * GiB, 12 * GiB)})

    before = ctx.usage
    metrics = FakeMetrics({"payments-dev": wasteful("payments-dev")})
    ctx.registry.cache("CRC")._list("Namespace")
    ctx.registry.cache("CRC")._list("ResourceQuota")
    ctx.usage = ctx.pipeline.usage = PromUsage(metrics)
    swept = rec.call("capacity_run_sweep_now", "POST", "/api/v1/clusters/CRC/analysis/sweeps:run", opal)
    assert swept.status_code == 202 and "usage_sweep" in run_jobs(ctx), swept.text
    rec.call("capacity_namespace_usage", "GET", f"{base}/payments-dev/usage?window=14d", ola)
    rec.call("capacity_namespace_analysis", "GET", f"{base}/payments-dev/analysis", ola)
    rec.call("capacity_analysis_namespaces", "GET", "/api/v1/clusters/CRC/analysis/namespaces?kind=waste&limit=25", ola)
    recos = rec.call("capacity_recommendations", "GET", "/api/v1/clusters/CRC/analysis/recommendations?state=open", ola)
    assert recos.status_code == 200 and recos.json()["items"], recos.text
    reco_path = f"{base}/payments-dev/recommendations/{recos.json()['items'][0]['id']}"
    plan_reco = rec.call("capacity_apply_recommendation:dryRun", "POST", f"{reco_path}:apply?dryRun=true", ola,
                         headers={"If-Match": f'"{etag_of("payments-dev")}"'})
    assert plan_reco.status_code == 200, plan_reco.text
    rec.call("capacity_dismiss_recommendation", "POST", f"{reco_path}:dismiss", ola,
             json_body={"reason": "Month-end batch needs the headroom", "until": "2026-01-01"})                  # 422 past
    ctx.usage = ctx.pipeline.usage = before
    check = rec.call("capacity_capacity_check", "POST", "/api/v1/capacity:check", ola,
                     json_body={"clusterId": "CRC", "tier": "medium"})
    assert check.status_code == 200, check.text
    rec.call("capacity_cluster_capacity_history", "GET", "/api/v1/clusters/CRC/capacity/history?scope=cluster&resolution=1h", ola)
    rec.call("capacity_fleet_capacity_history", "GET", "/api/v1/capacity/history?groupBy=environment&resolution=1d", ola)
    rec.call("capacity_capacity_forecast", "GET", "/api/v1/capacity/forecast?groupBy=environment", ola)
    with ctx.db.session() as s:
        JobRepo(s).enqueue("placement_backtest")
    assert "placement_backtest" in run_jobs(ctx)
    rec.call("capacity_capacity_reports", "GET", "/api/v1/capacity/reports?kind=placement-backtest&limit=1", opal)

    # ---- a conditional read's If-Match (#590): a tag that is not the answer's is 412, with the current etag
    rec.call("core_metadata_keys", "GET", "/api/v1/metadata-keys", ola, headers={"If-Match": '"stale"'})       # 412
    rec.call("capacity_capacity", "GET", "/api/v1/capacity", ola, headers={"If-Match": '"stale"'})            # 412

    # ---- the refusals of a change and of its reads (#485): one answer for each, recorded for its own operation
    patch_url = f"{base}/payments-dev"
    now = client.get(patch_url, headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"})
    assert now.status_code == 200, now.text
    held = {"If-Match": f'"{now.json()["etag"]}"'}
    rec.call("namespaces_update_namespace", "PATCH", f"{patch_url}?dryRun=true", None, json_body={"tier": "small"}, headers=held)      # 401
    rec.call("namespaces_update_namespace", "PATCH", f"{patch_url}?dryRun=true", amy, json_body={"tier": "small"}, headers=held)       # 403: no namespaces:write
    rec.call("namespaces_update_namespace", "PATCH", patch_url, ola, json_body={"tier": "small"}, headers=held)                         # 400: no Idempotency-Key
    rec.call("namespaces_update_namespace", "PATCH", "/api/v1/clusters/NOPE/namespaces/payments-dev?dryRun=true", ola,
             json_body={"tier": "small"}, headers=held)                                                                                  # 404 cluster
    rec.call("namespaces_update_namespace", "PATCH", f"{base}/not-there-dev?dryRun=true", ola, json_body={"tier": "small"}, headers=held)  # 404 namespace
    rec.call("namespaces_update_namespace", "PATCH", f"{patch_url}?dryRun=true", ola, json_body={"labels": "cmapi.net/team=x"}, headers=held)  # 422 validation
    rec.call("namespaces_update_namespace", "PATCH", f"{patch_url}?dryRun=true", ola, headers=held,
             json_body={"labels": {"cmapi.net/tier": "large", "other.example/x": "1", "cmapi.net/team": "Payments"},
                        "annotations": {"cmapi.net/team-dl": None}})                                                                     # 422 one entry per key
    rec.call("namespaces_update_namespace", "PATCH", f"{patch_url}?dryRun=true", ola, headers=held,
             json_body={"labels": {"cmapi.net/team": "payments"}})                                                                       # 422 no-change
    rec.call("namespaces_get_namespace", "GET", "/api/v1/clusters/NOPE/namespaces/payments-dev", ola)                                    # 404 cluster
    rec.call("namespaces_get_namespace", "GET", f"{base}/not-there-dev", ola)                                                            # 404 namespace
    rec.call("namespaces_list_namespaces", "GET", f"{base}?limit=0", ola)                                                                # 422 validation
    rec.call("namespaces_list_namespaces", "GET", "/api/v1/clusters/NOPE/namespaces?q=pay", ola)                                         # 404 cluster
    # Two writes on one namespace: the second is held by the first (409), and a key used for another body is a replay (409).
    audit = client.post(base, json={**NS, "namespace": "audit-dev"},
                        headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}", "Idempotency-Key": str(uuid.uuid4())})
    assert audit.status_code == 202, audit.text
    if audit.json()["status"] == "pending_approval":
        client.post(f"/api/v1/requests/{audit.json()['requestId']}:approve", json={}, headers={"Authorization": f"Bearer {keys.token('amy', **AMY)}"})
    run_jobs(ctx)
    ctx.registry.cache("CRC")._list("Namespace")
    held_audit = {"If-Match": f'"{etag_of("audit-dev")}"'}
    key = str(uuid.uuid4())
    first = rec.call("namespaces_update_namespace", "PATCH", f"{base}/audit-dev", ola, headers={**held_audit, "Idempotency-Key": key},
                     json_body={"labels": {"cmapi.net/cost-center": "cc-4420"}, "justification": "Book the cost to its code"})
    assert first.status_code == 202, first.text
    rec.call("namespaces_update_namespace", "PATCH", f"{base}/audit-dev", ola, headers={**held_audit, "Idempotency-Key": key},
             json_body={"labels": {"cmapi.net/cost-center": "cc-4421"}, "justification": "Book the cost to its code"})                 # 409 replay
    rec.call("namespaces_update_namespace", "PATCH", f"{base}/audit-dev", ola, headers=held_audit, key=True,
             json_body={"labels": {"cmapi.net/cost-center": "cc-4422"}, "justification": "Book the cost to another code"})            # 409 held

    # ---- adoption (story #26): the owner's sample namespace, made the old way and labelled for adoption; its candidates, the
    # dry run, the request, and a namespace without the opt-in label, which is refused. A requester adopts (self-service, #739),
    # and the request adds the two required keys that the namespace lacks; a key it has is refused (adoption-key-held).
    from test_adoption_26 import owner_sample
    owner_sample(kube)
    kube.objects[("Namespace", "", "legacy-tools")] = {"metadata": {"name": "legacy-tools", "uid": "uid-legacy", "labels": {
        "cmapi.net/adopt": "true"}, "annotations": {"argocd.argoproj.io/tracking-id": "legacy-tools:/Namespace:/legacy-tools"}}}
    rec.call("adoption_candidates", "GET", "/api/v1/clusters/CRC/adoption/candidates", ola)
    rec.call("adoption_skipped", "GET", "/api/v1/clusters/CRC/adoption/skipped", ola)
    adopt_url = f"{base}/abc-rnd:adopt"
    planned_adoption = rec.call("adoption_adopt:dryRun", "POST", f"{adopt_url}?dryRun=true", ola,
                                json_body={"justification": "Bring abc-rnd under cmapi"})
    assert planned_adoption.status_code == 200 and planned_adoption.json()["adoption"], planned_adoption.text
    supplied = {"justification": "Bring abc-rnd under cmapi", "labels": {"cmapi.net/team": "abc"},
                "annotations": {"cmapi.net/team-dl": "abc-team@ephico2real.com"}}
    adopted = rec.call("adoption_adopt", "POST", adopt_url, ola, json_body=supplied, key=True)
    assert adopted.status_code == 202 and adopted.json()["status"] == "pending_approval", adopted.text
    rec.call("adoption_adopt", "POST", f"{base}/legacy-tools:adopt?dryRun=true", ola, json_body={})          # 409 not adoptable
    rec.call("adoption_adopt", "POST", f"{adopt_url}?dryRun=true", ola,
             json_body={"labels": {"company.net/lob": "other"}})                                         # 422 adoption-key-held

    # ---- ServiceAccount access (story #23): a ServiceAccount, an edit grant and the anyuid SCC, each through approval and Git;
    # their reads, a metadata patch, the removals; and the refusals that only these routes answer.
    from test_serviceaccounts_23 import PAT, SA, seed_roles
    seed_roles(kube)
    pat = ("pat", PAT)
    sas = f"{base}/payments-dev/serviceaccounts"
    sa_url = f"{sas}/payments-deployer"

    def delivered(r, *approvers) -> None:
        assert r.status_code == 202, r.text
        for who in approvers:
            client.post(f"/api/v1/requests/{r.json()['requestId']}:approve", json={},
                        headers={"Authorization": f"Bearer {keys.token(who[0], **who[1])}"})
        run_jobs(ctx)

    rec.call("serviceaccounts_create_serviceaccount:dryRun", "POST", f"{sas}?dryRun=true", ola, json_body=SA)
    delivered(rec.call("serviceaccounts_create_serviceaccount", "POST", sas, ola, json_body=SA, key=True), amy)
    rec.call("serviceaccounts_create_serviceaccount", "POST", f"{sas}?dryRun=true", ola, json_body={**SA, "name": "builder"})  # 422
    rec.call("serviceaccounts_create_serviceaccount", "POST", f"{sas}?dryRun=true", ola, json_body=SA)                         # 409 exists
    kube.objects[("ServiceAccount", "payments-dev", "legacy")] = {"kind": "ServiceAccount",
                                                                  "metadata": {"name": "legacy", "namespace": "payments-dev"}}
    rec.call("serviceaccounts_create_serviceaccount", "POST", f"{sas}?dryRun=true", ola,
             json_body={**SA, "name": "legacy"})                                                                                # 409 unmanaged
    rec.call("serviceaccounts_list_serviceaccounts", "GET", sas, ola)
    rec.call("serviceaccounts_get_serviceaccount", "GET", sa_url, ola)
    edit = {"kind": "ClusterRole", "name": "edit", "justification": "The pipeline deploys the payments service"}
    # The dry run is admin's: the owner's decision of 2026-12-02 puts it on the default allowlist with one more approval.
    planned_admin = rec.call("sa_grants_create_grant:dryRun", "POST", f"{sa_url}/grants?dryRun=true", ola,
                             json_body={"kind": "ClusterRole", "name": "admin", "justification": "The team's operator SA"})
    assert sum(s["count"] for s in planned_admin.json()["approval"]["slots"]) == 2, planned_admin.text
    delivered(rec.call("sa_grants_create_grant", "POST", f"{sa_url}/grants", ola, json_body=edit, key=True), amy)
    rec.call("sa_grants_create_grant", "POST", f"{sa_url}/grants?dryRun=true", ola, json_body=edit)                         # 409 grant-exists
    rec.call("sa_grants_create_grant", "POST", f"{sa_url}/grants?dryRun=true", ola,
             json_body={"kind": "ClusterRole", "name": "cluster-admin"})                                                        # 422 not_allowlisted
    rec.call("sa_grants_list_grants", "GET", f"{sa_url}/grants", ola)
    anyuid = {"scc": "anyuid", "justification": "The vendor image runs as a fixed UID"}
    rec.call("scc_grants_create_scc_grant:dryRun", "POST", f"{sa_url}/scc?dryRun=true", ola, json_body=anyuid)
    delivered(rec.call("scc_grants_create_scc_grant", "POST", f"{sa_url}/scc", ola, json_body=anyuid, key=True), amy, pat)
    rec.call("scc_grants_list_scc_grants", "GET", f"{sa_url}/scc", ola)
    meta = rec.call("metadata_get_serviceaccount_metadata", "GET", f"{sa_url}/metadata", ola)
    held_sa = {"If-Match": meta.headers["etag"]}
    component = {"labels": {"app.ephico2real.com/component": "deployer"}, "justification": "Name the component"}
    rec.call("metadata_patch_serviceaccount_metadata:dryRun", "PATCH", f"{sa_url}/metadata?dryRun=true", ola, json_body=component,
             headers=held_sa)
    delivered(rec.call("metadata_patch_serviceaccount_metadata", "PATCH", f"{sa_url}/metadata", ola, json_body=component,
                       headers=held_sa, key=True))
    held_sa = {"If-Match": client.get(sa_url, headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).headers["etag"]}
    replaced = {"labels": SA["labels"], "annotations": SA["annotations"], "justification": "Back to the required keys"}
    rec.call("metadata_replace_serviceaccount_metadata:dryRun", "PUT", f"{sa_url}/metadata?dryRun=true", ola, json_body=replaced,
             headers=held_sa)
    delivered(rec.call("metadata_replace_serviceaccount_metadata", "PUT", f"{sa_url}/metadata", ola, json_body=replaced,
                       headers=held_sa, key=True))
    for op, url in (("scc_grants_delete_scc_grant", f"{sa_url}/scc/anyuid"),
                    ("sa_grants_delete_grant", f"{sa_url}/grants/payments-deployer-edit"),
                    ("serviceaccounts_delete_serviceaccount", sa_url)):
        held_sa = {"If-Match": client.get(sas, headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()["items"][-1]["etag"]
                   .join('""')}
        rec.call(f"{op}:dryRun", "DELETE", f"{url}?dryRun=true", ola, headers=held_sa)
        delivered(rec.call(op, "DELETE", url, ola, headers=held_sa, key=True))

    # ---- the scan of a cluster (#252's admin operation): a dry run by default, then one request for each candidate
    kube.objects[("Namespace", "", "xyz-rnd")] = {"apiVersion": "v1", "kind": "Namespace", "metadata": {
        "name": "xyz-rnd", "uid": "uid-xyz", "resourceVersion": "7", "labels": {"cmapi.net/adopt": "true"}}, "status": {"phase": "Active"}}
    scanned = rec.call("adoption_scan:dryRun", "POST", "/api/v1/clusters/CRC/adoption:scan", opal,
                       json_body={"namespaces": ["xyz-rnd"]})
    assert scanned.status_code == 200 and scanned.json()["items"][0]["outcome"] == "planned", scanned.text
    requested = rec.call("adoption_scan", "POST", "/api/v1/clusters/CRC/adoption:scan?dryRun=false", opal, key=True,
                         json_body={"namespaces": ["xyz-rnd"], "justification": "Bring the platform's namespaces under cmapi"})
    assert requested.status_code == 202 and requested.json()["items"][0]["outcome"] == "requested", requested.text
    rec.call("adoption_scan", "POST", "/api/v1/clusters/CRC/adoption:scan?dryRun=false", opal, json_body={})  # 400 no key

    # ---- the reload of the rules: the files are the running ones; a requester may not reload
    rec.call("admin_reload", "POST", "/api/v1/admin/reload", admin)
    rec.call("admin_reload", "POST", "/api/v1/admin/reload", ola)                                              # 403

    # ---- operations (story #26, criterion 3): a tiers-rerender started, listed, read and cancelled on the built-in engine
    started = rec.call("operations_start", "POST", "/api/v1/operations", opal, key=True,
                       json_body={"template": "tiers-rerender", "parameters": {"tier": "small", "environments": ["dev"]}})
    assert started.status_code == 202, started.text
    op_url = f"/api/v1/operations/{started.json()['operationId']}"
    rec.call("operations_list_operations", "GET", "/api/v1/operations?template=tiers-rerender", opal)
    cancelled = rec.call("operations_cancel", "POST", f"{op_url}:cancel", opal)
    assert cancelled.status_code == 200, cancelled.text
    run_jobs(ctx)
    rec.call("operations_get_operation", "GET", op_url, opal)
    rec.call("operations_cancel", "POST", f"{op_url}:cancel", opal)                                     # 409 ended
    rec.call("operations_start", "POST", "/api/v1/operations", opal, key=True,
             json_body={"template": "tier-rerender", "parameters": {}})                                  # 422 unknown template

    # ---- the live reads of story #15: one cluster and its health, the RBAC, the users and groups, the sync and a drift
    from test_live_reads_15 import OCP, put, seed
    seed(kube, "crc")
    c15 = "/api/v1/clusters/CRC"
    rec.call("core_get_cluster", "GET", c15, ola)
    rec.call("core_cluster_health", "GET", f"{c15}/health", ola)
    rec.call("identity_read_get_user", "GET", f"{c15}/users/pdoe", ola)                    # 503 read-unavailable: not OpenShift
    kube.served_groups |= OCP
    ctx.registry.access("CRC", ()).sync()
    rec.call("rbac_read_list_roles", "GET", f"{c15}/namespaces/payments-dev/roles", ola)
    rec.call("rbac_read_list_rolebindings", "GET", f"{c15}/namespaces/payments-dev/rolebindings", ola)
    rec.call("rbac_read_list_clusterroles", "GET", f"{c15}/clusterroles?q=admin", ola)
    rec.call("rbac_read_list_clusterrolebindings", "GET", f"{c15}/clusterrolebindings", ola)
    rec.call("rbac_read_list_sccs", "GET", f"{c15}/sccs", ola)
    rec.call("identity_read_list_users", "GET", f"{c15}/users", ola)
    rec.call("identity_read_get_user", "GET", f"{c15}/users/pdoe", ola)
    rec.call("identity_read_user_bindings", "GET", f"{c15}/users/pdoe/bindings", ola)
    rec.call("identity_read_list_groups", "GET", f"{c15}/groups", ola)
    rec.call("identity_read_get_group", "GET", f"{c15}/groups/payments-admins", ola)
    rec.call("identity_read_get_group", "GET", f"{c15}/groups/nobody", ola)                  # 404 object-not-found
    rec.call("identity_read_group_bindings", "GET", f"{c15}/groups/payments-admins/bindings", ola)
    rec.call("sync_cluster_sync", "GET", f"{c15}/sync", ola)
    # A hand-made RoleBinding acknowledged on the object itself, as it grants now: listed in the drift with its exception,
    # whose digest is the binding's (#950, decisions 25 and 26).
    from cmapi.core.access import grants_digest
    vendor = {"roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "view"},
              "subjects": [{"kind": "User", "apiGroup": "rbac.authorization.k8s.io", "name": "vendor-1"}]}
    acknowledged = f"{grants_digest('RoleBinding', vendor, 'payments-dev')} SEC-1234: vendor support until 2027-01-31, by sec-team"
    put(kube, "RoleBinding", "vendor-support", "payments-dev",
        metadata={"annotations": {"cmapi.net/unmanaged-exception": acknowledged}}, **vendor)
    rec.call("sync_namespace_drift", "GET", f"{base}/payments-dev/drift", ola)

    # ---- sa-tokens (#24): a ServiceAccount of audit-dev that cmapi manages, issued for before CRC's token issuer is imported,
    # then with it, and one on the cluster that cmapi does not manage. The token of the answer is the fake cluster's placeholder.
    from test_sa_tokens_24 import FakeIssuer, install_issuer
    assert ("RoleBinding", "audit-dev", "cmapi-issuer") in kube.objects       # delivered with audit-dev's folder
    git.branches["main"]["clusters/CRC/namespaces/audit-dev/serviceaccounts.yaml"] = (
        "apiVersion: v1\nkind: ServiceAccount\nmetadata:\n  name: ci-deployer\n  namespace: audit-dev\n")
    git._sha("main")
    for sa in ("ci-deployer", "builder"):
        kube.objects[("ServiceAccount", "audit-dev", sa)] = {"kind": "ServiceAccount", "metadata": {"name": sa, "namespace": "audit-dev"}}
    # The namespace's list for the issuer, as the folder's next delivery writes it from serviceaccounts.yaml.
    live = kube.objects[("Namespace", "", "audit-dev")]["metadata"]
    assert live["annotations"]["cmapi.net/token-serviceaccounts"] == ""          # delivered before the ServiceAccount
    live["annotations"]["cmapi.net/token-serviceaccounts"] = "ci-deployer"
    ctx.registry.cache("CRC")._list("Namespace")
    tokens = f"{base}/audit-dev/serviceaccounts/ci-deployer/tokens"
    rec.call("sa_tokens_issue_token", "POST", tokens, ola, json_body={"expirationSeconds": 3600})            # 422 no issuer import
    install_issuer(ctx, FakeIssuer(kube))
    issued = rec.call("sa_tokens_issue_token", "POST", tokens, ola,
                      json_body={"expirationSeconds": 3600, "audiences": ["https://vault.ephico2real.com"]})
    assert issued.status_code == 200 and issued.headers["cache-control"] == "no-store", issued.text
    rec.call("sa_tokens_issue_token", "POST", f"{base}/audit-dev/serviceaccounts/builder/tokens", ola, json_body={})  # 422 not cmapi's

    # ---- the Git host's webhook (#783): off with no secret, a signature that is not the body's, and a delivery that is received
    run = json.dumps({"action": "completed", "repository": {"full_name": git.repository},
                      "workflow_run": {"event": "pull_request", "head_branch": "cmapi/CRC/req-20261201-0001",
                                       "head_repository": {"full_name": git.repository}}}).encode()
    delivery = {"X-GitHub-Delivery": "72d3162e-cc78-11e3-81ab-4c9367dc0958", "X-GitHub-Event": "workflow_run"}
    signed = {**delivery, "X-Hub-Signature-256": "sha256=" + hmac.new(b"sample-secret", run, hashlib.sha256).hexdigest()}
    rec.call("core_git_webhook", "POST", "/api/v1/webhooks/git", None, content=run, headers=signed)         # 404 off
    ctx.settings.git_webhook_secret = "sample-secret"
    rec.call("core_git_webhook", "POST", "/api/v1/webhooks/git", None, content=run,
             headers={**delivery, "X-Hub-Signature-256": "sha256=" + "0" * 64})                              # 403 not the body's
    received = rec.call("core_git_webhook", "POST", "/api/v1/webhooks/git", None, content=run, headers=signed)
    assert received.status_code == 200 and received.json()["outcome"] == "ignored", received.text

    # ---- Argo CD Notifications' webhook: off with no token mounted, a token that is not the cluster's, and a notification
    synced = json.dumps({"clusterId": "CRC", "application": "cluster-configs-crc", "revision": "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567",
                         "phase": "Succeeded", "finishedAt": "2026-12-02T10:00:00Z", "syncStatus": "Synced",
                         "healthStatus": "Healthy"}).encode()
    json_type = {"Content-Type": "application/json"}
    rec.call("core_argocd_webhook", "POST", "/api/v1/webhooks/argocd", None, content=synced, headers=json_type)   # 404 off
    tokens = tmp_path / "argocd-webhook"
    tokens.mkdir()
    (tokens / "CRC").write_text("sample-argocd-token")
    ctx.settings.argocd_webhook_tokens_dir = tokens
    rec.call("core_argocd_webhook", "POST", "/api/v1/webhooks/argocd", None, content=synced,
             headers={**json_type, "Authorization": "Bearer not-the-token"})                               # 401
    notified = rec.call("core_argocd_webhook", "POST", "/api/v1/webhooks/argocd", None, content=synced,
                        headers={**json_type, "Authorization": "Bearer sample-argocd-token"})
    assert notified.status_code == 200 and notified.json()["outcome"] in ("ignored", "queued"), notified.text

    # ---- the recommendation applied, the change it opens (#29), and another one dismissed: audit-dev judged the same way
    ctx.usage = ctx.pipeline.usage = PromUsage(metrics)
    metrics.namespaces["audit-dev"] = wasteful("audit-dev")
    ctx.registry.cache("CRC")._list("ResourceQuota")
    applied = rec.call("capacity_apply_recommendation", "POST", f"{reco_path}:apply", ola, key=True,
                       headers={"If-Match": f'"{etag_of("payments-dev")}"'},
                       json_body={"justification": "Agreed with the team"})
    assert applied.status_code == 202, applied.text
    rec.call("capacity_apply_recommendation", "POST", f"{reco_path}:apply", ola, key=True,
             headers={"If-Match": f'"{etag_of("payments-dev")}"'})                                              # 409 not open
    run_jobs(ctx)                                    # the applied change, delivered
    resweep = client.post("/api/v1/clusters/CRC/analysis/sweeps:run",
                          headers={"Authorization": f"Bearer {keys.token('opal', **OPAL)}"})
    assert resweep.status_code == 202 and "usage_sweep" in run_jobs(ctx), resweep.text
    other = client.get(f"{base}/audit-dev/analysis", headers={"Authorization": f"Bearer {keys.token('ola', **OLA)}"}).json()
    assert other["recommendation"] and other["recommendation"]["state"] == "open", other
    dismissed = rec.call("capacity_dismiss_recommendation", "POST",
                         f"{base}/audit-dev/recommendations/{other['recommendation']['id']}:dismiss", ola,
                         json_body={"reason": "Month-end batch needs the headroom",
                                    "until": (_dt.now(_tz.utc).date() + _td(days=30)).isoformat()})
    assert dismissed.status_code == 200, dismissed.text
    ctx.usage = ctx.pipeline.usage = before

    data = {"operations": dict(sorted(rec.operations.items())), "problems": dict(sorted(rec.problems.items())),
            "operationProblems": dict(sorted(rec.operation_problems.items()))}
    spec = client.get("/openapi.json").json()
    wanted = {op["operationId"] for ops in spec["paths"].values() for op in ops.values()}
    have = rec.operation_ids()
    assert wanted - have == set(), f"no sample for {sorted(wanted - have)}"
    # A refusal that a client meets must be one that the operation's documentation names.
    by_id = {op["operationId"]: op for ops in spec["paths"].values() for op in ops.values()}
    undeclared = [f"{p['operationId']}: {p['response']['body']['code']}" for p in [*rec.problems.values(), *rec.operation_problems.values()]
                  if p["response"]["body"]["code"] not in ((by_id[p["operationId"]]["responses"].get(str(p["response"]["status"])) or {})
                                                           .get("content", {}).get("application/problem+json", {}).get("examples", {}))]
    assert undeclared == [], f"an operation answered a problem that its documentation does not declare: {undeclared}"
    if os.environ.get("CMAPI_WRITE_SAMPLES") == "1":
        SAMPLES.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
    committed = json.loads(SAMPLES.read_text())
    changed = compare(committed, json.loads(json.dumps(data)))
    assert changed == [], ("the samples changed: an `exact` line is a method, a path, a status, a media type or a problem code that is not "
                           "the committed one, and a `shape` line is a key or a type. If the change is meant, run this test with "
                           "CMAPI_WRITE_SAMPLES=1, then the two steps in this file's docstring. Where: " + "; ".join(changed[:12]))
    assert "Bearer ey" not in SAMPLES.read_text(), "a token is in the samples"
