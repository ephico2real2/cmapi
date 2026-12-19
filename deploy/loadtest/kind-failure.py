"""Capture diagnostics before down.sh retires a retained kind node."""
import re
import subprocess
import sys
from pathlib import Path

import yaml


def redact(text):
    text = re.sub(r"-----BEGIN [^\n]*?-----.*?(?:-----END [^\n]*?-----|\Z)",
                  "[REDACTED]", text, flags=re.S)
    text = re.sub(r"(?i)(\bbearer\s+|\b(?:token|password|client-key-data)[=:]\s*)\S+",
                  r"\1[REDACTED]", text)
    return re.sub(r"\b(?:eyJ[\w-]+\.[\w-]+\.[\w-]+|[a-z0-9]{6}\.[a-z0-9]{16})\b",
                  "[REDACTED]", text)


def scrub_manifest(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "value" or re.search(r"token|password|private.?key|key-data|certificate.*data", key, re.I):
                value[key] = "[REDACTED]"
            else:
                value[key] = scrub_manifest(item)
    elif isinstance(value, list):
        return [scrub_manifest(item) for item in value]
    elif isinstance(value, str):
        return redact(value)
    return value


def collect(directory, node, nonce, start):
    directory.mkdir()
    errors = directory / "errors.log"

    def error(name, reason):
        with errors.open("a") as stream:
            print(name, reason, file=stream)

    def capture(name, *args, include_stderr=False):
        stderr = subprocess.STDOUT if include_stderr else subprocess.DEVNULL
        try:
            result = subprocess.run(["podman", *args], stdout=subprocess.PIPE, stderr=stderr, timeout=20)
        except subprocess.TimeoutExpired as exc:
            error(name, "timed out after 20 seconds")
            return (exc.stdout or b"").decode(errors="replace")
        except OSError as exc:
            error(name, type(exc).__name__)
            return ""
        if result.returncode:
            error(name, f"exit {result.returncode}")
        # Preserve partial output even if the command failed.
        return result.stdout.decode(errors="replace")

    def save(name, *args, include_stderr=False):
        output = redact(capture(name, *args, include_stderr=include_stderr))
        (directory / name).write_text(output)
        return output

    save("kernel.log", "machine", "ssh", "sudo", "journalctl", "-k", "--since", "@" + start, "--no-pager")
    identity = capture("node identity", "inspect", "--type", "container", "--format",
                       "{{.Id}} {{range .Mounts}}{{.Destination}} {{end}}", node).split()
    if not identity or not re.fullmatch("[a-f0-9]{64}", identity[0]) or (
        "/run/cmapi-load-owner-" + nonce not in identity[1:]
    ):
        error("node identity", "no matching creation receipt")
        return
    execute = ("exec", identity[0])
    save("crictl-ps.log", *execute, "crictl", "ps", "-a")
    for component in ("kube-apiserver", "etcd"):
        ids = save(component + ".ids", *execute, "crictl", "ps", "-a", "--name", component, "-q")
        for cid in ids.split():
            if re.fullmatch("[0-9a-f]+", cid):
                save(f"{component}-{cid}.log", *execute, "crictl", "logs", cid, include_stderr=True)
    for unit in ("kubelet", "containerd"):
        save(unit + ".log", *execute, "journalctl", "-u", unit, "--no-pager")
    save("loadavg", *execute, "cat", "/proc/loadavg")
    save("free", *execute, "free", "-m")
    save("df", *execute, "df", "-h", "/var")

    (directory / "manifests").mkdir()
    for component in ("kube-apiserver", "etcd", "kube-controller-manager", "kube-scheduler"):
        name = f"manifests/{component}.yaml"
        raw = capture(name, *execute, "cat", "/etc/kubernetes/" + name)
        try:
            manifest = yaml.safe_load(raw)
            if not isinstance(manifest, dict) or manifest.get("kind") != "Pod":
                raise ValueError()
            (directory / name).write_text(yaml.safe_dump(scrub_manifest(manifest), sort_keys=False))
        except (ValueError, yaml.YAMLError):
            error(name, "invalid pod manifest")


if __name__ == "__main__":
    collect(Path(sys.argv[1]), *sys.argv[2:])
