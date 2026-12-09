#!/usr/bin/env python3
"""deploy/kind-import/import-secret.py: reads a TokenRequest token on stdin and prints an import Secret of docs/02's contract as JSON
on stdout, for `oc apply -f -`. Both the CRC and kind import writers use this format, for each of a cluster's two imports:
  the reader's (docs/02, "How the connection reaches the hub"): the connection and a token of cmapi-system/cmapi-reader;
  with --issuer, the token issuer's (docs/02, "The token issuer"; #24, #895): a token of cmapi-system/cmapi-issuer and nothing
  else. cmapi sends it only to the apiUrl and TLS trust of the cluster's reader import, so it carries no connection of its own.
The token goes from kubectl to oc through pipes only: never an argument, a file or a log line. Prints nothing else.
Usage: kubectl create token cmapi-reader ... | import-secret.py CLUSTER_ID API_URL CA_FILE [TLS_SERVER_NAME] [--namespace NAMESPACE] | oc apply --server-side -f -
       kubectl create token cmapi-issuer ... | import-secret.py --issuer CLUSTER_ID [--namespace NAMESPACE] | oc apply --server-side -f -
TLS_SERVER_NAME is the import's tlsServerName (#434): the name cmapi checks the certificate against instead of API_URL's host.
A cmapi before #434 ignores the field, so the Secret works with either."""
import argparse
import base64, datetime, json, os, re, ssl, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cmapi/src"))
from cmapi.core.cluster_tokens import ISSUER_IDENTITY, MIN_WINDOW, READER_IDENTITY, ReaderGrant, TokenPolicy

# CLUSTER_ID_PATTERN of cmapi/src/cmapi/core/models.py, which needs pydantic, so this script keeps a copy that
# tests/service/test_cluster_id_1030.py holds equal to it: 2 to 63 characters, ending with a letter or digit (#1030).
CLUSTER_ID_PATTERN = r"^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$"


# Copied from ReaderGrant.renewal_time in cmapi/src/cmapi/core/cluster_tokens.py (source of truth); the case table tests both.
def renewal_time(grant: ReaderGrant, policy: TokenPolicy) -> float:
    lifetime = grant.expires - grant.issued
    deadline = grant.expires - policy.window(lifetime)  # Start with the wanted window before expiry.
    deadline = max(deadline, grant.issued + lifetime / 2)  # Never renew before halfway through the grant.
    deadline = min(deadline, grant.expires - MIN_WINDOW)  # Leave at least ten minutes for relists and the scan delay.
    return deadline


values = {"duration": os.environ.get("CMAPI_TOKEN_DURATION", "7d")}
try:
    if "CMAPI_TOKEN_RENEW_BEFORE" in os.environ:
        values["renewBefore"] = os.environ["CMAPI_TOKEN_RENEW_BEFORE"]
    if "CMAPI_TOKEN_RENEW_BEFORE_PERCENTAGE" in os.environ:
        values["renewBeforePercentage"] = int(os.environ["CMAPI_TOKEN_RENEW_BEFORE_PERCENTAGE"])
    policy = TokenPolicy().override(values)
except ValueError as exc:
    sys.exit(f"invalid token policy: {exc}")
if sys.argv[1:] == ["--request-duration"]:
    # kubectl and oc accept hours or seconds, but not days.
    print(f"{policy.duration // 3600}h" if policy.duration % 3600 == 0 else f"{policy.duration}s")
    sys.exit(0)

parser = argparse.ArgumentParser()
parser.add_argument("cluster_id")
parser.add_argument("api_url", nargs="?")
parser.add_argument("ca_file", nargs="?")
parser.add_argument("server_name", nargs="?")
parser.add_argument("--issuer", action="store_true", help="the token issuer's import: a token of cmapi-system/cmapi-issuer alone")
parser.add_argument("--namespace", default="cmapi-imports")
parser.add_argument("--resource-version")
args = parser.parse_args()
cluster_id, api_url, ca_file, server_name = args.cluster_id, args.api_url, args.ca_file, args.server_name
# Both refused before stdin is read. An issuer import's connection would be one that cmapi never reads (docs/02 "The token issuer").
if args.issuer and api_url is not None:
    parser.error("--issuer takes no API_URL, CA_FILE or TLS_SERVER_NAME: the issuer's calls use the cluster's reader import")
if not args.issuer and ca_file is None:
    parser.error("the reader's import needs CLUSTER_ID API_URL CA_FILE")
if not re.fullmatch(CLUSTER_ID_PATTERN, cluster_id):
    sys.exit(f"cluster id {cluster_id!r} is not a cluster ID: {CLUSTER_ID_PATTERN} (docs/02 ClusterId)")
token = sys.stdin.read().strip()
try:
    # The subject is checked as the API checks it before it sends the issuer's token (plugins/sa_tokens), so a reader's token
    # never becomes the issuer's import, nor the issuer's the reader's.
    grant = ReaderGrant.parse(token, ISSUER_IDENTITY if args.issuer else READER_IDENTITY)
    grant.check_new(policy, time.time())
except ValueError as exc:
    sys.exit(str(exc))
renew_at = renewal_time(grant, policy)
expires = datetime.datetime.fromtimestamp(grant.expires, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
b64 = lambda s: base64.b64encode(s.encode()).decode()
if args.issuer:
    # The label value is core/registry.py's ISSUER_SECRET_TYPE. Discovery lists secret-type=cluster only, so this is never a cluster.
    prefix, secret_type, data = "cmapi-issuer-", "token-issuer", {"token": b64(token)}
else:
    with open(ca_file) as source:
        ca = source.read()
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=ca)
    except (ssl.SSLError, ValueError):
        sys.exit("cannot load the API CA bundle")
    prefix, secret_type = "cmapi-cluster-", "cluster"
    data = {"apiUrl": b64(api_url), "token": b64(token), "caData": b64(ca), "insecure": b64("false"),
            **({"tlsServerName": b64(server_name)} if server_name else {})}
print(json.dumps({
    "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
    "metadata": {
        "name": prefix + cluster_id.lower().replace("_", "-"), "namespace": args.namespace,
        **({"resourceVersion": args.resource_version} if args.resource_version else {}),
        "labels": {"cmapi.net/secret-type": secret_type, "cmapi.net/cluster-id": cluster_id, "app.kubernetes.io/part-of": "cmapi"},
        # The worker's token_renew renews an import only when the baseline wrote it, and only when this expiry is the token's.
        "annotations": {"cmapi.net/managed-by": "cluster-baseline", "cmapi.net/token-expires-at": expires}},
    "data": data}))
rotate = datetime.datetime.fromtimestamp(renew_at, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
what = "token-issuer import Secret" if args.issuer else "import Secret"
print(f"{what} for {cluster_id}: the token expires {expires}; automatic renewal due {rotate}", file=sys.stderr)
