# cmapi-sdk: the Python SDK and the `cmapi` command line

Generated from the API contract, `cmapi/contract/openapi.json`, by [openapi-python-client](https://github.com/openapi-generators/openapi-python-client)
0.30.0, the generator docs/02 names ("Generated CLI and SDK": "openapi-python-client from /openapi.json, published with each
release"). Nothing generated is committed: the same contract and the same lock give the same files, so the SDK is rebuilt
from the contract wherever it is needed. Why this generator and how it is versioned:
[`docs/reviews/2026-12-02-helm/README.md`](../docs/reviews/2026-12-02-helm/README.md).

| File | What |
|---|---|
| `generate.py` | Generates the package `cmapi_sdk` and adds the contract, the command table, the CLI and `pyproject.toml`; `--wheel` builds the wheel |
| `cli.py` | The command line, copied into the package as `cmapi_sdk/cli.py` |
| `generator.yaml` | The generator's configuration |
| `requirements.in`, `requirements.txt` | The generator's set, locked with hashes by `cmapi/lock.sh` and audited by `cmapi/audit.sh` |

## Versioned with the contract

The SDK's version is the contract's `info.version`, which is cmapi's own (`cmapi/pyproject.toml`); `generate.py` refuses a
contract whose version is not cmapi's. The package carries the contract it was made from (`cmapi_sdk/openapi.json`), and
`cmapi --version` prints it. A release attaches the wheel that CI's `sdk` job builds from the released contract
(`cmapi/contract/README.md`, "Release a version"). `cmapi/tests/service/test_sdk_cli_28.py` proves each of these, and that the
CLI calls a running cmapi.

## Generate and install

`--out` is replaced whole, and only when it is empty or an earlier generation: `generate.py` refuses any other folder, so a
mistyped path deletes nothing.

```sh
python3.12 -m venv .venv-sdk
cmapi/locked-pip.sh .venv-sdk/bin/python
.venv-sdk/bin/python -m pip install --require-hashes --no-deps --only-binary :all: -r cmapi-sdk/requirements.txt
.venv-sdk/bin/python cmapi-sdk/generate.py --out cmapi-sdk/build/cmapi-sdk --wheel cmapi-sdk/build/wheels
pip install cmapi-sdk/build/wheels/cmapi_sdk-<version>-py3-none-any.whl
```

An instance whose `metadata-keys.yaml` differs from the reference file serves its own `labels` and `annotations` schema
(docs/18): for a client of that instance, generate from its `/openapi.json` with `--contract`.

## The SDK

```python
from cmapi_sdk import AuthenticatedClient
from cmapi_sdk.api.namespaces import namespaces_list_namespaces

with AuthenticatedClient(base_url="https://cmapi-nonprod.ephico2real.com", token=token) as client:
    page = namespaces_list_namespaces.sync(client=client, cluster_id="CRC")
```

One module per operation under `cmapi_sdk.api.<tag>`, each with `sync`, `sync_detailed`, `asyncio` and `asyncio_detailed`;
the models under `cmapi_sdk.models`.

## The command line

```sh
export CMAPI_URL=https://cmapi-nonprod.ephico2real.com
export CMAPI_TOKEN=...                                  # a Keycloak access token for the instance's audience (docs/15)
cmapi commands                                          # one command per operation: method, path, summary
cmapi namespaces-create-namespace --help                # its parameters, from the contract
cmapi namespaces-create-namespace --cluster-id CRC --dry-run true --body ns.json
cmapi --include namespaces-get-namespace --cluster-id CRC --ns payments-dev    # status and headers (the ETag) on stderr
```

The answer goes to stdout and the exit is 0; a problem (RFC 9457) goes to stderr and the exit is 1; a usage error exits 2.
A write that takes an Idempotency-Key gets a new one when none is given, printed on stderr: send the same call with
`--idempotency-key <it>` to retry it safely. TLS is always verified; `--ca-file` adds a CA.

Not built: `cmapi login`, the device authorization grant with the offline token in the OS keychain that docs/02 designs
(#892). Until it is, the token comes from `CMAPI_TOKEN` or `--token`.
