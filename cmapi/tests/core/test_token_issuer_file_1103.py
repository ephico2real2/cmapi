"""#1103: token_issuer_file, the one rendering of token-issuer-rolebinding.yaml, on the shapes of a folder that Git can hold.

The binding names only the issuer, whatever the folder holds. It keeps the request ID that Git holds only for a binding that
is otherwise the one rendered, and only an ID that is text: "The keys and the values in the map must be strings"
(Kubernetes, Annotations, https://kubernetes.io/docs/concepts/overview/working-with-objects/annotations/, fetched
2026-12-10). A binding held without a usable request ID is rendered again and never raises; on main the namespace path raised
KeyError or AttributeError for the first two shapes of test_a_held_binding_without_a_usable_id, and wrote the third's 123 back.

    cd cmapi && PYTHONPATH=src python -m pytest tests/core/test_token_issuer_file_1103.py -q
"""
from __future__ import annotations

import copy

import pytest

from cmapi.core import kube_yaml
from cmapi.core.render.manifests import TOKEN_ISSUER_FILE, folder, token_issuer_file

BASE = folder("CRC", "payments-dev")
PATH = BASE + TOKEN_ISSUER_FILE
ISSUER = [{"kind": "ServiceAccount", "name": "cmapi-issuer", "namespace": "cmapi-system"}]


def render(previous, request_id="req-2"):
    out = token_issuer_file("CRC", "payments-dev", "nonprod", request_id, previous, dict)
    assert list(out) == [PATH]
    [doc] = kube_yaml.load_all(out[PATH])
    return out[PATH], doc


def held(change=lambda d: None, request_id="req-1"):
    doc = copy.deepcopy(render(None, request_id)[1])
    change(doc)
    return kube_yaml.dump(doc, sort_keys=False, default_flow_style=False)


def test_a_current_binding_comes_back_as_git_holds_it():
    text = held()
    assert render({PATH: text}) == (text, kube_yaml.load_all(text)[0])


def test_a_current_binding_in_another_layout_keeps_gits_text():
    """A comment, flow style or another key order around the same binding is no change: the file keeps Git's text, as the
    access plugins keep each file whose objects they do not change, so an access write never rewrites it for nothing."""
    doc = kube_yaml.load_all(held())[0]
    for text in ("# the issuer's binding\n" + held(), kube_yaml.dump(doc, sort_keys=True, default_flow_style=True)):
        assert render({PATH: text}) == (text, doc)


def test_the_file_holds_the_issuers_binding_alone():
    """The file is cmapi's and written whole: a document added to it by hand goes with the next change of the folder,
    whatever the change, as from each file a planner writes, and the binding keeps its request ID."""
    added = {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {"name": "release-check", "namespace": "payments-dev"}}
    text, doc = render({PATH: held() + "---\n" + kube_yaml.dump(added, sort_keys=False, default_flow_style=False)})
    assert kube_yaml.load_all(text) == [doc] and doc["metadata"]["annotations"]["cmapi.net/request-id"] == "req-1"


@pytest.mark.parametrize("change", [
    lambda d: d["metadata"]["annotations"].pop("cmapi.net/request-id"),
    lambda d: d["metadata"].update(annotations=None),
    lambda d: d["metadata"]["annotations"].update({"cmapi.net/request-id": 123}),
], ids=["no request ID", "annotations null", "a request ID that is no string"])
def test_a_held_binding_without_a_usable_id_is_rendered_again(change):
    _, doc = render({PATH: held(change)})
    assert doc["metadata"]["annotations"] == {"cmapi.net/instance": "nonprod", "cmapi.net/request-id": "req-2"}


@pytest.mark.parametrize("change", [
    lambda d: d.update(subjects=[{"kind": "ServiceAccount", "name": "cmapi-reader", "namespace": "cmapi-system"}]),
    lambda d: d["roleRef"].update(name="cluster-admin"),
    lambda d: d["metadata"].update(namespace="kube-system"),
    lambda d: d["metadata"]["labels"].update({"cmapi.net/managed": "false"}),
    lambda d: d["metadata"]["annotations"].update({"cmapi.net/instance": "prod"}),
], ids=["another subject", "another role", "another namespace", "another label", "another instance"])
def test_a_held_binding_that_differs_is_replaced_by_the_issuers_with_the_requests_id(change):
    _, doc = render({PATH: held(change)})
    assert (doc["roleRef"], doc["subjects"], doc["metadata"]["namespace"], doc["metadata"]["name"]) == (
        {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cmapi-issuer"}, ISSUER, "payments-dev",
        "cmapi-issuer")
    assert doc["metadata"]["labels"] == {"cmapi.net/cluster-id": "CRC", "cmapi.net/managed": "true"}
    assert doc["metadata"]["annotations"] == {"cmapi.net/instance": "nonprod", "cmapi.net/request-id": "req-2"}


def test_the_last_copy_in_the_folder_decides_the_kept_id():
    """As ManifestRenderer.render reads the previous folder, a dict by kind and name: the last object of the name in the
    folder's order wins. read_folder gives the files in the order of the folder's Git tree, by name (git ls-tree), so of
    cmapi's own files the issuer's is last; only a file added by hand whose name sorts after it decides instead."""
    first, last = held(request_id="req-1"), held(request_id="req-0")
    assert render({PATH: first, BASE + "zz.yaml": last})[1]["metadata"]["annotations"]["cmapi.net/request-id"] == "req-0"
    other = held(lambda d: d.update(subjects=[]), request_id="req-0")
    assert render({PATH: first, BASE + "zz.yaml": other})[1]["metadata"]["annotations"]["cmapi.net/request-id"] == "req-2"


def test_no_folder_and_a_folder_of_before_24_get_the_requests_id():
    old = held(lambda d: (d["metadata"].update(name="cmapi-token-issuer"), d["roleRef"].update(name="cmapi-token-issuer")))
    for previous in (None, {}, {PATH: old}, {PATH: ""}):
        assert render(previous)[1]["metadata"]["annotations"]["cmapi.net/request-id"] == "req-2"
