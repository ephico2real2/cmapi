"""The review of PR #772 (#264): what the clusters.yaml loader still let through, and what it must keep loading.

- `writes: "false"` loaded as a cluster that takes writes: `bool("false")` is True.
- A key written twice loaded with its last value: PyYAML's `construct_mapping` runs `mapping[key] = value` and says nothing
  (https://github.com/yaml/pyyaml/blob/6.0.2/lib/yaml/constructor.py#L132-L145), where YAML 1.2.2, 3.2.1.1, has "each of the
  keys is unique" (https://yaml.org/spec/1.2.2/#3211-nodes; both read 2026-12-01). So a cluster written twice, read-only
  the first time, loaded as writable.
- A value of the wrong type stopped the start with a TypeError or a YAML error that named no file, or loaded and failed
  later: a label that is not text does not fit the response model of GET /api/v1/clusters (`ClusterView.labels`).
- examples/local/config, the local reference app's folder, no longer loaded as the configuration of the service, which
  test_git_trust.py reads it as.
"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from cmapi.core.config import ConfigError
from cmapi.core.registry import CLUSTER_KEYS, load_policies

ROOT = Path(__file__).resolve().parents[3]


def load(tmp_path: Path, source: str) -> dict:
    path = tmp_path / "clusters.yaml"
    path.write_text(source)
    return load_policies(path, {"dev", "prod"})


def refused(tmp_path: Path, source: str, *messages: str) -> None:
    with pytest.raises(ConfigError) as e:
        load(tmp_path, source)
    for m in messages:
        assert m in str(e.value), str(e.value)


# ---- a key written twice

@pytest.mark.parametrize("source, message", [
    # The cluster twice: read-only the first time, and the second, which says nothing of writes, won.
    ("clusters:\n  CRC: {environment: dev, writes: false}\n  CRC: {environment: dev}\n",
     "clusters.yaml: line 3: the key 'CRC' is written twice in one mapping"),
    ("clusters: {CRC: {environment: dev, writes: false, writes: true}}", "line 1: the key 'writes' is written twice"),
    ("clusters: {CRC: {environment: dev, writes: false}}\nclusters: {}\n", "line 2: the key 'clusters' is written twice"),
    # Inside an anchored entry that another merges, and with one of the two in quotes.
    ("clusters:\n  A1: &a {environment: dev, writes: false, \"writes\": true}\n  B1: {<<: *a}\n",
     "line 2: the key 'writes' is written twice"),
])
def test_a_key_written_twice_is_refused(tmp_path, source, message):
    refused(tmp_path, source, message)


@pytest.mark.parametrize("source, writes", [
    ("clusters: {A1: &base {environment: dev, writes: false}, B1: {<<: *base, writes: true}}", {"A1": False, "B1": True}),
    ("clusters:\n  A1: &a {environment: dev, writes: false}\n  B1: &b {<<: *a, writes: true}\n  C1: {<<: *b, writes: false}\n",
     {"A1": False, "B1": True, "C1": False}),
    ("clusters:\n  A1: &a {environment: dev}\n  B1: &b {environment: dev, writes: false}\n"
     "  C1: {<<: [*a, *b], labels: {k: v}}\n  D1: {<<: *a, labels: &l {<<: {k: v}, k: w}}\n  E1: {<<: *a, labels: {<<: *l}}\n",
     {"A1": True, "B1": False, "C1": False, "D1": True, "E1": True}),
])
def test_a_key_that_a_merge_brings_is_not_a_duplicate(tmp_path, source, writes):
    """A merge key (`<<`) brings the keys of another mapping, and the entry's own keys override them: one written key."""
    policies = load(tmp_path, source)
    assert {cid: p.writes for cid, p in policies.items()} == writes
    if "D1" in policies:
        assert policies["D1"].labels == policies["E1"].labels == {"k": "w"}


# ---- a value of the wrong type

@pytest.mark.parametrize("fields, message", [
    ('writes: "false"', "cluster CRC: writes must be true or false, without quotes, not 'false'"),
    ("writes: 0", "cluster CRC: writes must be true or false"),
    ("environment: [dev]", "cluster CRC: environment ['dev'] is not served by this instance"),
    ("labels: 3", "cluster CRC: labels must be a mapping of text to text"),
    ("labels: {team: [ops]}", "cluster CRC: labels must be a mapping of text to text"),
    ("labels: {gpu: false}", "cluster CRC: labels must be a mapping of text to text"),
    ("labels: {1: one}", "cluster CRC: labels must be a mapping of text to text"),
    ("placement: []", "cluster CRC: placement must be a mapping"),
    ("placement: false", "cluster CRC: placement must be a mapping"),
    ("placement: {1: true, typo: true}", "cluster CRC: placement has unknown keys ['1', 'typo']"),
    ("clusterId: OTHER", "cluster CRC: clusterId 'OTHER' is not the key of its entry, 'CRC'"),
])
def test_a_value_of_the_wrong_type_is_refused(tmp_path, fields, message):
    entry = {"environment": "dev", **yaml.safe_load(fields)}
    refused(tmp_path, yaml.safe_dump({"clusters": {"CRC": entry}}), message)


