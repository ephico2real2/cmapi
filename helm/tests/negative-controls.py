#!/usr/bin/env python3
"""The charts' tests can fail: each check of compare-plain.py and of kind-lib.sh that a drifted chart or a failed step must trip,
given exactly that and shown to trip. No helm, no cluster: compare-plain.py's renders and kind-lib.sh's kind, kubectl and HTTP
calls are replaced by fixed answers.

usage: negative-controls.py. Needs PyYAML and bash. Exit 1 on any failure.
"""
import contextlib
import copy
import importlib.util
import io
import pathlib
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
_spec = importlib.util.spec_from_file_location("compare_plain", HERE / "compare-plain.py")
parity = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(parity)

CHART = "cmapi-database"
PLAIN = [
    {"apiVersion": "postgresql.cnpg.io/v1", "kind": "Cluster", "metadata": {"name": "cmapi-db", "namespace": "cmapi",
                                                                        "annotations": {"argocd.argoproj.io/sync-wave": "-10"}},
     "spec": {"instances": 1}},
    {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "sample", "namespace": "cmapi", "annotations": {"a": "b"}}},
]


def rendered() -> list[dict]:
    """PLAIN as its chart must render it: Helm's three labels on each object, resource-policy keep on the Cluster."""
    objects = copy.deepcopy(PLAIN)
    version = yaml.safe_load((ROOT / "helm" / CHART / "Chart.yaml").read_text())["version"]
    labels = dict(zip(parity.HELM_LABELS, (f"{CHART}-{version}", "Helm", CHART)))
    for o in objects:
        o["metadata"]["labels"] = dict(labels)
    objects[0]["metadata"]["annotations"]["helm.sh/resource-policy"] = "keep"
    return objects


class Parity(unittest.TestCase):
    def failures(self, change=lambda objects: None) -> list[str]:
        objects = rendered()
        change(objects)
        parity.failures.clear()
        with patch.object(parity, "plain", return_value=copy.deepcopy(PLAIN)), patch.object(parity, "CHARTS", (CHART,)), \
             patch.object(parity, "template", return_value=objects), patch("builtins.print"):
            parity.compare("kind")
        return list(parity.failures)

    def test_the_chart_as_designed_passes(self):
        self.assertEqual(self.failures(), [])

    def test_an_object_declared_twice_fails(self):
        self.assertTrue(self.failures(lambda objects: objects.append(copy.deepcopy(objects[1]))))

    def test_a_database_that_uninstall_would_delete_fails(self):
        self.assertTrue(self.failures(lambda objects: objects[0]["metadata"]["annotations"].pop("helm.sh/resource-policy")))

    def test_keep_on_any_other_object_fails(self):
        self.assertTrue(self.failures(lambda objects: objects[1]["metadata"]["annotations"].update({"helm.sh/resource-policy": "keep"})))

    def test_a_missing_helm_label_fails(self):
        self.assertTrue(self.failures(lambda objects: objects[1]["metadata"]["labels"].pop("helm.sh/chart")))

    def test_a_helm_label_of_another_release_fails(self):
        self.assertTrue(self.failures(lambda objects: objects[1]["metadata"]["labels"].update({"app.kubernetes.io/instance": "other"})))

    def test_a_new_folder_of_an_environment_is_compared(self):
        def render(*cmd: str) -> str:
            out = pathlib.Path(cmd[-1])
            for folder in ("components/cmapi", "environment", "environment/extra", "environment/realm"):
                (out / folder).mkdir(parents=True)
                (out / folder / "10.yaml").write_text(f"kind: ConfigMap\nmetadata: {{name: {folder.replace('/', '-')}}}\n")
            return ""
        with patch.object(parity, "run", side_effect=render):
            names = sorted(o["metadata"]["name"] for o in parity.plain("crc"))
        self.assertEqual(names, ["components-cmapi", "environment", "environment-extra"])

    def test_refused_reads_what_helm_said_not_the_command(self):
        failed = subprocess.CompletedProcess([], 1, stdout="", stderr="Error: something else")
        with patch.object(parity.subprocess, "run", return_value=failed):
            self.assertFalse(parity.refused("cmapi-database", "--set", "database.imageName=x", says="imageName"))
            self.assertTrue(parity.refused("cmapi-database", "--set", "database.imageName=x", says="something else"))


