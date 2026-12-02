#!/usr/bin/env python3
"""Generates the cmapi SDK and CLI from the API contract (#28; docs/02, "Generated CLI and SDK").

    python cmapi-sdk/generate.py [--contract cmapi/contract/openapi.json] [--out DIR] [--wheel DIR]

Runs on the generator's own set (cmapi-sdk/requirements.txt, hashed): openapi-python-client writes the typed package
cmapi_sdk from the contract, and this script adds what makes it a versioned, installable SDK with a command line:

- the version is the contract's info.version, which is cmapi's own (cmapi/pyproject.toml): one contract, one SDK version.
  A contract whose version is not cmapi's stops the run, so an SDK never carries a version its API does not;
- the contract itself, as cmapi_sdk/openapi.json, so the SDK says which document it was made from;
- cmapi_sdk/commands.json: one command per operation, the generated function that calls it and its parameters, read from
  the generated code, so a command calls the SDK's own typed function. An operation with no function, or a parameter the
  function does not take, stops the run;
- cmapi_sdk/cli.py (from cmapi-sdk/cli.py) and the console script `cmapi`;
- pyproject.toml, built by setuptools with no build isolation (--wheel), so the build reads nothing outside the lock.

The same contract and the same lock give the same files (tests/service/test_sdk_cli_28.py). Exit 1 on any failure.
"""
from __future__ import annotations

import argparse
import importlib
import inspect
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
PACKAGE = "cmapi_sdk"
METHODS = ("get", "put", "post", "patch", "delete")
# The generated call of each operation: "method": "post", then "url": "/api/v1/...". Read from the source, not run.
CALL = re.compile(r'"method":\s*"(?P<method>[a-z]+)",\s*"url":\s*"(?P<url>[^"]+)"')


def fail(message: str) -> None:
    sys.exit(f"generate.py: {message}")


def cmapi_version() -> str:
    match = re.search(r'^version = "([^"]+)"$', (ROOT / "cmapi/pyproject.toml").read_text(), re.M)
    if not match:
        fail("no version in cmapi/pyproject.toml")
    return match.group(1)


def template_key(url: str) -> str:
    """/api/v1/clusters/{cluster_id}/namespaces and the same path with any parameter names: one key."""
    return re.sub(r"\{[^}]+\}", "{}", url)


def run_generator(contract: pathlib.Path, version: str, package_dir: pathlib.Path) -> None:
    config = yaml_config(version)
    with tempfile.TemporaryDirectory() as tmp:
        cfg = pathlib.Path(tmp) / "generator.yaml"
        cfg.write_text(config)
        # The post hooks call ruff, which the generator's set installs beside this interpreter.
        # RUFF_NO_CACHE: no .ruff_cache is left in the package.
        env = dict(os.environ, PATH=f"{pathlib.Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}",
                   RUFF_NO_CACHE="true")
        done = subprocess.run(
            [sys.executable, "-m", "openapi_python_client", "generate", "--path", str(contract), "--output-path", str(package_dir),
             "--meta", "none", "--config", str(cfg), "--fail-on-warning"],
            capture_output=True, text=True, env=env)
        if done.returncode != 0:
            fail(f"openapi-python-client failed:\n{done.stdout}{done.stderr}")


def yaml_config(version: str) -> str:
    # generator.yaml is plain YAML of scalars and a list; the version is appended as one more scalar.
    return (HERE / "generator.yaml").read_text() + f'package_version_override: "{version}"\n'


def snake(name: str) -> str:
    """The parameter's name as the generator writes it in the function's signature (its PythonIdentifier, default prefix)."""
    from openapi_python_client.strings import PythonIdentifier

    return str(PythonIdentifier(name, prefix="field_"))


def commands(spec: dict, out: pathlib.Path) -> list[dict]:
    """One entry per operation: the command, the generated module and the parameters as the function names them."""
    calls: dict[tuple[str, str], str] = {}
    for module in sorted((out / PACKAGE / "api").rglob("*.py")):
        match = CALL.search(module.read_text())
        if match:
            dotted = ".".join(module.relative_to(out).with_suffix("").parts)
            key = (match["method"], template_key(match["url"]))
            if key in calls:
                fail(f"two generated functions call {key}: {calls[key]} and {dotted}")
            calls[key] = dotted
    sys.path.insert(0, str(out))
    # Imported only to read signatures: no __pycache__ is left in the tree that becomes the wheel.
    writes_bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        entries = []
        for path, item in spec["paths"].items():
            for method in METHODS:
                op = item.get(method)
                if op is None:
                    continue
                dotted = calls.get((method, template_key(path)))
                if dotted is None:
                    fail(f"no generated function for {method.upper()} {path} ({op['operationId']})")
                taken = inspect.signature(importlib.import_module(dotted).sync_detailed).parameters
                params = []
                for p in op.get("parameters", []):
                    python = snake(p["name"])
                    if python not in taken:
                        fail(f"{op['operationId']}: the generated function takes no {python} for parameter {p['name']}")
                    schema = p.get("schema", {})
                    params.append({
                        "name": p["name"], "in": p["in"], "python": python, "required": bool(p.get("required")),
                        "type": scalar_type(schema), "description": first_line(p.get("description", "")),
                    })
                body = op.get("requestBody")
                if body is not None and "body" not in taken:
                    fail(f"{op['operationId']}: the generated function takes no body")
                entries.append({
                    "command": op["operationId"].replace("_", "-"), "operationId": op["operationId"], "module": dotted,
                    "method": method.upper(), "path": path, "summary": op.get("summary", ""),
                    "permission": op.get("x-cmapi-permission"), "params": params,
                    "body": None if body is None else {"required": bool(body.get("required"))},
                })
        return sorted(entries, key=lambda e: e["command"])
    finally:
        sys.dont_write_bytecode = writes_bytecode
        sys.path.remove(str(out))
        for name in [m for m in sys.modules if m == PACKAGE or m.startswith(PACKAGE + ".")]:
            del sys.modules[name]


