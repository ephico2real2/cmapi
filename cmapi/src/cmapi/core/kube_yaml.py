"""The YAML of the Kubernetes manifests cmapi writes and reads: one writer (dump, dump_all) and one reader (load_all,
and load_stream for every document of a file).

The reader (#250). A file of a namespace's folder is a YAML stream, and a stream may hold several documents separated by
`---`. PyYAML's safe_load "Parse[s] the first YAML document in a stream" and raises ComposerError "expected a single
document in the stream" when there is another (PyYAML 6.0.2, lib/yaml/__init__.py and lib/yaml/composer.py), so one
manifest with a second object, or only a trailing `---`, made each change of its namespace answer 500. Every place that
parses a folder file calls load_all, which reads every document, and finds the objects it needs by kind. The record is
docs/reviews/2026-11-25-issue-250/README.md.

The reader's values (#1048). The API server takes JSON, and every Kubernetes reader converts a manifest to JSON before it
reads it: kubectl, Argo CD, kubeconform and the Kyverno CLI through sigs.k8s.io/yaml's YAMLToJSON, and apply mode's
deliverer through json.dumps (clients/kube.py, apply_body). PyYAML's safe loader builds YAML 1.1's types as Python's, so
`reviewed: 2026-01-02` was a datetime.date, and json.dumps raised TypeError at that document, after the documents before it
in the same apply were written. So this reader builds each value as Kubernetes reads it, or refuses it:

- A timestamp is its text, the type go-yaml v2 gives sigs.k8s.io/yaml: "It looks like a timestamp but for backward
  compatibility reasons we set it as a string" (go.yaml.in/yaml/v2 v2.4.2, decode.go). kubectl 1.37.1 sends
  "2001-12-14t21:59:43.10-05:00" for that plain value, and the same text for a key or an explicit !!timestamp. An explicit
  tag must also be one that go-yaml reads with that tag: it refuses `!!timestamp 2001-12-14 21:59:43.10 -5`, which is not one
  of its time layouts, and `!!int 1:30` or `!!null text` ("cannot decode %s `%s` as a %s", resolve.go), where PyYAML builds a
  value.
- A value of a type that JSON has no form for ("A name is a string", and "Numeric values that cannot be represented in the
  grammar below (such as Infinity and NaN) are not permitted", RFC 8259, sections 4 and 6) is a YAMLError at its place, as
  #680 made a value its tag cannot construct: !!binary (bytes), !!set (set), !!omap and !!pairs (lists of tuples), also as
  the source of a merge (`<<: !!set {...}`), a float that is not finite, a key that is null or a float, an integer key past
  64 bits, and an alias inside the node of its own anchor (a recursive value: go-yaml "anchor '%s' value contains itself").
  kubectl refuses a float that is not finite and a null key ("json: unsupported value: NaN", "unsupported map key of type"),
  writes a float key in Go's float32 spelling (1.0 as "1"), and sends the tagged ones without the type their tag declares
  (the base64 decoded, a set as a mapping of nulls).
- A key is the name JSON gives it, as sigs.k8s.io/yaml names it: an integer in decimal, a Boolean true or false. Named before
  the mapping is built, as Python's True == 1 made {true: a, 1: b} one key. A string key and a key of another type that JSON
  names alike ({true: a, "true": b}) are refused: which one sigs.k8s.io/yaml keeps depends on Go's map order.
- An escape that names no character (`"\\ud800"`, `"\\U00110000"`) is refused, as go-yaml's scanner refuses it; PyYAML built
  the surrogate, which no UTF-8 text can hold.

So a plan's dry run, whose gate parses each file of the folder with this reader (Pipeline._read_folder), refuses the files
that the apply would refuse, and every reader (the renderer, the confirming read, the comparator of #949) sees the value the
API server receives. A timestamp that cmapi writes again (a kept object moved to its own file) is a string now, so the writer
quotes it. Each refusal (Refused) names the problem and the place only, never the file's text. The record is
docs/reviews/2026-12-08-issue-1048/README.md.

The writer: YAML text that every reader of a Kubernetes manifest takes back as the same data (#355).

PyYAML quotes a string only when its own resolver would read the plain form as something else, and that resolver is not
the one the readers of cmapi's files use:

- kubectl, Argo CD and the Kyverno CLI read YAML through sigs.k8s.io/yaml, which is go-yaml v2 (YAML 1.1). Its
  resolver (go.yaml.in/yaml/v2 resolve.go) reads a plain y, Y, n or N as a bool, which PyYAML leaves out of its bool
  set, and it reads 0o17, 0X1F, 0B1, 089, 1e3 and +.5 as numbers through Go's strconv, which PyYAML's regular
  expressions do not match.
- go-yaml v3 (YAML 1.2, kustomize's kyaml) also reads 0o17 as an int and a short date such as 2026-1-2 as a timestamp.

So a team label `flag: y` written plain reached the API server as `flag: false` and was refused, and Kyverno failed
on it with `no such overload: bytes(bool)`.

KubeSafeDumper is PyYAML's SafeDumper with one change: a string that one of those readers would resolve to another type
is written quoted. It is the rule go-yaml's own encoder follows (encode.go stringv: plain only when its resolver gives
!!str back). Every other value is written exactly as SafeDumper writes it, so the files of ordinary values keep their
bytes, and with them Git diffs and plan hashes. docs/reviews/2026-11-17-issue-355/README.md has the sources and the
options that were not taken.
"""
from __future__ import annotations

