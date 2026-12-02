"""cmapi: the command line of the cmapi API, one command per operation of the contract this SDK was generated from.

    cmapi [--url URL] [--token TOKEN] [--ca-file PEM] [--include] <command> [--<parameter> VALUE ...] [--body FILE|-]
    cmapi commands                 every command, its method, path and summary
    cmapi <command> --help         its parameters, from the contract

Each command calls the SDK's generated function for its operation, so the CLI and the SDK send the same request. The token
is a Keycloak access token for the instance's audience (docs/15); CMAPI_URL and CMAPI_TOKEN stand in for --url and --token,
so a token need not be on a command line. TLS is always verified: --ca-file adds a CA, nothing turns verification off.
A write that takes an Idempotency-Key gets a new one when none is given, printed on stderr, so the same call can be sent
again safely (docs/04, "Rules for each call"). The answer goes to stdout; a problem (RFC 9457) to stderr, with exit 1.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import ssl
import sys
import typing
import uuid
from importlib import resources

from .client import AuthenticatedClient, Client

EXIT_PROBLEM = 1
EXIT_USAGE = 2


def _load(name: str) -> typing.Any:
    return json.loads(resources.files(__package__).joinpath(name).read_text())


def contract_version() -> str:
    return _load("openapi.json")["info"]["version"]


def _boolean(text: str) -> bool:
    lowered = text.lower()
    if lowered in ("true", "1", "yes"):
        return True
    if lowered in ("false", "0", "no"):
        return False
    raise argparse.ArgumentTypeError(f"not a boolean: {text!r} (true or false)")


CONVERT = {"integer": int, "number": float, "boolean": _boolean, "string": str, "array": str}


def _option(param: dict) -> str:
    return "--" + param["python"].replace("_", "-")


def parser(table: list[dict]) -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="cmapi", description="The cmapi API from the command line.")
    top.add_argument("--version", action="version", version=f"cmapi-sdk {contract_version()}")
    top.add_argument("--url", default=os.environ.get("CMAPI_URL"), help="the instance's address (CMAPI_URL)")
    top.add_argument("--token", default=os.environ.get("CMAPI_TOKEN"), help="a Keycloak access token (CMAPI_TOKEN)")
    top.add_argument("--ca-file", help="a PEM file of CAs to trust beside the system's")
    top.add_argument("--timeout", type=float, default=60.0, help="seconds to wait for the answer (60)")
    top.add_argument("--include", action="store_true", help="print the status and the response headers on stderr")
    sub = top.add_subparsers(dest="command", metavar="<command>", required=True)
    sub.add_parser("commands", help="list every command")
    for entry in table:
        cmd = sub.add_parser(entry["command"], help=entry["summary"],
                             description=f"{entry['method']} {entry['path']}. {entry['summary']}"
                             + (f" Requires {entry['permission']}." if entry.get("permission") else ""))
        for param in entry["params"]:
            kind = param["type"]
            cmd.add_argument(_option(param), dest=param["python"], required=param["required"],
                             type=CONVERT[kind], action="append" if kind == "array" else "store",
                             help=f"({param['in']}) {param['description']}")
        if entry["body"] is not None:
            cmd.add_argument("--body", required=entry["body"]["required"],
                             help="the request body: a JSON file, or - for stdin")
    return top


def _body_model(function: typing.Callable) -> typing.Any:
    """The generated model class the function's body parameter takes."""
    hint = typing.get_type_hints(function)["body"]
    for candidate in (hint, *typing.get_args(hint)):
        if hasattr(candidate, "from_dict"):
            return candidate
    raise TypeError(f"the body of {function.__module__} is {hint}, which has no from_dict")


def _read_body(source: str) -> typing.Any:
    text = sys.stdin.read() if source == "-" else open(source, encoding="utf-8").read()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"cmapi: the body is not JSON: {exc}") from None


def _client(args: argparse.Namespace) -> Client | AuthenticatedClient:
    if not args.url:
        raise SystemExit("cmapi: --url or CMAPI_URL is required")
    verify: bool | ssl.SSLContext = True
    if args.ca_file:
        verify = ssl.create_default_context()
        verify.load_verify_locations(args.ca_file)
    common = {"base_url": args.url.rstrip("/"), "verify_ssl": verify, "timeout": _timeout(args.timeout),
              "raise_on_unexpected_status": False}
    if args.token:
        return AuthenticatedClient(token=args.token, **common)
    return Client(**common)


def _timeout(seconds: float) -> typing.Any:
    import httpx2

    return httpx2.Timeout(seconds)


def call(entry: dict, args: argparse.Namespace) -> int:
    function = importlib.import_module(entry["module"]).sync_detailed
    kwargs: dict[str, typing.Any] = {}
    for param in entry["params"]:
        value = getattr(args, param["python"])
        if value is None and param["name"] == "Idempotency-Key":
            value = str(uuid.uuid4())
            print(f"Idempotency-Key: {value} (send the same call with --idempotency-key {value} to retry it safely)",
                  file=sys.stderr)
        if value is not None:
            kwargs[param["python"]] = value
    if entry["body"] is not None and args.body is not None:
        kwargs["body"] = _body_model(function).from_dict(_read_body(args.body))
    with _client(args) as client:
        response = function(client=client, **kwargs)
    if args.include:
        print(f"HTTP {int(response.status_code)}", file=sys.stderr)
        for name, value in response.headers.items():
            print(f"{name}: {value}", file=sys.stderr)
    text = response.content.decode("utf-8", errors="replace")
    try:
        text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except ValueError:
        pass
    ok = 200 <= int(response.status_code) < 400
    if text:
        print(text, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else EXIT_PROBLEM


def main(argv: list[str] | None = None) -> int:
    table = _load("commands.json")
    args = parser(table).parse_args(argv)
    if args.command == "commands":
        width = max(len(e["command"]) for e in table)
        for entry in table:
            print(f"{entry['command']:<{width}}  {entry['method']:<6} {entry['path']}  {entry['summary']}")
        return 0
    entry = next(e for e in table if e["command"] == args.command)
    return call(entry, args)


if __name__ == "__main__":
    sys.exit(main())