class KindLib(unittest.TestCase):
    def bash(self, body: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "-c", '. "$1"\n' + body, "kind-lib", str(HERE / "kind-lib.sh"), *args],
                              capture_output=True, text=True, timeout=60)

    def test_a_create_that_fails_deletes_no_cluster(self):
        with tempfile.TemporaryDirectory() as tmp:
            deleted = pathlib.Path(tmp) / "deleted"
            done = self.bash('deleted=$2\nkind() { case "$1" in get) return 0;; create) return 1;; delete) touch "$deleted";; esac; }\nkind_up',
                             str(deleted))
            self.assertNotEqual(done.returncode, 0)
            self.assertFalse(deleted.exists(), "the run deleted a cluster it did not create")

    def test_a_cluster_the_run_created_is_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            deleted = pathlib.Path(tmp) / "deleted"
            # The create succeeds, then the next step (the kubeconfig's context) fails: the cluster is the run's, and goes.
            done = self.bash('deleted=$2\nkind() { case "$1" in get|create) return 0;; delete) touch "$deleted";; esac; }\n'
                             'kubectl() { echo other; }\nkind_up', str(deleted))
            self.assertNotEqual(done.returncode, 0)
            self.assertTrue(deleted.exists(), done.stdout + done.stderr)

    # The stubs of a kind node for kind_up with CMAPI_KIND_IMAGE_DIR. $2 is the provider (empty: none named), $3 how many
    # times the CRI does not know a new name yet. Every command run in the node is written to $T/node; each sleep, and each
    # answer of the CRI that does not know the name, numbered, to stderr.
    ARCHIVES = """
            NAME=cmapi-restore
            CMAPI_KIND_IMAGE_DIR="$T/download dir"
            if [ -n "$2" ]; then KIND_EXPERIMENTAL_PROVIDER=$2; else unset KIND_EXPERIMENTAL_PROVIDER; fi
            unknown=$3
            repo=ghcr.io/ephico2real2
            IMAGE=$repo/cmapi:pr-abc
            PORTAL_IMAGE=$repo/cmapi-portal:pr-abc
            a=sha256:$(printf 'a%.0s' {1..64})
            b=sha256:$(printf 'b%.0s' {1..64})
            kind() {
                if [ "$1" = load ]; then
                    [[ $2 == image-archive && $4 == --name && $5 == "$NAME" ]] || return 1
                    echo "$3" >>"$T/loaded"
                fi
            }
            k() { echo "kind-$NAME"; }
            fetch() { :; }
            sleep() { echo "slept $*" >&2; }
            node() {
                [[ $1 == exec && $2 == "$NAME-control-plane" ]] || return 1
                shift 2
                echo "$*" >>"$T/node"
                case "$*" in
                    'ctr -n k8s.io images ls') printf 'REF TYPE DIGEST SIZE PLATFORMS LABELS\n'
                        printf '%s application/vnd.oci.image.manifest.v1+json %s 100.0 MiB linux/amd64 -\n' "$repo/cmapi:pr-abc" "$a" "$repo/cmapi-portal:pr-abc" "$b";;
                    "ctr -n k8s.io images tag --force $repo/cmapi:pr-abc $repo/cmapi@$a") ;;
                    "ctr -n k8s.io images tag --force $repo/cmapi-portal:pr-abc $repo/cmapi-portal@$b") ;;
                    "crictl inspecti $repo/cmapi@$a"|"crictl inspecti $repo/cmapi-portal@$b")
                        # Known only once its name was tagged, and after $unknown answers of "no such image".
                        n=$(grep -cxF "$*" "$T/node")
                        if grep -qxF "ctr -n k8s.io images tag --force ${3%@*}:pr-abc $3" "$T/node" && [ "$n" -gt "$unknown" ]; then return 0; fi
                        echo "no such image \\"$3\\" (answer $n)" >&2; return 1;;
                    *) return 1;;
                esac
            }
            docker() { [ "${KIND_EXPERIMENTAL_PROVIDER:-docker}" = docker ] && node "$@"; }
            podman() { [ "${KIND_EXPERIMENTAL_PROVIDER:-docker}" = podman ] && node "$@"; }
    """

    def test_kind_up_uses_the_archived_images_by_their_local_digests(self):
        for provider in ("", "docker", "podman"):
            with self.subTest(provider=provider):
                done = self.bash(self.ARCHIVES + """
            kind_up
            [[ $IMAGE == "$repo/cmapi@$a" && $PORTAL_IMAGE == "$repo/cmapi-portal@$b" ]]
            [[ $(cat "$T/loaded") == "$(printf '%s/%s.tar\n' "$CMAPI_KIND_IMAGE_DIR" cmapi "$CMAPI_KIND_IMAGE_DIR" cmapi-portal)" ]]
            # Each digest name is tagged in the node, then asked of the CRI: without both, the kubelet would pull it from GHCR.
            for ref in "cmapi:pr-abc $repo/cmapi@$a" "cmapi-portal:pr-abc $repo/cmapi-portal@$b"; do
                grep -qxF "ctr -n k8s.io images tag --force $repo/${ref% *} ${ref#* }" "$T/node"
                grep -qxF "crictl inspecti ${ref#* }" "$T/node"
            done
                """, provider, "0")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_kind_up_waits_for_the_cri_to_learn_the_digest_name(self):
        done = self.bash(self.ARCHIVES + 'kind_up\n[[ $IMAGE == "$repo/cmapi@$a" && $PORTAL_IMAGE == "$repo/cmapi-portal@$b" ]]', "docker", "2")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # Two answers of "no such image" for each of the two names, and a pause of 1 s after each.
        self.assertEqual(done.stderr.count("slept 1\n"), 4, done.stderr)

    def test_kind_up_stops_when_the_cri_never_resolves_the_digest_name(self):
        done = self.bash(self.ARCHIVES + 'kind_up', "docker", "99")
        self.assertNotEqual(done.returncode, 0)
        ref = "ghcr.io/ephico2real2/cmapi@sha256:" + "a" * 64
        # Ten tries, 1 s apart, and the error names the reference with crictl's own last answer.
        self.assertIn(f'does not resolve {ref} after 10 tries: no such image "{ref}" (answer 10)', done.stderr)
        self.assertEqual(done.stderr.count("slept 1\n"), 10, done.stderr)

    def answers(self, status: str) -> int:
        return self.bash('status=$2\nsleep() { :; }\n'
                         'http_get() { if [ "$2" = cmapi-api ]; then echo 200; else printf \'%s\\n\' \'{"commit":"abc"}\' "$status"; fi; }\n'
                         'api_answers cmapi abc', status).returncode

    def test_the_front_door_must_answer_200_with_the_commit(self):
        self.assertEqual(self.answers("200"), 0)
        self.assertNotEqual(self.answers("503"), 0)