import math
import re
from typing import Any, Iterable

import yaml

_STR, _MAP, _SEQ = "tag:yaml.org,2002:str", "tag:yaml.org,2002:map", "tag:yaml.org,2002:seq"
_BOOL, _INT, _FLOAT, _NULL = (f"tag:yaml.org,2002:{t}" for t in ("bool", "int", "float", "null"))
_TIMESTAMP, _MERGE = "tag:yaml.org,2002:timestamp", "tag:yaml.org,2002:merge"

# The plain scalars go-yaml v2 resolves by table (resolveMapList). y, Y, n and N are YAML 1.1's own bool forms
# (yaml.org/type/bool.html); go-yaml v3 has the same table without them.
_TABLE: dict[str, str] = {
    **dict.fromkeys(("y", "Y", "yes", "Yes", "YES", "true", "True", "TRUE", "on", "On", "ON",
                     "n", "N", "no", "No", "NO", "false", "False", "FALSE", "off", "Off", "OFF"), _BOOL),
    **dict.fromkeys(("", "~", "null", "Null", "NULL"), _NULL),
    **dict.fromkeys((".nan", ".NaN", ".NAN", ".inf", ".Inf", ".INF", "+.inf", "+.Inf", "+.INF",
                     "-.inf", "-.Inf", "-.INF"), _FLOAT),
    "<<": _MERGE,
}
# strconv.ParseInt and ParseUint with base 0, on the text with every "_" removed (resolve.go), and go-yaml's fallbacks
# of a 0b (v2, v3) or 0o (v3) prefix parsed again in base 2 or 8, whose strconv call takes a sign after the prefix.
# Size is not checked: YAML 1.2 reads an int of any size as an int.
_INT_RE = re.compile(r"[-+]?(?:0[xX][0-9a-fA-F]+|0[oO][0-7]+|0[bB][01]+|0[0-7]*|[1-9][0-9]*)"
                     r"|0b[-+]?[01]+|0o[-+]?[0-7]+")