def scalar_type(schema: dict) -> str:
    """The CLI's conversion for a parameter: integer, number, boolean or string (anyOf with null counts as its other type)."""
    types = [schema.get("type")] + [s.get("type") for s in schema.get("anyOf", [])]
    for t in ("integer", "number", "boolean", "array"):
        if t in types:
            return t
    return "string"


def first_line(text: str) -> str:
    return text.strip().split("\n", 1)[0]


# The first words of a generated pyproject.toml: what marks a folder as this script's own, which it may replace.
GENERATED = "# Generated by cmapi-sdk/generate.py"
PYPROJECT = GENERATED + """ from the cmapi API contract, info.version {version}. Do not edit: generate again.
[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
name = "cmapi-sdk"
version = "{version}"
description = "The cmapi API's Python SDK and its command line, cmapi, generated from the API contract {version}"
requires-python = ">=3.11"
dependencies = [{dependencies}]

[project.scripts]
cmapi = "cmapi_sdk.cli:main"

[tool.setuptools.packages.find]
include = ["cmapi_sdk*"]

[tool.setuptools.package-data]
cmapi_sdk = ["py.typed", "openapi.json", "commands.json"]
"""


def runtime_dependencies() -> str:
    """The generated code's two imports, httpx2 and attrs, from the versions in the generator's lock up to the next major."""
    from importlib.metadata import version

    deps = [f"httpx2>={version('httpx2')},<3", f"attrs>={version('attrs')},<{int(version('attrs').split('.')[0]) + 1}"]
    return ", ".join(json.dumps(d) for d in deps)


def earlier_generation(out: pathlib.Path) -> bool:
    marker = out / "pyproject.toml"
    return marker.is_file() and marker.read_text().startswith(GENERATED)


def generate(contract: pathlib.Path, out: pathlib.Path) -> str:
    spec = json.loads(contract.read_text())
    version = spec["info"]["version"]
    if version != cmapi_version():
        fail(f"the contract is version {version}, cmapi is {cmapi_version()}: write the contract again (cmapi/contract/README.md)")
    out.mkdir(parents=True)
    run_generator(contract, version, out / PACKAGE)
    # attrs' default repr prints every field, so repr(AuthenticatedClient) would print the token, and a traceback tool that shows
    # locals (pytest, Sentry) would log it. Both classes carry headers; neither gets a field repr.
    client_module = out / PACKAGE / "client.py"
    source = client_module.read_text()
    for name in ("Client", "AuthenticatedClient"):
        declaration = f"@define\nclass {name}:"
        if source.count(declaration) != 1:
            fail(f"cmapi_sdk/client.py does not declare {name} as '@define' then 'class {name}:': the generator changed")
        source = source.replace(declaration, f"@define(repr=False)\nclass {name}:")
    client_module.write_text(source)
    shutil.copyfile(contract, out / PACKAGE / "openapi.json")
    shutil.copyfile(HERE / "cli.py", out / PACKAGE / "cli.py")
    table = commands(spec, out)
    (out / PACKAGE / "commands.json").write_text(json.dumps(table, indent=1, sort_keys=True) + "\n")
    (out / PACKAGE / "py.typed").touch()
    (out / "pyproject.toml").write_text(PYPROJECT.format(version=version, dependencies=runtime_dependencies()))
    (out / "README.md").write_text(
        f"# cmapi-sdk {version}\n\nGenerated from the cmapi API contract {version} by cmapi-sdk/generate.py. "
        "See cmapi-sdk/README.md in the cmapi repository.\n")
    return version


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--contract", type=pathlib.Path, default=ROOT / "cmapi/contract/openapi.json")
    parser.add_argument("--out", type=pathlib.Path, default=HERE / "build/cmapi-sdk")
    parser.add_argument("--wheel", type=pathlib.Path, help="also build the wheel into this folder")
    args = parser.parse_args()
    out = args.out.resolve()
    # It deletes what it replaces, so only what it wrote, as deploy/render.sh does: a mistyped --out must not take a directory
    # with it. Built beside --out and renamed into place, so a failed generation leaves the last good one untouched.
    if out.exists() and not (out.is_dir() and (not any(out.iterdir()) or earlier_generation(out))):
        fail(f"{out} exists and is not an earlier generation (no pyproject.toml that starts '{GENERATED}'); not replacing it")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        staged = pathlib.Path(tmp) / "sdk"
        version = generate(args.contract.resolve(), staged)
        if out.exists():
            shutil.rmtree(out)
        staged.rename(out)
    print(f"generated cmapi-sdk {version} in {args.out}")
    if args.wheel:
        # From a copy: setuptools writes build/ and an .egg-info beside the sources, and the generated tree stays as generated.
        with tempfile.TemporaryDirectory() as tmp:
            source = pathlib.Path(tmp) / "cmapi-sdk"
            shutil.copytree(out, source)
            done = subprocess.run([sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation", "--quiet",
                                   "--wheel-dir", str(args.wheel.resolve()), str(source)], capture_output=True, text=True)
        if done.returncode != 0:
            fail(f"the wheel did not build:\n{done.stdout}{done.stderr}")
        print(f"built {', '.join(p.name for p in sorted(args.wheel.glob('cmapi_sdk-*.whl')))} in {args.wheel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
