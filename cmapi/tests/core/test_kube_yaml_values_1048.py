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


# ------------------------------------------------------------------------------------------------ #1048's review (PR #1054)

def go11(text: str):
    """What sigs.k8s.io/yaml (kubectl, Argo CD, and the API server's reader of an apply body) makes of the text, as JSON, or
    None when it refuses it."""
    r = subprocess.run([binary()], input=text, capture_output=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    return None if got.get("yaml11_error") else got["yaml11"]


# Keys that Python's equality took as one (True == 1, False == 0), and keys of other types: each named as sigs.k8s.io/yaml
# names it, and the same key twice (1 and 01, true and yes, a merged key and the mapping's own) is the last one in both.
KEYS = [
    "a: {true: first, 1: second}\n",
    "a: {1: second, true: first}\n",
    "a: {false: first, 0: second}\n",
    "a: {7: seven, -3: minus, x: text}\n",
    "a: {1: first, 01: second}\n",
    "a: {0x1F: hex, 31: decimal}\n",
    "a: {yes: first, true: second}\n",
    "a: {<<: {1: merged, 2: kept}, 1: own}\n",
    "a: {<<: {true: merged}, 1: own}\n",
]


@pytest.mark.parametrize("text", KEYS)
def test_each_key_is_the_name_kubernetes_tooling_gives_it(text):
    """Review finding 3. On c410d798 {true: first, 1: second} was {True: 'second'}: one annotation sent where kubectl sends
    two, "true" and "1". Each key is now named before it is inserted, so the document is the JSON that sigs.k8s.io/yaml
    makes of the same text, and every key is a string."""
    doc, = kube_yaml.load_all(text)
    assert all(isinstance(k, str) for k in doc["a"])
    assert json.loads(json.dumps(doc)) == go11(text)


# Keys refused at their place: a key of another type than an earlier one with the same name, whose winner in sigs.k8s.io/yaml
# is Go's map order (measured with its v1.6.0: {true: first, 'true': second} gave "second" in 28 of 30 runs); and an integer
# key past 64 bits, which go-yaml resolves to a uint64 (refused: "unsupported map key of type") or to a float64.
KEY_REFUSALS = [
    ("a: {true: x, 'true': y}\n", "a key that JSON names as another key of the mapping", 14),
    ("a: {1: x, '1': y}\n", "a key that JSON names as another key of the mapping", 11),
    ("a: {<<: {'1': x}, 1: y}\n", "a key that JSON names as another key of the mapping", 19),
    ("a: {9223372036854775808: x}\n", "an integer key past 64 bits, which Kubernetes tooling refuses or names as a float", 5),
    ("a: {-9223372036854775809: x}\n", "an integer key past 64 bits, which Kubernetes tooling refuses or names as a float", 5),
]


@pytest.mark.parametrize(("text", "problem", "column"), KEY_REFUSALS)
def test_a_key_kubernetes_tooling_reads_otherwise_is_refused_at_its_place(text, problem, column):
    with pytest.raises(yaml.YAMLError) as caught:
        kube_yaml.load_all(text)
    assert kube_yaml.problem_at(caught.value) == f"{problem} at line 1, column {column}"


def test_an_integer_key_past_64_bits_is_not_what_kubernetes_tooling_names():
    assert go11("a: {9223372036854775808: x}\n") is None
    assert go11("a: {-9223372036854775809: x}\n") == {"a": {"-9.223372e+18": "x"}}


NAMESPACE = "apiVersion: v1\nkind: Namespace\nmetadata:\n  name: team-a\n  annotations:\n{entries}"


@pytest.mark.parametrize(("live", "ok"), [({"true": "first", "1": "second"}, True),
                                          ({"true": "first", "1": "changed"}, False),
                                          ({"true": "changed", "1": "second"}, False)])
def test_the_confirming_read_compares_each_key_by_its_json_name(live, ok):
    """Review finding 3. On c410d798 the plan's annotations were {True: 'second'}: read_plan sorted and matched a bool key,
    and could neither confirm the live object the apply wrote nor see a change of either value."""
    files = {"team-a/namespace.yaml": NAMESPACE.format(entries="    true: first\n    1: second\n")}
    obj = {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "team-a", "annotations": live}}
    found = read_plan(lambda kind, ns, name: obj if kind == "Namespace" else None, "team-a", files)
    assert found.ok is ok, found.summary()