# go-yaml's yamlStyleFloat, which is also YAML 1.2.2's core schema float (section 10.3.2).
_FLOAT_RE = re.compile(r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?")
# The shapes of go-yaml's parseTimestamp layouts: 2006-1-2, 2006-1-2T15:4:5.999999999Z07:00 (T or t), and
# 2006-1-2 15:4:5.999999999. The shape alone is matched, so a date such as 2026-13-45, which time.Parse refuses, is
# quoted too: like a number too large for 64 bits, that only adds quotes. time.Parse is looser than the layouts read:
# a fraction of a second may follow a comma as well as a period (time/format.go commaOrPeriod), and the layout's one
# space matches any run of spaces in the text (format.go skip), so 2026-1-2  1:2:3,5 is a timestamp too.
_TIME = r"[0-9]{1,2}:[0-9]{1,2}:[0-9]{1,2}(?:[.,][0-9]+)?"
_TIMESTAMP_RE = re.compile(rf"[0-9]{{4}}-[0-9]{{1,2}}-[0-9]{{1,2}}(?:[Tt]{_TIME}(?:Z|[-+][0-9]{{2}}:[0-9]{{2}})| +{_TIME})?")


def foreign_tag(value: str) -> str | None:
    """The tag go-yaml v2 or v3 gives this text as a plain scalar when that is not !!str, else None. It follows the
    hints of resolve.go: a table lookup, then by the first character a float ('.') or a timestamp, int or float (a
    digit or a sign); any other first character is always a string there."""
    tag = _TABLE.get(value)
    if tag or not value:
        return tag
    first = value[0]
    if first == ".":
        return _FLOAT if _FLOAT_RE.fullmatch(value) else None
    if first in "+-0123456789":
        if _TIMESTAMP_RE.fullmatch(value):
            return _TIMESTAMP
        plain = value.replace("_", "")
        if _INT_RE.fullmatch(plain):
            return _INT
        if _FLOAT_RE.fullmatch(plain):
            return _FLOAT
    return None


class KubeSafeDumper(yaml.SafeDumper):
    """SafeDumper that quotes every string a Kubernetes reader would read as another type (see the module)."""

    def resolve(self, kind: Any, value: Any, implicit: tuple[bool, bool]) -> str:
        tag = super().resolve(kind, value, implicit)
        # The serializer asks with implicit=(True, False) whether the plain form reads back as the node's tag. Any tag
        # but !!str makes the emitter quote a string; a non-string node never resolves to !!str here, so it is untouched.
        if kind is yaml.ScalarNode and implicit[0] and tag == _STR:
            return foreign_tag(value) or tag
        return tag


def dump(doc: Any, **kwargs: Any) -> str:
    return yaml.dump(doc, Dumper=KubeSafeDumper, **kwargs)


def dump_all(docs: Iterable[Any], **kwargs: Any) -> str:
    return yaml.dump_all(docs, Dumper=KubeSafeDumper, **kwargs)


# PyYAML 6.0.2's problems quote the file in a Python repr: a name ("found undefined alias %r", composer.py; "could not
# determine a constructor for the tag %r", constructor.py; "found undefined tag handle %r", parser.py), and a plain scalar
# that starts with * or ! is read as one (YAML 1.2.2, 5.3), so the name can be a value: `token: *hunter2`. Or one character
# ("found character %r that cannot start any token", "..., but found %r", scanner.py). The other quoted words of its problems
# name a token ('<block end>', ':', the tokens' `id`) or are the template's own (expected ' '), and stay. Any other quoted
# text goes, with the ", but found" before it, which leaves go-yaml's own words ("found character that cannot start any
# token"). core/configfile.py cuts the three names the same way for the instance's configuration files.
_KEPT = frozenset({token.id for token in vars(yaml.tokens).values()
                   if isinstance(token, type) and isinstance(getattr(token, "id", None), str)} | {" ", ".", "!", ">"})
_QUOTED = re.compile(r"""(?:,? but (?:found|got))? ?('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")""")
# A UTF-16 surrogate: no Unicode character, so no UTF-8 text holds one.
_SURROGATE = re.compile("[\ud800-\udfff]")
_NO_CHARACTER = "found invalid Unicode character escape code"          # go-yaml's words (scannerc.go)
# The tags that go-yaml resolves a scalar's text to, and so refuses on a text it resolves otherwise (_go_reads).
_GO_TAGS = frozenset({_BOOL, _INT, _FLOAT, _NULL, _TIMESTAMP})
_OFFSET_MINUTES = re.compile(r"[-+][0-9]{2}:([0-9]{2})$")


def _unquoted(problem: str) -> str:
    """A PyYAML problem without the file's words (_QUOTED)."""
    return _QUOTED.sub(lambda m: m[0] if m[1][1:-1] in _KEPT else "", problem)


def _go_reads(tag: str, text: str) -> bool:
    """Whether go-yaml v2 builds this text with this explicit tag. Its resolver must give the tag back, or an integer for a
    float, else it fails: "cannot decode %s `%s` as a %s" (go.yaml.in/yaml/v2 v2.4.2, resolve.go). foreign_tag is that
    resolver, and its timestamp is the shape of go-yaml's time layouts (allowedTimestampFormats, which leave out "2001-12-14
    21:59:43.10 -5"); time.Parse takes an offset of at most 60 minutes ("if mm > 60", Go's time/format.go). An integer is not
    asked its size, as foreign_tag does not: one past 64 bits is a difference that the record lists."""
    found = foreign_tag(text) or _STR
    if tag == _TIMESTAMP:
        offset = _OFFSET_MINUTES.search(text)
        return found == _TIMESTAMP and (offset is None or int(offset[1]) <= 60)
    return found == tag or (tag == _FLOAT and found == _INT)


def _json_name(key: Any, node: yaml.Node) -> str:
    """The name that JSON gives a mapping's key, as sigs.k8s.io/yaml names it (v1.6.0, yaml.go, convertToJSONableObject: a
    string as it is, an int with strconv.Itoa, a bool as "true" or "false"), or a refusal at the key. go-yaml resolves an
    integer past int64 to a uint64, which that function refuses ("unsupported map key of type"), or past uint64 to a float64,
    which it names in float32's spelling; a null or a float key JSON has no name for."""
    if isinstance(key, str):
        return key
    if isinstance(key, bool):                       # before int: bool is a subclass of int
        return "true" if key else "false"
    if isinstance(key, int):
        if -(1 << 63) <= key < 1 << 63:
            return str(key)
        problem = "an integer key past 64 bits, which Kubernetes tooling refuses or names as a float"
    else:
        problem = f"a {'null' if key is None else type(key).__name__} key, which JSON cannot carry"
    raise yaml.constructor.ConstructorError(None, None, problem, node.start_mark)


def _children(node: yaml.Node) -> list[tuple[yaml.Node, int]]:
    """Each child of a node, with 1 when go-yaml decodes the child's own node and 0 when it does not: a merge's key, and the
    sequence a merge takes its sources from, whose items it decodes one by one (decode.go, mapping and merge)."""
    if isinstance(node, yaml.MappingNode):
        return [part for key, value in node.value
                for part in ([(key, 0), (value, 0 if isinstance(value, yaml.SequenceNode) else 1)] if key.tag == _MERGE
                             else [(key, 1), (value, 1)])]
    return [(item, 1) for item in node.value] if isinstance(node, yaml.SequenceNode) else []


def _allowed_alias_ratio(decoded: int) -> float:
    """go-yaml v2's allowedAliasRatio (decode.go): 0.99 up to 400,000 nodes decoded, 0.10 from 4,000,000, linear between."""
    if decoded <= 400_000:
        return 0.99
    if decoded >= 4_000_000:
        return 0.10
    return 0.99 - 0.89 * (decoded - 400_000) / 3_600_000


def _excessive_aliasing(document: yaml.Node) -> bool:
    """Whether go-yaml v2 refuses the document with "document contains excessive aliasing" (decode.go, unmarshal). PyYAML
    shares an alias's node, so reading is cheap, but a body is built with each alias expanded: a 429-byte file of six levels
    of ten aliases made a 58 MB body in 2.1 s, ten times more for each level (measured, #1048's review). go-yaml counts each
    node it decodes (decodeCount: each alias node, and its anchor's node again with everything under it) and those inside an
    alias's expansion (aliasCount), and fails once the second passes 100, the first 1,000, and their ratio
    _allowed_alias_ratio. Counted here in its order, the document's, with an alias's expansion at once: within one, the ratio
    only rises and the allowed ratio only falls, so its end is where go-yaml would fail first."""
    # In document order a node's first place is its anchor's, and each later one an alias (compose_node refused an alias
    # inside its own anchor's node, so the nodes are a DAG).
    aliases: set[tuple[int, int]] = set()          # (parent, index of the child) of each alias
    order: list[tuple[bool, yaml.Node, int]] = []  # (an alias?, node, decoded) as go-yaml meets them, an alias not expanded
    seen: set[int] = set()
    walk: list[tuple[yaml.Node, int, int, int]] = [(document, 0, 0, 1)]
    while walk:
        node, parent, index, counted = walk.pop()
        if id(node) in seen:
            aliases.add((parent, index))
            order.append((True, node, 1))
            continue
        seen.add(id(node))
        order.append((False, node, counted))
        walk.extend((child, id(node), i, c) for i, (child, c) in reversed(list(enumerate(_children(node)))))
    size: dict[int, int] = {}                     # the decodes of a node's expansion: itself, its aliases, all under them
    stack: list[tuple[yaml.Node, bool]] = [(document, False)]
    while stack:
        node, done = stack.pop()
        if id(node) in size:
            continue
        children = _children(node)
        if done:
            size[id(node)] = 1 + sum(size[id(child)] - 1 + counted + ((id(node), i) in aliases)
                                     for i, (child, counted) in enumerate(children))
        else:
            stack.append((node, True))
            stack.extend((child, False) for child, _ in children if id(child) not in size)
    decoded, aliased = 1, 0                       # 1: the document node
    for alias, node, counted in order:
        decoded += 1 + size[id(node)] if alias else counted
        aliased += size[id(node)] if alias else 0
        if aliased > 100 and decoded > 1000 and aliased / decoded > _allowed_alias_ratio(decoded):
            return True
    return False


class Refused(yaml.MarkedYAMLError):
    """A folder file that the reader refuses (load_stream): what is wrong and where, and never the file's text. PyYAML's own
    error prints the file's line at its mark (error.py, Mark.get_snippet), so str() of it put a value next to the mistake into
    the worker's log and a request's note; and some of its problems quote the file (_QUOTED). This one holds the problem
    without the file's words and a mark without the file (no buffer, so no snippet), and str() is problem_at."""

    def __str__(self) -> str:
        return problem_at(self)


def _refused(exc: yaml.YAMLError) -> Refused:
    mark = getattr(exc, "problem_mark", None)
    where = None if mark is None else yaml.Mark(mark.name, mark.index, mark.line, mark.column, None, None)
    return Refused(problem=_unquoted(getattr(exc, "problem", None) or type(exc).__name__), problem_mark=where)


class _KubeSafeLoader(yaml.SafeLoader):
    """SafeLoader whose value that a standard tag cannot construct fails as a YAMLError at that value (#680), and whose
    values are those that Kubernetes reads (#1048, see the module).

    SafeConstructor builds a scalar with Python's own types, and they raise their own errors: construct_yaml_timestamp calls
    datetime.date(year, month, day), so a plain 2026-02-30 raises ValueError "day is out of range for month"; !!int abc
    raises ValueError, !!int '' IndexError, !!bool maybe KeyError, !!timestamp nope AttributeError (PyYAML 6.0.2,
    lib/yaml/constructor.py). None of them is a yaml.YAMLError, so no reader would refuse the file as one that PyYAML cannot
    read.

    Each refusal names the tag's short name or the type and the node's place only: never the value, which is the file's
    text."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self._open: set[str] = set()                # the anchors whose node is being composed

    def scan_flow_scalar(self, style: str) -> yaml.ScalarToken:
        """A quoted scalar, refused when an escape names no character: a surrogate (\\ud800, also two that JSON would pair)
        or a number past U+10FFFF. go-yaml's scanner refuses both ("if (value >= 0xD800 && value <= 0xDFFF) || value >
        0x10FFFF", scannerc.go); PyYAML builds the surrogate, and raises ValueError from chr() past U+10FFFF, no YAMLError."""
        start = self.get_mark()
        try:
            token = super().scan_flow_scalar(style)
        except ValueError:
            raise yaml.scanner.ScannerError(None, None, _NO_CHARACTER, start) from None
        if _SURROGATE.search(token.value):
            raise yaml.scanner.ScannerError(None, None, _NO_CHARACTER, start)
        return token

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        """A node, refused when it is an alias inside the node of its own anchor (`v: &a [*a]`): PyYAML builds a value that
        holds itself, which no JSON can write, and go-yaml refuses it ("anchor '%s' value contains itself", decode.go). An
        alias of a node that is complete is a shared value, as in both."""
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) and event.anchor in self._open:
            raise yaml.composer.ComposerError(None, None, "an alias inside the node of its own anchor, which JSON cannot carry",
                                              event.start_mark)
        if isinstance(event, yaml.AliasEvent) or event.anchor is None:
            return super().compose_node(parent, index)
        self._open.add(event.anchor)
        try:
            return super().compose_node(parent, index)
        finally:
            self._open.discard(event.anchor)

    def compose_scalar_node(self, anchor: str | None) -> yaml.ScalarNode:
        """A scalar, refused when its tag is written (`!!timestamp ...`) and go-yaml would not read its text with that tag
        (_go_reads). The node keeps no sign of whether its tag was written, so it is asked here, from the parser's event."""
        explicit = self.peek_event().tag not in (None, "!")
        node = super().compose_scalar_node(anchor)
        if explicit and node.tag in _GO_TAGS and not _go_reads(node.tag, node.value):
            raise yaml.constructor.ConstructorError(None, None, f"a value that is not a valid {node.tag.rsplit(':', 1)[-1]}",
                                                    node.start_mark)
        return node

    def construct_object(self, node: yaml.Node, deep: bool = False) -> Any:
        try:
            return super().construct_object(node, deep=deep)
        except yaml.YAMLError:
            raise
        except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError):
            raise yaml.constructor.ConstructorError(None, None, f"a value that is not a valid {node.tag.rsplit(':', 1)[-1]}",
                                                    node.start_mark) from None

    def construct_yaml_timestamp(self, node: yaml.Node) -> str:
        """The timestamp's text, as sigs.k8s.io/yaml reads it. Built as PyYAML builds it first, so that a date that does
        not exist (2026-02-30) is still refused as #680 decided."""
        super().construct_yaml_timestamp(node)
        return self.construct_scalar(node)

    def construct_yaml_float(self, node: yaml.Node) -> float:
        value = super().construct_yaml_float(node)
        if not math.isfinite(value):          # .nan, .inf, and a number past float's range such as 1.0e+400
            raise yaml.constructor.ConstructorError(None, None, "a float that is not finite, which JSON cannot carry",
                                                    node.start_mark)
        return value

    def construct_not_json(self, node: yaml.Node) -> Any:
        raise yaml.constructor.ConstructorError(None, None, f"a !!{node.tag.rsplit(':', 1)[-1]} value, which JSON cannot carry",
                                                node.start_mark)

    def flatten_mapping(self, node: yaml.MappingNode) -> None:
        """PyYAML merges the pairs of a merge's source without building the source (`<<: !!set {a: b}`), so its tag went
        unread: a !!set, an !!omap or an unknown tag was merged as a mapping. A source that is not a mapping or a sequence of
        them with no other tag is built here, as any value is, so that its constructor refuses it in its own words."""
        for key_node, value_node in node.value:
            if key_node.tag == _MERGE:
                items = value_node.value if isinstance(value_node, yaml.SequenceNode) and value_node.tag == _SEQ else []
                for source in (value_node, *items):
                    if source.tag not in (_MAP, _SEQ):
                        self.construct_object(source)
        super().flatten_mapping(node)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[str, Any]:
        """A mapping whose keys are the names JSON gives them (_json_name), named before each is inserted: Python's True == 1,
        so {true: a, 1: b} was one key, while go-yaml keeps two and the API server receives "true" and "1". The same key
        twice is the last one, as in both readers, and a merged key yields to the mapping's own (flatten_mapping). A key of
        another type than an earlier one with the same name ({true: a, "true": b}) is refused: go-yaml keeps both, and which
        one sigs.k8s.io/yaml writes depends on Go's map order (measured with its v1.6.0: the second in 28 of 30 runs)."""
        if not isinstance(node, yaml.MappingNode):
            raise yaml.constructor.ConstructorError(None, None, f"expected a mapping node, but found {node.id}",
                                                    node.start_mark)
        self.flatten_mapping(node)
        mapping: dict[str, Any] = {}
        keys: dict[str, tuple[type, Any]] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            name = _json_name(key, key_node)
            if keys.setdefault(name, (type(key), key)) != (type(key), key):
                raise yaml.constructor.ConstructorError(None, None, "a key that JSON names as another key of the mapping",
                                                        key_node.start_mark)
            mapping[name] = self.construct_object(value_node, deep=deep)
        return mapping


