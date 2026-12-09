"""#1048: cmapi reads each value of a folder file as Kubernetes tooling reads it, and refuses at its place a value that JSON
cannot carry.

Apply mode sends each document as JSON (KubeClient.apply), and every Kubernetes reader converts a manifest to JSON before it
reads it: sigs.k8s.io/yaml's YAMLToJSON, which kubectl, Argo CD, kubeconform and the Kyverno CLI use. PyYAML builds a plain
`2026-01-02` as a datetime.date (YAML 1.1's timestamp), and json.dumps raised TypeError at that document, after the documents
before it in the same apply were written. Now a timestamp is its text, as go-yaml v2 hands it to sigs.k8s.io/yaml, and a value
that JSON has no form for is a yaml.YAMLError at its place, as #680 made a value its tag cannot construct.

The Kubernetes reader is the real one: kube_readers.py builds yamlread/main.go against sigs.k8s.io/yaml v1.6.0.

    cd cmapi && PYTHONPATH=src python -m pytest tests/core/test_kube_yaml_values_1048.py -q
"""
from __future__ import annotations

import json
import subprocess

import pytest
import yaml

from cmapi.core import kube_yaml
from cmapi.core.plan_read import read_plan
from kube_readers import binary, read
from test_yaml_quoting_355 import FORMS

# Each YAML 1.1 timestamp form, as a value and as a key, with an explicit tag too. sigs.k8s.io/yaml gives each one's text.
TIMESTAMPS = [
    "reviewed: 2026-01-02\n",
    "stamp: 2001-12-14t21:59:43.10-05:00\n",
    "spaced: 2001-12-14 21:59:43.10 -5\n",
    "canonical: 2001-12-15T02:59:43.1Z\n",
    "tagged: !!timestamp 2026-01-02\n",
    "2026-01-02: a date as a key\n",
    "nested: {when: [2026-01-02, 2026-01-03]}\n",
]

# Each value that PyYAML's safe loader builds as a type JSON has no form for, the problem the reader names, and its place
# (line, column, 1-based): the tagged node's start, or the key's.
NOT_JSON = [
    ("binary: !!binary aGVsbG8=\n", "a !!binary value, which JSON cannot carry", 1, 9),
    ("set: !!set {a, b}\n", "a !!set value, which JSON cannot carry", 1, 6),
    ("omap: !!omap [{a: x}, {b: y}]\n", "a !!omap value, which JSON cannot carry", 1, 7),
    ("pairs: !!pairs [{a: x}, {a: y}]\n", "a !!pairs value, which JSON cannot carry", 1, 8),
    ("nan: .nan\n", "a float that is not finite, which JSON cannot carry", 1, 6),
    ("inf: -.inf\n", "a float that is not finite, which JSON cannot carry", 1, 6),
    ("huge: 1.0e+400\n", "a float that is not finite, which JSON cannot carry", 1, 7),
    ("~: a null key\n", "a null key, which JSON cannot carry", 1, 1),
    ("1.5: a float key\n", "a float key, which JSON cannot carry", 1, 1),
    ("outer:\n  inner: [1, .nan]\n", "a float that is not finite, which JSON cannot carry", 2, 14),
]


@pytest.mark.parametrize("text", TIMESTAMPS)
def test_a_timestamp_is_sent_as_the_text_kubernetes_tooling_reads(text):
    """The JSON of the document that cmapi reads is the JSON that sigs.k8s.io/yaml makes of the same text. Before #1048,
    json.dumps raised TypeError: "Object of type date is not JSON serializable"."""
    doc, = kube_yaml.load_stream(text)
    assert json.loads(json.dumps(doc, allow_nan=False)) == read(text)["yaml11"]


@pytest.mark.parametrize(("text", "problem", "line", "column"), NOT_JSON, ids=[c[0].split(":")[0] for c in NOT_JSON])
def test_a_value_json_cannot_carry_is_refused_at_its_place(text, problem, line, column):
    """A yaml.YAMLError, so the folder's one gate (Pipeline._read_folder, #680) refuses the plan and its dry run with 409
    folder-not-yaml, and apply mode refuses the apply before its first write. The problem names the type, never the value."""
    with pytest.raises(yaml.YAMLError) as caught:
        kube_yaml.load_stream(text)
    assert caught.value.problem == problem
    assert (caught.value.problem_mark.line + 1, caught.value.problem_mark.column + 1) == (line, column)


@pytest.mark.parametrize("text", ["nan: .nan\n", "inf: -.inf\n", "~: a null key\n"])
def test_kubernetes_tooling_refuses_what_json_cannot_carry_too(text):
    """The evidence for the refusal: sigs.k8s.io/yaml fails on these ("json: unsupported value: NaN", "unsupported map key
    of type"), so kubectl and Argo CD cannot apply them either. kubectl 1.37.1 measured the same
    (docs/reviews/2026-12-08-issue-1048)."""
    r = subprocess.run([binary()], input=text, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout).get("yaml11_error")


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("shape", ["value", "key"])
def test_every_document_the_reader_builds_has_a_json_body(form, shape):
    """Each YAML 1.1 implicit form of #355, as a value and as a key: the reader refuses it, or json.dumps writes the document
    with no error. So no document that the reader gives an apply can fail at its own write."""
    key = form or '""'                          # an empty plain key is no key: the empty string, quoted
    text = f"v: {form}\n" if shape == "value" else f"{key}: v\n"
    try:
        docs = kube_yaml.load_stream(text)
    except yaml.YAMLError:
        return
    json.dumps(docs, allow_nan=False)


def test_the_confirming_read_compares_a_dates_text_with_the_text_the_api_server_holds():
    """read_plan, in every delivery mode, compares the plan's annotation with the live one, which is the text kubectl or the
    apply sent. Before #1048 the plan's value was a datetime.date, which no live string equals: the request was never
    confirmed."""
    files = {"team-a/namespace.yaml": "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: team-a\n  annotations:\n"
                                      "    reviewed: 2026-01-02\n"}
    live = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "team-a", "annotations": {"reviewed": "2026-01-02"}}}
    found = read_plan(lambda kind, ns, name: live if (kind, name) == ("Namespace", "team-a") else None, "team-a", files)
    assert found.ok, found.summary()


def test_a_date_that_does_not_exist_is_still_refused_as_680_decided():
    """A plain 2026-02-30 is a timestamp to the resolver and no date: still "a value that is not a valid timestamp"."""
    with pytest.raises(yaml.YAMLError, match="not a valid timestamp"):
        kube_yaml.load_stream("review-by: 2026-02-30\n")