def test_the_confirming_read_sees_a_numeric_key_that_the_plan_drops():
    """A key the previous folder held and the plan drops must be absent. On c410d798 the previous key was the int 1, which
    the live annotation "1" never matched, so a removal that did not happen was confirmed."""
    files = {"team-a/namespace.yaml": NAMESPACE.format(entries="    kept: yes-it-is\n")}
    previous = {"team-a/namespace.yaml": NAMESPACE.format(entries="    kept: yes-it-is\n    1: dropped\n")}
    obj = {"apiVersion": "v1", "kind": "Namespace",
           "metadata": {"name": "team-a", "annotations": {"kept": "yes-it-is", "1": "dropped"}}}
    found = read_plan(lambda kind, ns, name: obj if kind == "Namespace" else None, "team-a", files, previous)
    assert not found.ok and "annotation 1" in found.summary(), found.summary()


# Explicit tags (review finding 4). go-yaml reads an explicit tag's text with that tag or fails: "cannot decode %s `%s` as a
# %s" (resolve.go), and a timestamp must be one of its time layouts. Each of these PyYAML builds, and go-yaml refuses: cmapi
# refuses it at its place, so the plan's gate refuses what kubectl, Argo CD and the dry run's kubeconform refuse.
EXPLICIT_REFUSED = [
    ("v: !!timestamp 2001-12-14 21:59:43.10 -5\n", "timestamp"),        # YAML 1.1's example, not one of Go's layouts
    ("v: !!timestamp 2001-12-15T02:59:43.1\n", "timestamp"),             # a T and no offset
    ("v: !!timestamp 2001-12-14t21:59:43.-05:00\n", "timestamp"),        # a period and no fraction
    ("v: !!timestamp 2001-12-14t21:59:43.10-05:99\n", "timestamp"),      # an offset of 99 minutes
    ("v: !!null not-null\n", "null"),
    ("v: !!int 1:30\n", "int"),                                          # sexagesimal: PyYAML 90
    ("v: !!float 1:30.5\n", "float"),
    ("!!timestamp 2001-12-14 21:59:43.10 -5: a key\n", "timestamp"),
]
# Each of these both read, as the same text or number.
EXPLICIT_ACCEPTED = [
    "v: !!timestamp 2026-01-02\n",
    "v: !!timestamp 2001-12-14t21:59:43.10-05:00\n",
    "v: !!timestamp 2001-12-15T02:59:43.1Z\n",
    "v: !!timestamp 2001-12-14 21:59:43.10\n",
    "v: !!int 0x1F\n",
    "v: !!int 1_000\n",
    "v: !!float 1\n",
    "v: !!float 1e3\n",
    "v: !!bool yes\n",
    "v: !!null ~\n",
    "v: !!str 2026-01-02\n",
]


@pytest.mark.parametrize(("text", "tag"), EXPLICIT_REFUSED)
def test_an_explicit_tag_go_yaml_refuses_is_refused_at_its_place(text, tag):
    """On c410d798 each was read (the timestamps as their text, 1:30 as 90, not-null as None); go-yaml fails on each."""
    assert go11(text) is None
    with pytest.raises(yaml.YAMLError) as caught:
        kube_yaml.load_all(text)
    column = 1 if text.startswith("!!") else 4
    assert kube_yaml.problem_at(caught.value) == f"a value that is not a valid {tag} at line 1, column {column}"


@pytest.mark.parametrize("text", EXPLICIT_ACCEPTED)
def test_an_explicit_tag_go_yaml_reads_is_read_as_go_yaml_reads_it(text):
    doc, = kube_yaml.load_all(text)
    want = go11(text)
    assert want is not None
    value = doc["v"]
    if isinstance(value, str):
        assert doc == want
    else:                                    # yamlread spells each other value with its Go type (main.go, markJSON)
        spelt = ("<<nil> <nil>>" if value is None else f"<bool {str(value).lower()}>" if isinstance(value, bool)
                 else f"<float64 {value:g}>")
        assert want["v"] == spelt