_KubeSafeLoader.add_constructor(_TIMESTAMP, _KubeSafeLoader.construct_yaml_timestamp)
_KubeSafeLoader.add_constructor(_FLOAT, _KubeSafeLoader.construct_yaml_float)
for _tag in ("binary", "set", "omap", "pairs"):
    _KubeSafeLoader.add_constructor(f"tag:yaml.org,2002:{_tag}", _KubeSafeLoader.construct_not_json)


def problem_at(exc: yaml.YAMLError) -> str:
    """What a YAMLError says is wrong and where: "<problem> at line L, column C", 1-based, without the file's words
    (_unquoted). For a refusal that a person reads, never PyYAML's own str(exc): a MarkedYAMLError's text quotes the file's
    line at the mark (Mark.get_snippet), and a file's values stay out of answers and notes (#680)."""
    mark = getattr(exc, "problem_mark", None)
    where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark is not None else ""
    return f"{_unquoted(getattr(exc, 'problem', None) or type(exc).__name__)}{where}"


def load_all(text: str | None) -> list[dict[str, Any]]:
    """Every Kubernetes object of a YAML stream, in order: each document that is a mapping. A file may hold one object or
    several. An empty document (a leading or trailing `---`, a comment alone) and a document that is not a mapping are no
    object, so no reader is handed one. Safe loading: only YAML's standard tags, each value as Kubernetes reads it (a
    timestamp is its text, #1048). A stream that is not YAML, or that holds a value its tag cannot construct or that JSON
    cannot carry, or that is nested deeper than Python's stack allows, raises Refused, a yaml.YAMLError."""
    return [d for d in load_stream(text) if isinstance(d, dict)]


