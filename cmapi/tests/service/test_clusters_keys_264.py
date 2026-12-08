"""#264: clusters.yaml keys that did nothing, and a file of the wrong shape, stop the start with a named ConfigError.

Before the fix `load_policies` (core/registry.py) stored `gitopsPath`, `syncSignal` and `metadata` and nothing read them:
the folder of a cluster is always clusters/<clusterId> (core/render/manifests.py `folder()`), the worker polls (jobs/
watch_sync.py), and no code reads a cluster's metadata. A file with the clusters at the top level gave no cluster, silently,
or stopped the start with an AttributeError that named no file. A misspelt key loaded as an entry without it.

Each such value now stops the start, as the Kubernetes API server's strict field validation "rejects the request with a 400
Bad Request error when it detects any unknown or duplicate fields" instead of dropping them
(https://kubernetes.io/docs/reference/using-api/api-concepts/#field-validation, read 2026-12-01).
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from cmapi.core.config import ConfigError
from cmapi.core.registry import load_policies

ENTRY = {"environment": "dev", "labels": {"region": "us-central"}}
GITOPS_PATH_ISSUE, SYNC_SIGNAL_ISSUE, CLUSTER_METADATA_ISSUE = "#766", "#767", "#768"     # the issues that build each key


def load(tmp_path: Path, raw) -> dict:
    f = tmp_path / "clusters.yaml"
    f.write_text(raw if isinstance(raw, str) else yaml.safe_dump(raw))
    return load_policies(f, {"dev"})


def refused(tmp_path: Path, raw, *messages: str) -> None:
    with pytest.raises(ConfigError) as e:
        load(tmp_path, raw)
    for m in messages:
        assert m in str(e.value), str(e.value)


# ---- the shape of the file

def test_a_top_level_mapping_of_clusters_is_refused(tmp_path):
    refused(tmp_path, {"CRC": ENTRY}, "clusters.yaml: unknown top-level key 'CRC'")


def test_a_top_level_list_of_clusters_is_refused(tmp_path):
    refused(tmp_path, [{"clusterId": "CRC", **ENTRY}],
            "clusters.yaml: the file is a mapping with the one key clusters, not a list")


@pytest.mark.parametrize("raw, message", [
    ({"clusters": "CRC"}, "clusters is a mapping of cluster ID to entry or a list of entries, not a str"),
    ({"clusters": [{"environment": "dev"}]}, "clusters[0]: an entry of the list is a mapping with its clusterId"),
    ({"clusters": ["CRC"]}, "clusters[0]: an entry of the list is a mapping with its clusterId"),
    ({"clusters": {"CRC": "dev"}}, "cluster CRC: an entry is a mapping, not a str"),
    ({"clusters": [{"clusterId": "CRC", **ENTRY}, {"clusterId": "CRC", **ENTRY}]}, "cluster CRC: named twice"),
    ("just text", "the file is a mapping with the one key clusters, not a str"),
])
def test_a_file_of_another_shape_is_refused(tmp_path, raw, message):
    refused(tmp_path, raw, message)


@pytest.mark.parametrize("raw", ["", "clusters:\n", {"clusters": {}}, {"clusters": []}])
def test_a_file_with_no_cluster_loads_empty(tmp_path, raw):
    assert load(tmp_path, raw) == {}


def test_both_forms_still_load(tmp_path):
    assert load(tmp_path, {"clusters": {"CRC": ENTRY}})["CRC"].environment == "dev"
    assert load(tmp_path, {"clusters": [{"clusterId": "CRC", **ENTRY}]})["CRC"].labels == {"region": "us-central"}


def test_an_unknown_key_of_an_entry_is_refused(tmp_path):
    refused(tmp_path, {"clusters": {"CRC": {**ENTRY, "simulatedCapcity": {"cpu": 8, "memory": "16Gi"}}}},
            "cluster CRC: unknown keys ['simulatedCapcity']")


# ---- the keys that no built code honours

@pytest.mark.parametrize("path", [None, "clusters/CRC"])
def test_the_built_folder_loads(tmp_path, path):
    entry = {**ENTRY, **({"gitopsPath": path} if path else {})}
    assert load(tmp_path, {"clusters": {"CRC": entry}})["CRC"].gitops_path == "clusters/CRC"


@pytest.mark.parametrize("path", ["clusters/other", "segment/abc/dev", "clusters/CRC/"])
def test_another_gitops_path_is_refused(tmp_path, path):
    refused(tmp_path, {"clusters": {"CRC": {**ENTRY, "gitopsPath": path}}},
            f"cluster CRC: gitopsPath {path!r} is not built", GITOPS_PATH_ISSUE)


def test_poll_loads_and_notify_is_refused(tmp_path):
    assert load(tmp_path, {"clusters": {"CRC": {**ENTRY, "syncSignal": "poll"}}})
    refused(tmp_path, {"clusters": {"CRC": {**ENTRY, "syncSignal": "notify"}}},
            "cluster CRC: syncSignal 'notify': notify is not built", SYNC_SIGNAL_ISSUE)
    refused(tmp_path, {"clusters": {"CRC": {**ENTRY, "syncSignal": "push"}}},
            "syncSignal 'push': the signals are poll and notify")


@pytest.mark.parametrize("meta", [{"region": "us-central"}, {"labels": {"gpu": "false"}}, "us-central"])
def test_cluster_metadata_is_refused(tmp_path, meta):
    refused(tmp_path, {"clusters": {"CRC": {**ENTRY, "metadata": meta}}},
            "cluster CRC: metadata is not built", CLUSTER_METADATA_ISSUE)


@pytest.mark.parametrize("meta", [None, {}])
def test_empty_cluster_metadata_loads(tmp_path, meta):
    assert load(tmp_path, {"clusters": {"CRC": {**ENTRY, "metadata": meta}}})


def test_every_problem_is_named_at_once(tmp_path):
    refused(tmp_path, {"clusters": {"A1": {**ENTRY, "gitopsPath": "x"}, "B1": {**ENTRY, "syncSignal": "notify"}}},
            "cluster A1: gitopsPath", "cluster B1: syncSignal")