# Values that no JSON can hold, and merge sources of a refused type (review finding 5): each refused at its place.
GRAPH_REFUSED = [
    ("value: &item [*item]\n", "an alias inside the node of its own anchor, which JSON cannot carry", 15),
    ("value: &m {self: *m}\n", "an alias inside the node of its own anchor, which JSON cannot carry", 18),
    ("value: {<<: !!set {key: value}}\n", "a !!set value, which JSON cannot carry", 13),
    ("value: {<<: !!omap [{a: 1}]}\n", "a !!omap value, which JSON cannot carry", 13),
    ("value: {<<: [{a: 1}, !!set {b}]}\n", "a !!set value, which JSON cannot carry", 22),
    ("value: {<<: !EXAMPLE_MARKER {a: 1}}\n", "could not determine a constructor for the tag", 13),
]


@pytest.mark.parametrize(("text", "problem", "column"), GRAPH_REFUSED)
def test_a_recursive_value_or_a_merge_source_of_a_refused_type_is_refused_at_its_place(text, problem, column):
    """On c410d798 the recursive value was a list that holds itself, which json.dumps refuses ("Circular reference detected")
    after the gate passed it, and go-yaml refuses ("anchor 'item' value contains itself"); the merged !!set was merged as a
    mapping, its tag unread."""
    with pytest.raises(yaml.YAMLError) as caught:
        kube_yaml.load_all(text)
    assert kube_yaml.problem_at(caught.value) == f"{problem} at line 1, column {column}"


@pytest.mark.parametrize(("text", "want"), [
    ("a: &x [1, 2]\nb: [*x, *x]\n", {"a": [1, 2], "b": [[1, 2], [1, 2]]}),              # an alias of a complete node
    ("base: &b {a: 1, c: 3}\nv: {<<: *b, a: 2}\n", {"base": {"a": 1, "c": 3}, "v": {"a": 2, "c": 3}}),
    ("v: {<<: [{a: 1}, {a: 9, b: 2}]}\n", {"v": {"a": 1, "b": 2}}),                     # the first source wins
])
def test_an_alias_and_a_merge_still_read_as_yaml_says(text, want):
    assert kube_yaml.load_all(text) == [want]


# Escapes and tagged scalars whose constructor raised another exception than a YAMLError (review finding 6), and escapes
# that name no character (finding 1): each is refused at its place, as go-yaml refuses each.
MALFORMED = [
    ("v: !!int ''\n", "a value that is not a valid int", 4),
    ("v: !!int '-'\n", "a value that is not a valid int", 4),
    ("v: !!float _\n", "a value that is not a valid float", 4),
    ('v: "\\U00110000"\n', "found invalid Unicode character escape code", 4),
    ('v: "\\ud800"\n', "found invalid Unicode character escape code", 4),
    ('v: "a \\ud83d\\udc08 pair"\n', "found invalid Unicode character escape code", 4),
    ('"\\udfff": key\n', "found invalid Unicode character escape code", 1),
]


@pytest.mark.parametrize(("text", "problem", "column"), MALFORMED)
def test_a_malformed_scalar_is_a_yaml_error_at_its_place(text, problem, column):
    """On c410d798 the first three raised IndexError and \\U00110000 ValueError, past every handler of a YAMLError; the
    surrogates were read, and no UTF-8 body can hold one."""
    assert go11(text) is None
    with pytest.raises(yaml.YAMLError) as caught:
        kube_yaml.load_all(text)
    assert kube_yaml.problem_at(caught.value) == f"{problem} at line 1, column {column}"


def test_a_character_past_u_ffff_written_as_itself_or_escaped_once_is_read():
    """The other side of the surrogate refusal: the character itself, and YAML's eight-digit escape of it, are one character
    to both readers."""
    for text in ("v: \U0001F408\n", 'v: "\\U0001F408"\n'):
        assert kube_yaml.load_all(text) == [{"v": "\U0001F408"}] and go11(text) == {"v": "\U0001F408"}