def load_stream(text: str | None) -> list[Any]:
    """Every document of a YAML stream that holds something, in order, the ones that are no object kept too: a scalar, a
    sequence, or an explicit `null` (None). For a comparison of a whole file (core/sync.py, written_documents_match), where a
    document that is no object is still a difference. An empty document (a `---` with nothing after it) is left out: PyYAML
    builds None for it as for a written `null`, so it is told apart by its node, which the parser gives no width
    (parser.py process_empty_scalar: "ScalarEvent(None, None, (True, False), '', mark, mark)", PyYAML 6.0.2). The loop is
    PyYAML's own load_all, node by node. Raises Refused as load_all does, `from None`: a traceback prints each chained error,
    and PyYAML's prints the file's line."""
    loader = _KubeSafeLoader(text or "")
    try:
        docs = []
        while loader.check_node():
            node = loader.get_node()
            if _excessive_aliasing(node):
                raise yaml.composer.ComposerError(None, None, "aliases that expand past what Kubernetes tooling reads (go-yaml: "
                                                  "excessive aliasing)", node.start_mark)
            if not (isinstance(node, yaml.ScalarNode) and node.start_mark.index == node.end_mark.index):
                docs.append(loader.construct_document(node))
        return docs
    except yaml.YAMLError as exc:
        raise _refused(exc) from None
    except RecursionError:
        # PyYAML's parser and composer recurse once for each level of nesting, so a file some hundreds of levels deep
        # (measured with PyYAML 6.0.2 on Python 3.12: 500) exhausts the stack. It is the file's state, as a parse error is.
        raise Refused(problem="a document nested deeper than the reader can read") from None
    finally:
        loader.dispose()
