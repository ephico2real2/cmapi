# #1048: an apply writes all of the plan or none; a date is sent as its text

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
- `tests/service/test_apply_all_or_nothing_1048.py`: the half-write through the real `KubeClient` (an `httpx` mock
  transport); each timestamp sent as kubectl sends it; each value of decision 2 refused by `check_plan` and by
  `apply_folder` with the same words, nothing sent; a body that cannot be built refused before the first write whatever
  the reader gives; the dry run and the apply agree on one folder for every case; both apply paths end to end, synced; a
  datetime annotation in `namespace.yaml` keeps its text through a change (on 854132b8 the GET for the etag was 500).

Before (an export of 854132b8 with these two files, `workbench/cmapi/notes-1048/before-final.txt`): core 30 failed, 98 passed; service 29
failed of 29.
