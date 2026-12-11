"""First-run checks and template requests, from inside kind."""
import json
import sys
import time
import uuid
from pathlib import Path

import httpx
import yaml


def request(path, user="operator", body=None):
    headers = {"Authorization": "Bearer " + (Path("/users") / user).read_text(),
               "Idempotency-Key": str(uuid.uuid4())}
    response = httpx.request("GET" if body is None else "POST",
                             "http://cmapi-portal:8080/api/v1" + path,
                             headers=headers, json=body, timeout=60, trust_env=False)
    response.raise_for_status()
    return response.json()


def wait(read, expected):
    for _ in range(90):
        try:
            value = read()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (502, 503, 504):
                raise
            value = exc.response.status_code
        if value == expected:
            return
        time.sleep(3)
    raise RuntimeError(f"expected {expected}, last read {value}")


def status(rid):
    return request(f"/requests/{rid}")["status"]


def create(name, tier, initial):
    body = {"namespace": name, "tier": tier, "justification": "Load test template on kind",
            "labels": {"cmapi.net/team": "lt-template"},
            "annotations": {"cmapi.net/team-dl": "lt-template@ephico2real.com"}}
    path = "/clusters/KIND/namespaces"
    response = request(path, "requester", body)
    if response["status"] != initial:
        raise RuntimeError(f"{name}: expected {initial}, got {response['status']}")
    return response["requestId"]


def templates():
    def watches_ready():
        health = request("/clusters/KIND/health")
        return (health["status"] == "connected" and bool(health["watches"])
                and all(watch["state"] == "ok" for watch in health["watches"]))

    wait(watches_ready, True)
    auto = create("lt-auto-dev", "small", "approved")
    wait(lambda: status(auto), "synced")
    people = create("lt-people-dev", "large", "pending_approval")
    request(f"/requests/{people}:approve", "approver", {})
    wait(lambda: status(people), "sync_failed")
    if "the cluster refused the apply" not in json.dumps(request(f"/requests/{people}/events")):
        raise RuntimeError("apply failed without evidence of the test admission policy")
    print(auto, people)


def git_client(**kwargs):
    return httpx.Client(base_url="https://gitea.cmapi.svc:3000/api/v1", verify="/code/ca.crt",
                        trust_env=False, **kwargs)


def token_client():
    return git_client(headers={"Authorization": "token " + sys.stdin.read().strip()})


def create_repo():
    password = sys.stdin.read().rstrip("\r\n")
    if not password:
        raise RuntimeError("missing generated Gitea bot password")
    with git_client(auth=("cmapi-bot", password)) as git:
        git.post("/user/repos", json={"name": "config", "auto_init": True, "private": True,
                                      "default_branch": "main"}).raise_for_status()


def git_setup():
    from cmapi.jobs.pr_checks import REQUIRED_CONTEXTS
    with token_client() as git:
        files = [{"operation": "create", "path": f"clusters/{cluster}/namespaces/.keep", "content": ""}
                 for cluster in ("KIND", "SEED")]
        git.post("/repos/cmapi-bot/config/contents", json={"branch": "main", "message": "Load-test clusters",
                                                          "files": files}).raise_for_status()
        git.post("/repos/cmapi-bot/config/branch_protections", json={
            "branch_name": "main", "rule_name": "main", "enable_push": False,
            "enable_status_check": True, "status_check_contexts": list(REQUIRED_CONTEXTS),
            "enable_merge_whitelist": True, "merge_whitelist_usernames": ["cmapi-bot"]}).raise_for_status()


def baseline():
    clusters = {i["clusterId"]: i["status"] for i in request("/clusters")["items"]}
    if clusters != {"KIND": "connected", "SEED": "connected"}:
        raise RuntimeError(f"cluster imports: {clusters}")
    wait(lambda: request("/quotas?clusterId=SEED&limit=1")["page"]["total"], 5000)
    rows = request("/admin/kpi")["kpis"]
    fresh = next(r for r in rows if r["id"] == "capacity-freshness")
    assert (fresh["value"], fresh["samples"]) == (0.5, 2), fresh
    print("Both clusters connected; capacity freshness 1/2")


def prometheus(pod):
    base = "http://prometheus.openshift-user-workload-monitoring.svc:9090/api/v1"
    def query(expr):
        response = httpx.get(base + "/query", params={"query": expr}, timeout=10)
        response.raise_for_status()
        return response.json()["data"]["result"]

    for expr in ('up{namespace="cmapi",job="cmapi-api"}', 'up{namespace="cmapi",job="cmapi-worker"}',
                 'up{job="kubelet"}'):
        wait(lambda: [r["value"][1] for r in query(expr)], ["1"])
    response = httpx.get(base + "/rules", timeout=10)
    response.raise_for_status()
    manifest, = (doc for doc in yaml.safe_load_all(sys.stdin) if doc and doc["kind"] == "PrometheusRule")
    expected = sorted((group["name"], rule["alert"])
                      for group in manifest["spec"]["groups"] for rule in group["rules"])
    observed = sorted((group["name"], rule["name"], rule["type"], rule["health"])
                      for group in response.json()["data"]["groups"] for rule in group["rules"])
    if not expected or observed != [(group, name, "alerting", "ok") for group, name in expected]:
        raise RuntimeError(f"Unexpected Prometheus rule inventory or health: {observed!r}")
    for metric in ("periods", "throttled_periods"):
        row, = query(f'container_cpu_cfs_{metric}_total{{pod="{pod}",namespace="cmapi",container="api"}}')
        print(int(float(row["value"][1])))


if __name__ == "__main__":
    action, *args = sys.argv[1:]
    if action == "git":
        git_setup()
    elif action == "create-repo":
        create_repo()
    elif action == "templates":
        templates()
    elif action == "retry":
        rid, = args
        request(f"/requests/{rid}:retry", "operator", {})
        wait(lambda: status(rid), "synced")
        request("/clusters/KIND/capacity/snapshots:run", "operator", {})
    elif action == "connected":
        wait(lambda: request("/clusters/SEED")["status"], "connected")
    elif action == "baseline":
        baseline()
    elif action == "prometheus":
        prometheus(*args)
    else:
        sys.exit("unknown driver action")
