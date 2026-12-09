#!/usr/bin/env python3
"""Compare the worker policy and the script's printed deadline using one named case table (stdlib only), for the reader's import
and the token issuer's (--issuer, #895), which the worker renews with the same policy (jobs/token_renew.py)."""
import base64
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cmapi/src"))
from cmapi.core.cluster_tokens import ISSUER_IDENTITY, ReaderGrant, READER_IDENTITY, TokenPolicy


def main():
    ca_file = sys.argv[1]
    cases = json.loads((ROOT / "deploy/tests/token-renewal-cases.json").read_text())
    for case in cases:
        values = case["values"]
        env = {k: v for k, v in os.environ.items() if not k.startswith("CMAPI_TOKEN_")}
        for key, variable in (("duration", "CMAPI_TOKEN_DURATION"), ("renewBefore", "CMAPI_TOKEN_RENEW_BEFORE"),
                              ("renewBeforePercentage", "CMAPI_TOKEN_RENEW_BEFORE_PERCENTAGE")):
            if key in values:
                env[variable] = str(values[key])
        for identity, kind in ((READER_IDENTITY, "reader"), (ISSUER_IDENTITY, "issuer")):
            check(case, values, env, identity, kind, ca_file)


def check(case, values, env, identity, kind, ca_file):
    issued = int(time.time())
    expires = issued + case["lifetime"]
    payload = json.dumps({"sub": identity, "iat": issued, "exp": expires}).encode()
    token = "stub." + base64.urlsafe_b64encode(payload).decode().rstrip("=") + ".synthetic"
    if "error" in case:
        try:
            TokenPolicy().override(values)
        except ValueError as exc:
            assert case["error"] in str(exc), case["name"]
        else:
            raise AssertionError(case["name"] + ": worker accepted invalid policy")
        # Validation must refuse before reading stdin, requesting a token or writing a Secret.
        args = ["--request-duration"]
    else:
        policy = TokenPolicy().override(values)
        deadline = ReaderGrant(issued, expires).renewal_time(policy)
        assert math.isclose(deadline - issued, case["deadline"], abs_tol=0.000001), case["name"]
        args = ["--issuer", "TEST"] if kind == "issuer" else ["TEST", "https://reader.invalid", ca_file]
    result = subprocess.run([sys.executable, str(ROOT / "deploy/kind-import/import-secret.py"), *args],
                            input=token, text=True, capture_output=True, env=env)
    if "error" in case:
        assert result.returncode != 0 and not result.stdout, case["name"]
        assert case["error"] in result.stderr, case["name"]
    else:
        assert result.returncode == 0, case["name"] + ": " + result.stderr
        printed = datetime.fromtimestamp(deadline, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        # The expiry the worker checks against the token before it renews (jobs/token_renew.py), on both imports.
        stamp = datetime.fromtimestamp(expires, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        # This one line and nothing else: a token, or anything of it, before it would be in the log (#895's review, finding 7).
        what = "token-issuer import Secret" if kind == "issuer" else "import Secret"
        assert result.stderr == f"{what} for TEST: the token expires {stamp}; automatic renewal due {printed}\n", case["name"]
        secret = json.loads(result.stdout)
        assert secret["kind"] == "Secret", case["name"]
        assert secret["metadata"]["annotations"] == {"cmapi.net/managed-by": "cluster-baseline", "cmapi.net/token-expires-at": stamp}
        want = "token-issuer" if kind == "issuer" else "cluster"
        assert secret["metadata"]["labels"]["cmapi.net/secret-type"] == want, case["name"]
    print(f"  ok   renewal rule, {kind}: " + case["name"])


if __name__ == "__main__":
    main()
