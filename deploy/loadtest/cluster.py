"""Host-side access to the receipted kind stack. All Kubernetes calls use PR 2's guarded client."""

import base64
import hashlib
import json
import math
import os
import re
import selectors
import subprocess
import tempfile
import time
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, HTTPRedirectHandler, Request, build_opener

from checks import PROBES

HERE = Path(__file__).resolve().parent
MONITOR = "openshift-user-workload-monitoring"
LOAD_NS = "cmapi-load"
K6 = "docker.io/grafana/k6:2.4.0@sha256:d41bb79cd8de5a7ad619b53570e3712633e8bff0937010a5c6c57a4747e7a276"


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def command(*args, data=None, timeout=180):
    return subprocess.run(
        args, input=data, text=True, stdout=subprocess.PIPE, check=True, timeout=timeout
    ).stdout.strip()


def k(*args, **kwargs):
    return command(HERE / "kubectl.sh", *args, **kwargs)


def cm(*args, **kwargs):
    return k("-n", "cmapi", *args, **kwargs)


def guard(state):
    os.environ.update(LOADTEST_STATE=str(state), LOADTEST_KUBECONFIG=str(state / "kubeconfig"))
    command("bash", "-c", 'source "$1/state.sh"; owned', "_", str(HERE))
    running = command("podman", "ps", "--format", "{{.Names}}").splitlines()
    if "cmapi-test-control-plane" in running:
        raise RuntimeError("Pause cmapi-test before running (#92 decision 53)")


@contextmanager
def forward(ns, target, port):
    with subprocess.Popen(
        [HERE / "kubectl.sh", "-n", ns, "port-forward", "--address=127.0.0.1", target, ":" + str(port)],
        stdout=subprocess.PIPE,
        text=True,
    ) as proc:
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout, selectors.EVENT_READ)
                if not sel.select(40):
                    raise RuntimeError("port-forward timed out")
                match = re.match(r"Forwarding from 127\.0\.0\.1:(\d+)", proc.stdout.readline())
            if not match:
                raise RuntimeError(f"Cannot forward {target}")
            # kubectl logs every accepted connection. Drain it so it cannot block.
            threading.Thread(target=discard, args=(proc.stdout,), daemon=True).start()
            yield "http://127.0.0.1:" + match[1]
        finally:
            proc.terminate()


def discard(stream):
    for _ in stream:
        pass


class Client:
    def __init__(self, portal, prom):
        self.portal, self.prom = portal, prom
        self.http = build_opener(ProxyHandler({}), LocalOnly())
        secret = json.loads(cm("get", "secret", "load-users", "-o", "json"))["data"]
        self.tokens = {
            u: base64.b64decode(secret[u]).decode() for u in ("requester", "approver", "operator", "admin")
        }

    def api(self, path, body=None, user="operator", *, base=None):
        headers = {"Authorization": "Bearer " + self.tokens[user]}
        data = None
        if body is not None:
            headers.update({"Content-Type": "application/json", "Idempotency-Key": str(uuid.uuid4())})
            data = json.dumps(body).encode()
        req = Request((base or self.portal) + "/api/v1" + path, data=data, headers=headers)
        with self.http.open(req, timeout=75) as response:
            return json.load(response)

    def query(self, expr, at=None):
        params = {"query": expr}
        if at is not None:
            params["time"] = at
        with self.http.open(self.prom + "/api/v1/query?" + urlencode(params), timeout=20) as response:
            result = json.load(response)
        if result["status"] != "success":
            raise RuntimeError(f"Prometheus query failed: {expr}")
        return result["data"]["result"]

    def scalar(self, expr, at=None):
        rows = self.query(expr, at)
        if not rows:
            return None
        (row,) = rows
        value = float(row["value"][1])
        return value if math.isfinite(value) else None


def until(read, predicate, seconds, description, delay=5):
    end = time.monotonic() + seconds
    while True:
        value = read()
        if predicate(value):
            return value
        if time.monotonic() >= end:
            raise RuntimeError(f"Timed out waiting for {description}")
        time.sleep(delay)


def record_k6_failure(path, exc, *, cancelling=False):
    evidence = {"exception": f"{type(exc).__name__}: {exc}", "runnerRequestedPodDeletion": cancelling}
    queries = {
        "containerStatuses": ("get", "pod/load-k6", "-o", "jsonpath={.status.containerStatuses}"),
        "events": ("get", "events", "--field-selector", "involvedObject.kind=Pod,involvedObject.name=load-k6",
                   "-o", "json"),
        # k6 runs under exec. Its OOM death can leave PID 1 (sleep) running.
        "memoryEvents": ("exec", "load-k6", "--", "cat", "/sys/fs/cgroup/memory.events"),
    }
    for key, args in queries.items():
        try:
            value = k("-n", LOAD_NS, *args, timeout=15)
            evidence[key] = value if key == "memoryEvents" else json.loads(value)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            evidence[key + "Error"] = str(error)
    states = [c.get(field, {}).get("terminated", {}) for c in evidence.get("containerStatuses", [])
              if c["name"] == "k6" for field in ("lastState", "state")]
    if isinstance(exc, subprocess.CalledProcessError):
        evidence["returncode"] = exc.returncode
    if isinstance(exc, subprocess.TimeoutExpired):
        cause = "host subprocess timeout"
    elif isinstance(exc, subprocess.CalledProcessError) and exc.returncode < 0:
        cause = f"local subprocess signal {-exc.returncode}"
    elif any(t.get("reason") == "OOMKilled" for t in states) or re.search(
        r"^oom_kill [1-9]", evidence.get("memoryEvents", ""), re.M
    ):
        cause = "container OOM kill observed"
    elif isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 137:
        cause = "exit 137, source of SIGKILL undetermined"
    elif cancelling:
        cause = "runner initiating pod cleanup"
    else:
        cause = "undetermined"
    evidence["finding"] = cause
    path.write_text(json.dumps(evidence, indent=2) + "\n")


