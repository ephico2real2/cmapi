# #1048: an apply builds every body before its first write; a date is sent as its text

Parent: #949 (PR #1040). Found by reviewer 2 of #1040; predates #949.

## What was wrong

A plain date in a document that a change keeps as Git holds it (`reviewed: 2026-01-02` in `serviceaccounts.yaml`) is a
YAML 1.1 timestamp, which PyYAML's safe loader builds as a `datetime.date`. `KubeClient.apply` (`core/clients/kube.py`)
built each body with `json.dumps` at its own write, so `ApplyDelivery.apply_folder` wrote the documents before that one and
then raised `TypeError: Object of type date is not JSON serializable`. `check_plan` (`core/sync.py`, #924) promises that a
plan apply mode cannot finish is "not applied in part"; it checked kinds, namespaces and versions, not the bodies.

Measured on 854132b8 (`tests/service/test_apply_all_or_nothing_1048.py`): the Namespace was written, then the
ServiceAccount raised, on the unit path and on both apply paths end to end (jobs/apply.py, jobs/watch_sync.py). The same
cause had two more faces there: `read_plan` compared a `date` with the live string, so it would never confirm, and a plain
datetime annotation in `namespace.yaml` made `GET .../namespaces/{ns}` answer 500 (`ResponseValidationError`: the view's
annotations are strings).

## What Kubernetes sends for such a value

Primary sources, fetched 2026-12-08:

- sigs.k8s.io/yaml (v1.6.0, the reader of kubectl, Argo CD, kubeconform and the Kyverno CLI; the API server reads an
  apply-patch+yaml body with apimachinery's `util/yaml.Unmarshal`, which calls it: apiserver
  `endpoints/handlers/patch.go`, apimachinery `pkg/util/yaml/decoder.go`; kubeconform, which the plan's validation runs,
  imports it in `pkg/validator/validator.go`, go.mod `sigs.k8s.io/yaml v1.6.0`). `YAMLToJSON`: "Binary data in YAML with the
  !!binary tag is not supported", and "int, bool and float keys are converted to strings implicitly"; any other key is
  `unsupported map key of type` (yaml.go, `convertToJSONableObject`).
- go.yaml.in/yaml/v2 v2.4.2, decode.go, into an `interface{}`: "It looks like a timestamp but for backward compatibility
  reasons we set it as a string, so that code that unmarshals timestamp-like values into interface{} will continue to see a
  string and not a time.Time." `out.Set(reflect.ValueOf(n.value))`: the scalar's text.
- RFC 8259: "Numeric values that cannot be represented in the grammar below (such as Infinity and NaN) are not permitted"
  (section 6); "A name is a string" (section 4).
- PyYAML documentation, "YAML tags and Python types": `!!binary` is `bytes`, `!!timestamp` `datetime.datetime`, `!!omap`
  and `!!pairs` a `list` of pairs, `!!set` a `set`; "SafeLoader(stream) supports only standard YAML tags".
- YAML 1.2.2 (https://yaml.org/spec/1.2.2/), chapter 10: the recommended schemas define `map`, `seq` and `str` (failsafe),
  `null`, `bool`, `int` and `float` (JSON), and "The core schema uses the same tags as the JSON schema". "The JSON schema is
  the lowest common denominator of most modern computer languages and allows parsing JSON files" (10.2). None of them has
  `timestamp`, `binary`, `set`, `omap` or `pairs`: those are YAML 1.1's language-independent types
  (https://yaml.org/type/timestamp.html is the "Timestamp Language-Independent Type for YAML Version 1.1").

Measured with kubectl 1.37.1, `kubectl create --dry-run=client -o json` (the runs are in `workbench/cmapi/notes-1048/kubectl`):

| YAML | PyYAML builds | kubectl sends |
|---|---|---|
| `reviewed: 2026-01-02` | `date` | `"2026-01-02"` |
| `stamp: 2001-12-14t21:59:43.10-05:00` | `datetime` | `"2001-12-14t21:59:43.10-05:00"` |
| `2026-01-02: x` (a key) | `date` key | `"2026-01-02"` |
| `!!timestamp 2026-01-02` | `date` | `"2026-01-02"` |
| `!!binary aGVsbG8=` | `bytes` | `"hello"` |
| `!!set {a, b}` | `set` | `{"a": null, "b": null}` |
| `!!omap [{a: 1}, {b: 2}]`, `!!pairs` | list of tuples (json: `[["a", 1], ...]`) | `[{"a": 1}, {"b": 2}]` |
| `.nan`, `-.inf` | `float` | error: `json: unsupported value: NaN` |
| `~: x` | `None` key (json: `"null"`) | error: `unsupported map key of type` |
| `1.0e+400` | `float` inf (json: `Infinity`) | `"1.0e+400"` (Go's ParseFloat fails, so a string) |
| `1.0: x` | `float` key (json: `"1.0"`) | `"1"` |

## Decision

1. **A timestamp is sent as its text**, the string Kubernetes receives from kubectl and Argo CD. Not refused: kubeconform,
   which the plan's validation runs, reads the same text and accepts it, so a refusal would have made the apply disagree
   with the dry run; and in gitops mode the deliverer applies it as that text. Not `date.isoformat()`: it is not the source
   text for a datetime (`2001-12-14T21:59:43.100000-05:00`).
2. **A value that JSON cannot carry is refused at its place**: `!!binary`, `!!set`, `!!omap`, `!!pairs`, a float that is not
   finite, a null or float key. kubectl refuses `.nan`, `.inf` and the null key; it sends the tagged values without the
   type their tag declares (a set as a mapping of nulls, base64 decoded into text), a float key in Go's float32 spelling, and
   a number past float64's range as its text. Sending another body than kubectl's, or guessing Go's spelling, is the silent difference this issue is about;
   a refusal names the file, the line and the column.
3. **Both live in the folder's one reader** (`core/kube_yaml.py`, `_KubeSafeLoader`), not in the apply alone. The plan's gate
   (`Pipeline._read_folder`, #680) parses every folder file with it, so the dry run refuses with 409 `folder-not-yaml`
   exactly what the apply would refuse, with the same words (`kube_yaml.problem_at`). The confirming read (`read_plan`)
   compares a date's text with the text the API server holds; with a `date` it would never have confirmed a request whose
   Namespace or ServiceAccount carries one.
4. **Every body is built before the first write** (`scoped_documents`: `json.loads(apply_body(doc))` for each document;
   `apply_body` is what `KubeClient.apply` sends, with `allow_nan=False`). `apply_folder` hands the client those bodies. A
   file of a plan stored before this change that the reader now refuses is refused by its path, before the first write.
   So no value of the plan can stop an apply after its first write. That is the whole guarantee: the API server's answer to
   each write is known only when it is made, and Kubernetes has no transaction across objects ("These verbs with single
   resource support have no support for submitting multiple resources together in an ordered or unordered list or
   transaction", [Kubernetes API Concepts, Single resource
   API](https://kubernetes.io/docs/reference/using-api/api-concepts/#single-resource-api), fetched 2026-12-08). A write it
   refuses, or a connection lost, after the first write leaves the writes before it, and the request ends as an apply that
   did not finish (docs/02).

A date that does not exist (`2026-02-30`) is still refused as #680 decided: the timestamp is built by PyYAML first.

## Behaviour that changes

- A plain timestamp anywhere in a folder file is a string to every cmapi reader. A file that cmapi writes again from such a
  value (a kept object moved to its own file, D8) writes it quoted (`'2026-01-02'`), the same string to every reader; a
  datetime keeps its text, where it was rewritten as `2001-12-14 21:59:43.100000-05:00`.
- A folder file with a value of decision 2 is 409 `folder-not-yaml` on a read, a change and a delete of the namespace, as a
  file that does not parse has been since #680. Before, a plan passed and the apply failed or sent another value.

## Not changed here (for the coordinator to file)

PyYAML's YAML 1.1 resolver and go-yaml v2's differ beyond types JSON cannot carry, so for some plain scalars cmapi reads
another value than kubectl does (measured above with the same tools): `y`, `Y`, `n`, `N` (kubectl `true`/`false`, PyYAML a
string), `0o17` (kubectl 15, PyYAML a string), `1:30` (kubectl a string, PyYAML 90), an integer past 64 bits (kubectl a
float64), and `=` (kubectl a string, PyYAML refuses the file). cmapi's writer already quotes each of these when it writes a
string (#355); a person's text in a kept file is read differently.

## Tests

- `tests/core/test_kube_yaml_values_1048.py`: each timestamp form's JSON equals sigs.k8s.io/yaml's (the real Go reader of
  `kube_readers.py`); each value of decision 2 refused at its line and column; every YAML 1.1 implicit form of #355, as a
  value and as a key, is refused or has a JSON body; `read_plan` confirms a date's text; `2026-02-30` still refused.
- `tests/service/test_apply_bodies_first_1048.py` (named `test_apply_all_or_nothing_1048.py` before the review): the half-write through the real `KubeClient` (an `httpx` mock
  transport); each timestamp sent as kubectl sends it; each value of decision 2 refused by `check_plan` and by
  `apply_folder` with the same words, nothing sent; a body that cannot be built refused before the first write whatever
  the reader gives; the dry run and the apply agree on one folder for every case; both apply paths end to end, synced; a
  datetime annotation in `namespace.yaml` keeps its text through a change (on 854132b8 the GET for the etag was 500).

Before (an export of 854132b8 with these two files, `workbench/cmapi/notes-1048/before-final.txt`): core 30 failed, 98 passed; service 29
failed of 29.

The review added, in the same two files: each key against sigs.k8s.io/yaml and through `read_plan`; each explicit tag,
refused or read as go-yaml does; recursive values, merge sources and aliasing against go-yaml; malformed scalars and escapes;
the place without the file's text, in the refusal, `str()` and the traceback; the bodies read by the API server's own reader
(the `cluster` fixture runs the Go reader on each body); the bytes of every body without a character past U+FFFF unchanged;
a write the server refuses midway, at the client and through both apply paths; and a stored plan the reader now refuses,
through the worker. Before and after: see "Review results" below.

## The review of PR #1054

Reviewer 1 (Codex gpt-6.2-astra, xhigh) reported seven findings with their fixes described and regression assertions, and no
code; reviewer 2 (a separate Opus 5.5, xhigh) reproduced each on c410d798, wrote the fixes and the tests, and found one more.
Each source below was read on 2026-12-08: go-yaml v2.4.2 (and v2.4.3, v2.4.4, which the API server and apimachinery pin, with
the same checks), sigs.k8s.io/yaml v1.6.0, apiserver v0.35.1 and apimachinery v0.37.0 from the Go module cache, Go 1.27.4's
`encoding/json` and `time`, RFC 8259 and the Kubernetes API Concepts page. Every reader result was measured with the Go
reader of `tests/core/kube_readers.py`; the probes and their output are in `workbench/cmapi/r2-1054/`.

| # | Finding | On c410d798 (measured) | Decision |
|---|---|---|---|
| 1 | A character past U+FFFF half-writes an apply | `apply_body` wrote the emoji as `"\ud83d\udc08"` (Python's `ensure_ascii`, RFC 8259 section 7: "encoding the UTF-16 surrogate pair"); the API server reads an apply body with go-yaml v2 (apiserver `patch.go`: `newApplyPatcher(p, scope.FieldManager, yaml.Unmarshal, ...)`), whose scanner refuses each surrogate escape: "if (value >= 0xD800 && value <= 0xDFFF) \|\| value > 0x10FFFF" ... "found invalid Unicode character escape code" (`scannerc.go`). The Namespace was written, the ServiceAccount answered 400. The reader also took `"\ud800"`, and `"\U00110000"` raised ValueError | The body writes such a character as its UTF-8 and every other one with `json.dumps`'s escape, so every other body keeps its bytes (a test holds them equal); U+0085, U+2028, U+2029 stay escaped (YAML line breaks) and U+007F to U+009F too (go-yaml's reader: "control characters are not allowed"). Go's encoder sends UTF-8 too ("String values encode as JSON strings coerced to valid UTF-8", `encoding/json`). The reader refuses an escape that names no character, as go-yaml does; `apply_body` refuses a lone surrogate |
| 2 | "All or nothing" claimed more than Kubernetes offers | The record's title, docs/02 and the glossary said an apply writes every document or none | Kubernetes has no transaction across objects: "These verbs with single resource support have no support for submitting multiple resources together in an ordered or unordered list or transaction" ([API Concepts, Single resource API](https://kubernetes.io/docs/reference/using-api/api-concepts/#single-resource-api)). Every claim now says what holds: no value of the plan can stop an apply after its first write; a write the server refuses, or a connection lost, after the first leaves the writes before it, and the request ends as an apply that did not finish (PR path `sync_failed` with "the cluster may hold part of", merged path a wait to `syncTimeout`). Two tests pin it. The test file is renamed `test_apply_bodies_first_1048.py` |
| 3 | Keys lost data and prevented confirmation | `{true: first, 1: second}` was `{True: 'second'}` (Python's `True == 1`); go-yaml keeps both and sigs.k8s.io/yaml names them `"true"` and `"1"` (`strconv.Itoa`, a bool `"true"`). `read_plan` sorted and matched typed keys; a dropped numeric key was never seen live. `9223372036854775808` (a uint64 to go-yaml: "unsupported map key of type") was taken | Each key is named as sigs.k8s.io/yaml names it before it is inserted. A key of another type with an earlier key's name (`{true: a, 'true': b}`) is refused: which one sigs.k8s.io/yaml keeps depends on Go's map order (measured: the second in 28 of 30 runs). The same key twice is the last, as in both; an integer key past 64 bits is refused |
| 4 | Explicit tags passed cmapi and failed Kubernetes tooling | `!!timestamp 2001-12-14 21:59:43.10 -5`, `!!timestamp 2001-12-15T02:59:43.1`, `!!int 1:30`, `!!null not-null` were read; go-yaml: "cannot decode %s `%s` as a %s" (`resolve.go`), and its layouts leave out "2001-12-14 21:59:43.10 -5" (`allowedTimestampFormats`) | An explicit `!!bool`, `!!int`, `!!float`, `!!null` or `!!timestamp` must be one go-yaml reads with that tag (`foreign_tag`, the writer's model of its resolver; a timestamp's offset at most 60 minutes, Go's `time` "if mm > 60"), else it is refused at its place. PyYAML must still build it, so a few that go-yaml takes are refused (`!!timestamp 2026-1-2T1:2:3Z`, `!!bool y`) |
| 5 | Recursive data and tagged merge sources passed the gate | `v: &a [*a]` was a list that holds itself (json.dumps: "Circular reference detected"; go-yaml: "anchor 'a' value contains itself"); `<<: !!set {...}` was merged as a mapping, its tag unread | An alias inside its own anchor's node is refused while composing; a merge source tagged other than `!!map` (or a `!!seq` of them) is built, so its constructor refuses it in its own words |
| 6 | Malformed scalars escaped the refusal type | `!!int ''` and `!!float _` raised IndexError, `"\U00110000"` ValueError | IndexError and ArithmeticError join the constructor's refusals; the scanner's ValueError is "found invalid Unicode character escape code" at the scalar |
| 7 | The file's text reached refusals and job errors | `token: *EXAMPLE_MARKER` gave "found undefined alias 'EXAMPLE_MARKER'" in the 409; a stored plan's previous file that the reader now refuses raised past the refusals of a `:retry` (`_apply_scope`) and of an adoption (`adoption_writes`), and the worker logged and stored `str()` of it: the file's line | The reader raises `Refused`: the problem without the file's words (a Python repr of a name or a character is dropped; token names stay), a mark with no buffer, `str()` that names only the place, raised `from None`. Apply mode's jobs read every stored file first (`check_readable`), so such a file is a refusal that names it |
| — | Missed by reviewer 1: aliases that expand past what go-yaml reads | A 429-byte file of six levels of ten aliases: read in 0.004 s, a 58 MB body in 2.1 s, ten times more for each level; go-yaml refuses it ("document contains excessive aliasing", `decode.go`). The bodies are built before the first write, so a few hundred bytes more exhaust the worker | go-yaml's rule is ported (`_excessive_aliasing`: its counts, its `allowedAliasRatio`), and agrees with go-yaml on 190 trees of lists, mappings and merges |

Not changed here: an explicit `!!int` past 64 bits is still read (go-yaml takes a float64 and refuses the tag); in gitops and
argocd modes a stored plan that the reader now refuses ends the watch as a job error, which now names only the place.

## Review results

Measured on this machine (macOS, Python 3.12.16, PyYAML 6.0.2, Go 1.27.4, PostgreSQL 16 at 127.0.0.1:55432); the outputs are
in `workbench/cmapi/r2-1054/`.

| Run | On c410d798 (an export, with the review's two test files) | With the review's fixes |
|---|---|---|
| `tests/core/test_kube_yaml_values_1048.py` | 49 failed, 149 passed | 198 passed |
| `tests/service/test_apply_bodies_first_1048.py` | 25 failed, 38 passed | 63 passed |
| 41 service files: this PR's, `test_apply_retry_949.py`, the delivery files of #1040's review, `test_yaml_quoting_355_api.py` | | 636 passed |
| `tests/core` | | 1,402 passed, 1 failed, 117 skipped: an alias case written without measuring, replaced by two measured with go-yaml; then the file again, 198 passed |
| The reference-code job's command, `cd examples && PYTHONPATH=src python -m pytest tests -q`, in a venv of `examples/local/requirements.txt` (no structlog) | | 1,404 passed, 117 skipped |
| Portal `tests/api/actions.test.mjs`; `scripts/doc-citations.py --check` | | 8 checks passed; 0 problems |

The lock pins cryptography 50.0.2, which has no wheel for macOS x86_64, so that venv has the lock's other 34 packages by hash
and cryptography 48.0.1; CI installs the lock on Linux. The new core tests import only `kube_yaml`, `plan_read`,
`kube_readers` and the #355 test module, which that job already collects, and run the Go reader that it builds.

## The second review (2166acb7)

Codex's final pass (`workbench/cmapi/review-1054b/export/codex-report.md`) reported five findings; the coordinator ruled it
the last round, edge cases after it to follow-up issues. Each was reproduced on 2166acb7 first (an export, with the new tests
copied in: core 21 failed, 211 passed; service 8 failed, 64 passed), then fixed with the smallest change that closes it.

| | Finding | On 2166acb7 (measured) | Change |
|---|---|---|---|
| A | The client built each request inside the write loop | A removal named with 65,537 letters: both PATCHes sent, then `httpx.InvalidURL: URL too long` at the DELETE (httpx 0.28.1 refuses a URL past 65,536 characters; `r2-1054/probe-a-before.txt`) | `KubeClient.prepare_apply` and `prepare_delete` build a request whole (URL with the cluster's address, query, body) and return the call that sends it; `ApplyDelivery.prepare` runs `check_plan` and builds every PATCH and DELETE of the apply, `deliver` sends them and builds nothing (a test makes httpx's builder fail after `prepare`: every write still goes). Both jobs call `prepare` where they called `check_plan`. The test fakes take the same two methods (`FakeWrites`, `deliverer_mock`) |
| B | The alias guard disagreed with go-yaml and bounded no bytes | `0.99 - 0.89 * (d - 400000) / 3600000` is 0.812 at 1,120,000 decodes, Go's `0.99 - 0.89*(float64(...)/alias_ratio_range)` 0.8119999999999999 ([decode.go, v2.4.2](https://github.com/yaml/go-yaml/blob/v2.4.2/decode.go)); a merge's sources counted first to last, where go-yaml steps backwards ("Step backwards as earlier nodes take precedence"): both orders of one merge decided opposite to go-yaml; 101 copies of a 100 kB string (10 MB) read by go-yaml and by cmapi | Go's order of operations; a merge's sequence counted last first (190 earlier trees still agree); aliases may add at most 3 MiB to a file, the API server's `MaxRequestBodyBytes` (`int64(3 * 1024 * 1024)`, "The limit on the request size that would be accepted and decoded in a write request", apiserver v0.35.1 `pkg/server/config.go`), cmapi's own limit since go-yaml counts nodes: the 10 MB file is refused in 0.11 s (`r2-1054/alias-bytes.txt`) |
| C | The file's text in exceptions, logs and events | The refusal kept PyYAML's error, the file in its mark's buffer, as its `__context__`; an alias named `-` and a tag's non-UTF-8 escape (its byte) were quoted; a control character raised PyYAML's own error before the handler; a Secret whose name is a mapping printed it into the refusal | The refusal is raised past the handler (no `__context__`) with a mark with no buffer; the loader is built inside the handler; a name in PyYAML's problem (alias, tag, tag handle) is cut, and every character the scanner quotes; an object's identity is shown only when it is a scalar (`_shown`). The proof: a folder holding a Secret whose value is a sentinel, as a value, a name that is a mapping, and next to five mistakes; the API's answers, the request's events and the jobs' errors in the database, every log line, and every exception of the reader and the apply's checks with all it chains: the sentinel is in none |
| D | Merges accepted a prohibited tag and changed a retained field | `{<<: !!map [!!set {x}]}` was `{'x': None}`; an alias of a sequence as a merge's source was read (go-yaml: "map merge requires map or sequence of maps as the value"); `{a: explicit, <<: {a: merged}}` kept `explicit`, go-yaml gives `merged` | A merge's source must be a plain mapping or a sequence of them, an alias of a sequence is refused where it is composed, and a key written before a merge that sets it too is refused (go-yaml overwrites it, YAML's merge keeps it) |
| E | Key names right only when both readers resolve the key alike | `{0o17: first, 15: second}` was two keys, go-yaml one (`"15": second`); `!!float 012` was 12.0, go-yaml 10.0; `!!float 9223372036854775808` read, go-yaml refuses | A plain key that go-yaml resolves to another type than PyYAML is refused (a quoted or `!!str` one is read); an explicit `!!float` of an integer text must be a decimal without a leading zero, outside the uint64-only range |

Results on the fixed branch (`workbench/cmapi/r2-1054/after3-*.txt`, `after4-service.txt`): the 1048 tests, core 233 and
service 72, all pass; 45 service files (the 41 above with `test_conc_apply_fence`, `test_live_reads_15`, `test_git_layer`,
`test_crc_environment`) 780 passed and 7 failed, four tests that asserted the old write path or the old refusal text, fixed
to the new ones and rerun with the 1048 file: 126 passed; `tests/core` 1,439 passed, 117 skipped; the reference-code job's
command 1,439 passed, 117 skipped; portal actions 8 passed; doc-citations 0 problems.

Follow-ups, found in this round and not fixed here: a folder file whose object's name is a mapping makes the plan answer 500
(`render/manifests.py`, "unhashable type: 'dict'"; no file text in the log); the API server's answer body (a webhook's message)
and the confirming read's differences (annotation values) reach request notes and logs; plain scalar values that go-yaml
resolves otherwise (`y`, `0o17`, `1:30`) are read as PyYAML reads them, as listed above; an explicit `!!int` past 64 bits is
read; a duplicate anchor is refused where go-yaml rebinds it.

## A mis-measured case (review 3)

CI's reference-code job failed one case on adb210fc: `!!timestamp 2001-12-14t21:59:43.10-05:99`, which the test said
go-yaml refuses, was read by CI's reader. go-yaml reads a timestamp with Go's `time.Parse`, and its range check of an offset
(`if mm > 60 { rangeErrString = "time zone offset minute" }`, `time/format.go`) is in Go 1.23.0 and later and not in
1.22.0 (both fetched from github.com/golang/go, 2026-12-08). CI built the reader with Go 1.22.12 (`yamlread/go.mod`: `go
1.22`); the review measured with Go 1.27.4. Measured with the reader built by each: Go 1.22.12 reads it, Go 1.25.0 and
1.26.10 refuse it; kubectl 1.37.1, built with go1.26.10, refuses it ("cannot decode !!str ... as a !!timestamp") and reads
`-05:60`, as cmapi does. Kubernetes' tools are built with a Go past 1.23 (k8s.io/apiserver v0.35.1 requires go 1.25.0), so
the reader stays as it is and the test's reader is built with that Go: `yamlread/go.mod` says `go 1.25.0`, which setup-go
installs. Every other Go-backed case of the 1048 and #355 tests passes under Go 1.22.12 and 1.26.10 alike (238 of 238 with
1.26.10; 237 with 1.22.12, the one failure this case). The reference-code job's command with Go 1.25.0: 1,439 passed, 117
skipped, every skip "no kyverno on PATH" (no Kyverno CLI on this Mac), none for Go.
