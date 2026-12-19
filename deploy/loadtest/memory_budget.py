"""Check the rendered Pods for the design machine before starting load."""

import json
import re
import sys

import yaml

from cluster import HERE, command, generator_pod, probe_pod

# kpi6 first global OOM, RSS in MiB (4 KiB pages): apiserver 320, etcd 49,
# kubelet 67, containerd 51 (+100 in shims), CNPG manager 16, CoreDNS 27,
# kindnet 8. Mem-Info also shows 479 MiB slab, 124 MiB page tables and
# 55 MiB kernel stacks. Round up for VM services, Podman and file cache.
NODE_RESERVE_MIB = 2048


def pod_limit(name, spec):
    def memory(container):
        resources = container.get("resources", {})
        limit = resources.get("limits", {}).get("memory")
        if not limit:
            raise ValueError(f"{name}/{container['name']} missing memory limit")
        requests = resources.get("requests", {})
        if not requests.get("memory") or not requests.get("cpu"):
            raise ValueError(f"{name}/{container['name']} missing CPU or memory request")
        # Load manifests use whole binary quantities or bytes.
        match = re.fullmatch(r"(\d+)(Ki|Mi|Gi)?", str(limit))
        if not match or int(match[1]) == 0:
            raise ValueError(f"{name}/{container['name']} invalid memory budget quantity {limit}")
        return int(match[1]) * {None: 1, "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3}[match[2]]

    running = sum(memory(c) for c in spec["containers"])
    # The chart's migrate init containers finish before the app starts.
    return max([running] + [memory(c) for c in spec.get("initContainers", [])])


def stack_limits():
    root = HERE.parents[1]
    # Only the image digests and CA differ per install. Neither affects resources.
    digest = "sha256:" + "0" * 64
    chart = command(root / "deploy/kind-import/helm.sh", "template", "cmapi", root / "deploy/helm/cmapi",
                    "-n", "cmapi", "-f", root / "helm/values/loadtest.yaml",
                    "--set-string", "cmapi.digest=" + digest, "--set-string", "cmapi_portal.digest=" + digest)
    docs = list(yaml.safe_load_all(chart))
    for filename in ("services.yaml", "monitor.yaml", "seed-job.yaml"):
        docs.extend(yaml.safe_load_all((HERE / filename).read_text()))
    docs.extend((generator_pod(), probe_pod("node", "image", {})))
    total = 0
    for obj in filter(None, docs):
        kind, name = obj["kind"], obj["metadata"]["name"]
        spec = obj.get("spec", {})
        if kind == "Cluster":  # CNPG renders one postgres container per instance.
            pod = {"containers": [{"name": "postgres", "resources": spec["resources"]}]}
            total += spec["instances"] * pod_limit(name, pod)
        elif kind == "Pod":
            total += pod_limit(name, spec)
        elif "template" in spec and "containers" in spec["template"].get("spec", {}):
            # The load-seed Job counts once. run.py clones it as the pod load-fixture, but up.sh has waited for the Job
            # to complete by then, so the two never hold memory at the same time.
            copies = spec.get("replicas", spec.get("parallelism", 1))
            total += copies * pod_limit(name, spec["template"]["spec"])
    return total / 1024**2


def check_machine(machine):
    limits = stack_limits()
    total = limits + NODE_RESERVE_MIB
    capacity = machine["Memory"]
    print(f"Stack limits {limits:g} MiB + node reserve {NODE_RESERVE_MIB} MiB = {total:g} MiB"
          f" (machine {machine['CPUs']} CPUs, {capacity} MiB)", flush=True)
    if total > capacity:
        raise ValueError("load stack plus reserve exceeds machine memory")
    # 8 GiB fits limits plus reserve. Keep 4 CPUs for comparison with kpi1 to kpi4.
    if (machine["CPUs"], capacity) != (4, 8192):
        raise ValueError("expected the design machine: 4 CPUs and 8192 MiB")


if __name__ == "__main__":
    machine = json.loads(command("podman", "machine", "inspect", "--format", "{{json .Resources}}"))
    try:
        check_machine(machine)
    except ValueError as exc:
        sys.exit(str(exc))