def generator_pod():
    name = "load-k6"
    return dict(
        apiVersion="v1",
        kind="Pod",
        metadata={"name": name},
        spec={
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "containers": [
                {
                    "name": "k6",
                    "image": K6,
                    "command": ["sleep", "14400"],
                    # Largest stream: 28/s * 2280s * an estimated 16 points * 512 B
                    # = 499 MiB before gzip. Allow 1 GiB disk, plus 1 GiB for k6.
                    "resources": {"requests": {"cpu": "1", "memory": "512Mi"},
                                  "limits": {"cpu": "2", "memory": "2Gi"}},
                    "volumeMounts": [
                        {"name": n, "mountPath": "/" + n, "readOnly": True} for n in ("code", "users")
                    ] + [{"name": "samples", "mountPath": "/samples"}],
                }
            ],
            "volumes": [
                {"name": "samples", "emptyDir": {"sizeLimit": "1Gi"}},
                {"name": "code", "configMap": {"name": name}},
                {
                    "name": "users",
                    "secret": {"secretName": "load-users"},
                },
            ],
        },
    )


@contextmanager
def generator(directory):
    spec = generator_pod()
    name = spec["metadata"]["name"]
    keys = [f"{role}-{i}" for role in ("viewer", "requester") for i in range(20)]
    k("create", "namespace", LOAD_NS)
    try:
        k("label", "namespace", LOAD_NS, "policy-group.network.openshift.io/ingress=")
        source = json.loads(cm("get", "secret", "load-users", "-o", "json"))["data"]
        users = dict(
            apiVersion="v1",
            kind="Secret",
            metadata={"name": "load-users"},
            data={key: source[key] for key in keys},
        )
        k("-n", LOAD_NS, "create", "-f", "-", data=json.dumps(users))
        k(
            "-n",
            LOAD_NS,
            "create",
            "configmap",
            name,
            "--from-file=" + str(HERE / "reads.js"),
            "--from-file=" + str(HERE / "burst.js"),
        )
        k("-n", LOAD_NS, "create", "-f", "-", data=json.dumps(spec))
        k("-n", LOAD_NS, "wait", "--for=condition=Ready", "pod/" + name, "--timeout=180s", timeout=190)
        yield
    except BaseException as exc:
        if not (directory / "k6-before-cleanup.json").exists():
            record_k6_failure(directory / "k6-before-cleanup.json", exc)
        raise
    finally:
        k("delete", "namespace", LOAD_NS, "--wait=false")


def load(script, output, duration="2m", rate=6):
    try:
        run_load(script, output, duration, rate)
    except (OSError, subprocess.SubprocessError) as exc:
        record_k6_failure(output.parent / "k6-load-failure.json", exc)
        raise


def run_load(script, output, duration, rate):
    dest = "/samples/" + output.name
    k(
        "-n",
        LOAD_NS,
        "exec",
        "load-k6",
        "--",
        "k6",
        "run",
        "--quiet",
        "--out",
        "json=" + dest,
        "-e",
        "DURATION=" + duration,
        "-e",
        "PLAN_RATE=" + str(rate),
        "/code/" + script,
        timeout=3000,
    )
    with output.open("wb") as sink:
        subprocess.run(
            [HERE / "kubectl.sh", "-n", LOAD_NS, "exec", "load-k6", "--", "cat", dest],
            stdout=sink,
            check=True,
            timeout=240,
        )
    k("-n", LOAD_NS, "exec", "load-k6", "--", "rm", dest)