@pytest.mark.parametrize("key", ["null", "42", "''", "true"])
def test_a_cluster_id_that_is_not_text_is_refused(tmp_path, key):
    refused(tmp_path, f"clusters: {{{key}: {{environment: dev}}}}", "a cluster ID is text, and not empty")


@pytest.mark.parametrize("source, labels", [
    ("clusters:\n  CRC:\n    environment: dev\n    labels:\n    placement:\n    metadata:\n    thanosUrl:\n", {}),
    ("clusters: {CRC: {clusterId: CRC, environment: dev, writes: true, labels: {gpu: 'false'}}}", {"gpu": "false"}),
])
def test_what_loaded_before_still_loads(tmp_path, source, labels):
    """A key with nothing under it is the key left out, as before; and an entry may repeat its own ID."""
    policy = load(tmp_path, source)["CRC"]
    assert (policy.writes, policy.placement, policy.labels) == (True, {}, labels)


@pytest.mark.parametrize("source", ["{}", "null", "# only a comment\n"])
def test_a_document_with_nothing_in_it_has_no_cluster(tmp_path, source):
    """As the empty file: a cluster without an entry is read-only (ClusterRegistry.writable), so nothing gains writes."""
    assert load(tmp_path, source) == {}


# ---- a file that is not YAML

@pytest.mark.parametrize("source, message", [
    ("clusters: [", "clusters.yaml: line 1: not YAML that can be read: expected the node content"),
    ("clusters:\n\tCRC: {}\n", "clusters.yaml: line 2: not YAML that can be read"),
    ("clusters: {[a, b]: {}}", "clusters.yaml: line 1: not YAML that can be read: found unhashable key"),
    ("clusters: {}\n---\nclusters: {}\n", "clusters.yaml: line 2: not YAML that can be read"),
    # #781: the shared reader names the line of a value that its tag cannot build, too.
    ("clusters: {CRC: {environment: dev, labels: {day: 2026-13-45}}}",
     "clusters.yaml: line 1: not YAML that can be read: a value that is not a valid timestamp"),
])
def test_a_file_that_is_not_yaml_is_a_config_error(tmp_path, source, message):
    refused(tmp_path, source, message)


def test_a_token_problem_is_named_with_the_others(tmp_path):
    """Before, a clusterTokens problem was raised alone, and the problems found before it were dropped."""
    refused(tmp_path, "clusters:\n  A1: {environment: dev, gitopsPath: elsewhere}\n  B1: {environment: dev, clusterTokens: "
                      "{duration: wrong}}\n  C1: {environment: dev, delivery: push}\n",
            "cluster A1: gitopsPath", "clusters.yaml: B1.clusterTokens", "cluster C1: delivery")


# ---- the local reference app's folder, and the documents

def test_the_local_folder_loads_as_shipped():
    """test_git_trust.py hands examples/local/config to build_context, so its clusters.yaml is one that the service loads."""
    policies = load_policies(ROOT / "examples/local/config/clusters.yaml", {"dev", "rnd"})
    assert policies["OCP_LOCAL"].simulated_capacity == {"cpu": 64, "memory": "256Gi"}


@pytest.mark.parametrize("environment", ["dev", "rnd"])
def test_the_local_capacity_keeps_its_size_and_thresholds(monkeypatch, environment):
    """64 CPUs at an overcommit of 2.0 is 128, and the warning starts at 0.85 of it, 108.8: as before the two keys moved
    to capacity.yaml, for each environment that the local instance serves."""
    monkeypatch.syspath_prepend(str(ROOT / "examples/local"))
    from adapters import SimulatedCapacity

    capacity = SimulatedCapacity(str(ROOT / "examples/local/config/clusters.yaml"),
                                 SimpleNamespace(managed_namespaces=lambda: []))
    for cpu, status in [(100, "fits"), (108.8, "warn"), (128, "warn"), (129, "exceeded")]:
        assert capacity.check("OCP_LOCAL", environment, cpu, 0).status == status, cpu


def test_the_configuration_reference_lists_every_key_of_an_entry():
    """docs/18 says that a key which is not in its table stops the start, so the table is the loader's set."""
    reference = (ROOT / "docs/18-configuration.md").read_text().split("Each cluster has:")[1]
    table = reference.split("`capacity.yaml` keys")[0]
    assert set(re.findall(r"^\| `(\w+)` \|", table, re.M)) == CLUSTER_KEYS


def test_the_token_renewal_guide_example_loads(tmp_path):
    guide = (ROOT / "docs/20-cluster-token-renewal.md").read_text()
    source = guide.split("# clusters.yaml, one cluster\n")[1].split("```")[0]
    assert load(tmp_path, source)["OCP_GF15"].cluster_tokens.duration == 3600


def test_a_file_that_is_not_utf8_is_a_config_error(tmp_path):
    """#781's review: a clusters.yaml saved as Latin-1 was a UnicodeDecodeError that named no file."""
    path = tmp_path / "clusters.yaml"
    path.write_bytes("clusters:\n  CRC: {environment: dev}   # caf\u00e9\n".encode("latin-1"))
    with pytest.raises(ConfigError) as e:
        load_policies(path, {"dev", "prod"})
    assert e.value.problems == ["clusters.yaml: line 2: not UTF-8 text"]