class PublishedImages(unittest.TestCase):
    """ghcr-images.py hands kind each repository's own resolved digest (#926). ci-guard.py checks how charts calls it, not what
    it prints; the charts refuse a tag only at install, minutes into the job, and accept the two digests swapped, which no
    registry holds under those names."""

    def test_push_selects_each_repository_by_its_resolved_digest(self):
        spec = importlib.util.spec_from_file_location("ghcr_images", HERE / "ghcr-images.py")
        images = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(images)
        commit = "1234567890"
        # Two different digests, so a swap of the repositories fails too.
        digests = {"cmapi": "sha256:" + "a" * 64, "cmapi-portal": "sha256:" + "b" * 64}
        output = io.StringIO()
        with patch.object(images, "digest", side_effect=lambda repo, tag: digests[repo] if tag == f"sha-{commit}" else None), \
                contextlib.redirect_stdout(output):
            self.assertEqual(images.main([commit]), 0)
        self.assertEqual(output.getvalue().splitlines(), [
            f"COMMIT={commit}",
            f"IMAGE=ghcr.io/ephico2real2/cmapi@{digests['cmapi']}",
            f"PORTAL_IMAGE=ghcr.io/ephico2real2/cmapi-portal@{digests['cmapi-portal']}",
        ])


class RestoreDrill(unittest.TestCase):
    script = (ROOT / "deploy/tests/restore-test.sh").read_text()

    def test_no_key_is_a_command_line_argument(self):
        self.assertNotIn("--from-literal", self.script)

    def test_the_restore_names_its_base_backup(self):
        self.assertIn('--set-string "database.recovery.recoveryTarget.backupID=$BACKUP_ID"', self.script)

    def test_a_kubectl_that_fails_is_not_nothing_left(self):
        self.assertNotIn('left="$(', self.script)


if __name__ == "__main__":
    unittest.main()