@contextmanager
def probe_sampler(path, node, pods, report):
    stop = threading.Event()
    lock = threading.Lock()

    def measure(pod, ip, route, port, timeout):
        host = f"[{ip}]" if ":" in ip else ip
        result = subprocess.run(
            ["podman", "exec", node, "sh", "-c", 'date +%s.%N && cat /proc/loadavg && exec "$@"', "sh",
             "curl", "-s", "-o", "/dev/null", "-w", "%{http_code} %{time_total} %{size_download}",
             "--noproxy", "*", "--max-time", str(timeout), f"http://{host}:{port}{route}"],
            capture_output=True, text=True, timeout=timeout + 5,
        )
        # curl emits write-out fields even on connection refusal and timeout.
        lines = result.stdout.splitlines()
        if len(lines) != 3:
            raise ValueError(f"Expected node timestamp, loadavg and curl metrics (rc {result.returncode})")
        stamp, loadavg, metrics = lines
        started = datetime.fromtimestamp(float(stamp), timezone.utc).isoformat()
        code, seconds, size = metrics.split()
        return dict(time=started, clock="node", pod=pod, path=route, node_load1=float(loadavg.split()[0]),
                    size_download=int(size), http_code=int(code), time_total=float(seconds), curl_rc=result.returncode)

    def sample(stream, pod, ip, route, port, timeout):
        try:
            row = measure(pod, ip, route, port, timeout)
        except Exception as exc:
            detail = f"exec timed out after {exc.timeout}s" if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
            row = dict(time=datetime.now(timezone.utc).isoformat(), clock="runner", pod=pod, path=route,
                       node_load1=None, http_code=0, curl_rc=None, time_total=None, size_download=None,
                       error=f"{type(exc).__name__}: {detail}"[:200])
        with lock:
            stream.write(json.dumps(row) + "\n")
            stream.flush()

    def collect():
        with path.open("w") as stream, ThreadPoolExecutor(max_workers=24 * max(1, len(pods))) as workers:
            pending = []
            tick = time.monotonic()
            while not stop.is_set():
                for pod, ip in pods.items():
                    for route, (port, timeout) in PROBES.items():
                        pending.append(workers.submit(sample, stream, pod, ip, route, port, timeout))
                for task in pending.copy():
                    if task.done():
                        task.result()
                        pending.remove(task)
                tick = max(tick + 1, time.monotonic())
                stop.wait(tick - time.monotonic())
            for task in pending:
                task.result()

    run_error = None
    try:
        with ThreadPoolExecutor(max_workers=1) as scheduler:
            job = scheduler.submit(collect)
            try:
                yield
            except BaseException as exc:
                run_error = exc
                raise
            finally:
                stop.set()
                job.result()
    except Exception as exc:
        if exc is not run_error:
            report.setdefault("probes", {})["samplerError"] = f"{type(exc).__name__}: {exc}"
            if run_error is not None:
                raise run_error from None
        raise


def pod_states():
    pods = json.loads(k("get", "pods", "-A", "-o", "json"))["items"]
    return {
        (p["metadata"]["namespace"], p["metadata"]["name"]): [
            p["metadata"]["uid"],
            sum(c["restartCount"] for c in p["status"]["containerStatuses"]),
        ]
        for p in pods
        if p["status"]["phase"] == "Running" and p["metadata"]["namespace"] in ("cmapi", LOAD_NS, MONITOR)
    }


def patch_template(component, spec):
    cm(
        "patch",
        "deploy/cmapi-" + component,
        "--type=strategic",
        "-p",
        json.dumps({"spec": {"template": {"spec": spec}}}),
    )
    cm("rollout", "status", "deploy/cmapi-" + component, "--timeout=4m", timeout=250)


@contextmanager
def mutant_mount(mutant):
    name = "load-mutant"
    path = cm(
        "exec",
        "deploy/cmapi-api",
        "-c",
        "api",
        "--",
        "python3",
        "-c",
        "import cmapi.core.kpi as k; print(k.__file__)",
    )
    original = cm("exec", "deploy/cmapi-api", "-c", "api", "--", "cat", path) + "\n"
    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "kpi.py"
        module.write_text(original)
        command(
            "patch",
            "-F",
            "0",
            "--batch",
            "--forward",
            str(module),
            str(HERE / "mutants" / (mutant + ".diff")),
        )
        patched = module.read_text().strip()
        cm("create", "configmap", name, "--from-file=" + str(module))
    from contextlib import ExitStack

    with ExitStack() as cleanup:
        cleanup.callback(cm, "delete", "configmap", name)
        for component in ("api", "worker"):
            spec = {
                "volumes": [{"name": name, "configMap": {"name": name}}],
                "containers": [
                    {
                        "name": component,
                        "volumeMounts": [
                            {"name": name, "mountPath": path, "subPath": "kpi.py", "readOnly": True}
                        ],
                    }
                ],
            }
            cleanup.callback(
                patch_template,
                component,
                {
                    "volumes": [{"name": name, "$patch": "delete"}],
                    "containers": [
                        {"name": component, "volumeMounts": [{"mountPath": path, "$patch": "delete"}]}
                    ],
                },
            )
            patch_template(component, spec)
            if cm("exec", "deploy/cmapi-" + component, "-c", component, "--", "cat", path) != patched:
                raise RuntimeError("mutant mount did not replace kpi.py")
        yield dict(
            module=path,
            originalSha256=hashlib.sha256(original.encode()).hexdigest(),
            mountedSha256=hashlib.sha256((patched + "\n").encode()).hexdigest(),
            components=["api", "worker"],
        )