# Problems of PyYAML that quote the file (review finding 7), with a marker where a value of the file stands: the refusal
# keeps the place and the problem's words, never the marker. A plain scalar that starts with * or ! is an alias or a tag
# (YAML 1.2.2, 5.3), so `token: *...` quoted a Secret's value.
QUOTING = [
    ("token: *EXAMPLE_MARKER\n", "found undefined alias", 8),
    ("token: !EXAMPLE_MARKER value\n", "could not determine a constructor for the tag", 8),
    ("token: !e!EXAMPLE_MARKER value\n", "found undefined tag handle", 8),
    ('token: "\\qEXAMPLE_MARKER"\n', "found unknown escape character", 10),
    ('token: "\\xQEXAMPLE_MARKER"\n', "expected escape sequence of 2 hexadecimal numbers", 11),
    ("token: @EXAMPLE_MARKER\n", "found character that cannot start any token", 8),
    ("%TAG !e! tag:EXAMPLE_MARKER,2000:\n%TAG !e! tag:EXAMPLE_MARKER,2001:\n---\nv: 1\n", "duplicate tag handle", 1),
]


@pytest.mark.parametrize(("text", "problem", "column"), QUOTING)
def test_a_refusal_names_the_place_and_never_the_files_text(text, problem, column):
    """On c410d798 the problem quoted the name ("found undefined alias 'EXAMPLE_MARKER'"), and str() of the error printed the
    file's line, which the worker logs and records when such an error reaches it."""
    import traceback

    with pytest.raises(yaml.YAMLError) as caught:
        kube_yaml.load_all(text)
    line = 2 if text.startswith("%TAG") else 1
    assert kube_yaml.problem_at(caught.value) == f"{problem} at line {line}, column {column}"
    shown = str(caught.value) + "".join(traceback.format_exception(caught.value)) + repr(vars(caught.value))
    assert "EXAMPLE_MARKER" not in shown and "token:" not in shown, shown


def test_a_problem_keeps_the_names_of_tokens():
    """Only the file's words go: the names of tokens and the template's own characters stay."""
    with pytest.raises(yaml.YAMLError) as caught:
        kube_yaml.load_all("a: [b\nc: d\n")
    assert kube_yaml.problem_at(caught.value) == "expected ',' or ']', but got ':' at line 2, column 2"


def aliases(levels: int, width: int, padding: int = 0) -> str:
    """A tree of aliases: l0 a list of `width` strings, each next level a list of `width` aliases of the one before, after
    `padding` lists of fifty strings."""
    lines = [f"p{j}: [" + ", ".join(["y"] * 50) + "]" for j in range(padding)]
    lines.append("l0: &l0 [" + ", ".join(["x"] * width) + "]")
    lines += [f"l{i}: &l{i} [" + ", ".join([f"*l{i - 1}"] * width) + "]" for i in range(1, levels + 1)]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize(("text", "refused"), [
    (aliases(2, 12), False),                         # 2,228 nodes decoded, 98.0% inside an alias: under 99%
    (aliases(3, 6), False),                          # measured with go-yaml: read
    (aliases(3, 8), True),                           # and refused
    (aliases(3, 12), True),
    (aliases(3, 12, padding=200), False),            # the same aliases after 200 lists of fifty strings
    (aliases(6, 10), True),                          # the shape whose body was 58 MB on c410d798
    ("base: &b {a: 1}\n" + "".join(f"v{i}: {{<<: *b, own: {i}}}\n" for i in range(300)), False),
])
def test_aliases_that_expand_past_what_go_yaml_reads_are_refused(text, refused):
    """What Codex's review missed. PyYAML shares an alias's node, so the reader took a short file whose aliases expand to a
    body of gigabytes, which apply mode then built before its first write; go-yaml refuses it: "document contains excessive
    aliasing" (decode.go, its ratio of the nodes decoded inside an alias). The reader refuses what go-yaml refuses, at the
    document's start (measured against go-yaml on 190 trees of lists, mappings and merges, r2-1054/aliases-grid.txt)."""
    go = go11(text)
    if refused:
        assert go is None
        with pytest.raises(yaml.YAMLError) as caught:
            kube_yaml.load_all(text)
        assert kube_yaml.problem_at(caught.value) == ("aliases that expand past what Kubernetes tooling reads (go-yaml: "
                                                      "excessive aliasing) at line 1, column 1")
    else:
        assert go is not None
        assert kube_yaml.load_all(text)
