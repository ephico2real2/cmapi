"""One run's offline token minter and read-only public JWKS endpoint."""
import argparse
import json
import os
import ssl
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://issuer.cmapi.svc:8443/realms/loadtest"
JWKS = "https://issuer.cmapi.svc:8443/jwks.json"
AUDIENCE = "cmapi-nonprod"


def mint(directory):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    public.update(kid="loadtest", alg="RS256", use="sig")
    (directory / "jwks.json").write_text(json.dumps({"keys": [public]}))
    now = int(time.time())
    users = {f"viewer-{i}": "viewer" for i in range(20)}
    users.update({f"requester-{i}": "requester" for i in range(20)})
    users.update(requester="requester", approver="approver", operator="operator", admin="admin")
    directory = directory / "users"
    directory.mkdir(mode=0o700)
    for i, (user, role) in enumerate(users.items()):
        group = "approver-platform" if role == "approver" else role
        claims = dict(iss=ISSUER, aud=AUDIENCE, iat=now, nbf=now, exp=now + 4 * 3600,
                      sub=f"loadtest:{user}", preferred_username=user, azp="cmapi-cli",
                      email=f"{user}@ephico2real.com", employee_id=str(1000+i),
                      resource_access={AUDIENCE: {"roles": [f"cmapi-{role}"]}},
                      groups=[f"/cmapi/app-cmapi-rbac-{group}"])
        (directory / user).write_text(jwt.encode(claims, key, algorithm="RS256",
                                                headers={"kid": "loadtest", "typ": "at+jwt"}))


def documents(public):
    return {"/jwks.json": public, "/realms/loadtest/.well-known/openid-configuration":
            json.dumps({"issuer": ISSUER, "jwks_uri": JWKS}).encode()}


def serve(public, cert, key):
    paths = documents(public.read_bytes())

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = paths.get(self.path)
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            # Log only which of the two public documents was read, never caller input.
            print(self.path if self.path in paths else "unexpected issuer request", flush=True)

    server = ThreadingHTTPServer(("", 8443), Handler)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mint").add_argument("directory", type=Path)
    start = commands.add_parser("serve")
    start.add_argument("jwks", type=Path)
    start.add_argument("cert")
    start.add_argument("key")
    args = parser.parse_args()
    if args.command == "mint":
        os.umask(0o077)
        mint(args.directory)
    else:
        serve(args.jwks, args.cert, args.key)
