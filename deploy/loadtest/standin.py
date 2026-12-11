"""A Kubernetes API stand-in for the load test (#92): cluster SEED, whose namespaces are seeded data, not namespaces on a cluster
(#92's limits; the owner's decision 49, "Small API stand-in").

It serves the plan's objects (plan.py) over HTTPS, to a bearer token, and answers only what cmapi's import check, its watch
caches and its pages read:

    GET  /version
    GET  /apis/user.openshift.io/v1/users/~                     404: not OpenShift, so the client asks a SelfSubjectReview
    POST /apis/authentication.k8s.io/v1/selfsubjectreviews     the reader's identity
    GET  /apis/<group>/<version>                               404: a group version it does not serve (discovery)
    GET  /api/v1/{namespaces,resourcequotas,limitranges,nodes} a list, in chunks with limit and continue, or a watch

Anything else is 404 and is counted and logged as unexpected, so a run reports every call the stand-in did not expect.

It follows the Kubernetes API concepts (https://kubernetes.io/docs/reference/using-api/api-concepts/; its source,
kubernetes/website at 8650a2962f18, read 2026-12-10):
- "When retrieving a collection of resources ..., the response from the API server contains a resourceVersion value. The
  client can use that resourceVersion to initiate a watch against the API server." The data never change while the stand-in
  runs, so every list has one resourceVersion, and a watch from it sees no change.
- "A given Kubernetes server will only preserve a historical record of changes for a limited time. ... clients must handle
  the case by recognizing the status code 410 Gone, clearing their local cache, performing a new get or list operation".
  A watch from any other resourceVersion gets a 410 Gone ERROR event, so the client lists again. (A real server starts a
  watch from resourceVersion "0" with synthetic ADDED events; cmapi's WatchCache watches from its list's version only.)
- A BOOKMARK event "is of the type requested by the request, but only includes a .metadata.resourceVersion field", and
  "you shouldn't assume bookmarks are returned at any specific interval". With allowWatchBookmarks=true the stand-in sends
  one every --bookmark-seconds, which keeps a watch cache's last good read current on a cluster that does not change.
- Chunks: "the server will return up to limit resources in the result and include a continue value if there are more
  resources in the collection", and the client continues "until the server returns an empty continue value".

Standard library only. Run: python standin.py --cert server.pem --key server.key --token-file token [--port 6443].
"""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import ssl
import threading
import time
import uuid
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from plan import Plan, run_plan

log = logging.getLogger("standin")

# The identity that cmapi's import check expects of a reader's token (cmapi/core/cluster_tokens.py READER_IDENTITY; a
# service test holds the two equal).
READER_IDENTITY = "system:serviceaccount:cmapi-system:cmapi-reader"
READER_GROUPS = ["system:serviceaccounts", "system:serviceaccounts:cmapi-system", "system:authenticated"]
CREATED = "2025-01-01T00:00:00Z"            # every object's creationTimestamp: before any request of the seeded history
COLLECTIONS = {"namespaces": "Namespace", "resourcequotas": "ResourceQuota", "limitranges": "LimitRange", "nodes": "Node"}
# A list at any resourceVersion is answered with the current data: it is the data of every version the stand-in has had.
LIST_PARAMS = frozenset({"limit", "continue", "resourceVersion"})
WATCH_PARAMS = frozenset({"watch", "resourceVersion", "timeoutSeconds", "allowWatchBookmarks"})
WATCH_SECONDS = 300                         # a watch with no timeoutSeconds: cmapi's KubeClient.watch default
BOOKMARK_SECONDS = 30.0


def status(code: int, reason: str, message: str) -> dict[str, Any]:
    """A metav1.Status, the body of every refusal of the API server."""
    return {"kind": "Status", "apiVersion": "v1", "metadata": {}, "status": "Failure", "message": message, "reason": reason,
            "code": code}


class Store:
    """The plan's objects, with the fields the API server sets, and each collection's whole list encoded once."""

    def __init__(self, plan: Plan):
        revision = 0
        self.items: dict[str, list[dict[str, Any]]] = {}
        for collection, kind in COLLECTIONS.items():
            objects = []
            for obj in plan.objects(kind):
                revision += 1
                meta = obj["metadata"]
                key = f"{kind}/{meta.get('namespace', '')}/{meta['name']}"
                objects.append({"apiVersion": "v1", "kind": kind, **obj,
                                "metadata": {**meta, "uid": str(uuid.uuid5(uuid.NAMESPACE_URL, f"cmapi-standin/{key}")),
                                             "resourceVersion": str(revision), "creationTimestamp": CREATED}})
            self.items[collection] = objects
        # One revision for every collection, as etcd's: the last object's, and 1 for a plan with no object.
        self.resource_version = str(max(revision, 1))
        self.whole = {collection: self.page(collection, 0, None)[0] for collection in COLLECTIONS}

    def page(self, collection: str, start: int, limit: int | None) -> tuple[bytes, int]:
        """The list answer from `start`, at most `limit` items, encoded, and the number of items in it."""
        items = self.items[collection]
        end = len(items) if limit is None else min(start + limit, len(items))
        meta: dict[str, Any] = {"resourceVersion": self.resource_version}
        if end < len(items):
            meta["continue"] = str(end)
        body = {"kind": f"{COLLECTIONS[collection]}List", "apiVersion": "v1", "metadata": meta, "items": items[start:end]}
        return json.dumps(body, separators=(",", ":")).encode(), end - start


class StandIn(ThreadingHTTPServer):
    """The server. `lists` counts the list calls of each collection, `unexpected` holds each call it does not serve."""
    daemon_threads = True

    def __init__(self, address: tuple[str, int], plan: Plan, token: str, tls: ssl.SSLContext, *,
                 bookmark_seconds: float = BOOKMARK_SECONDS):
        if not token or any(ch.isspace() for ch in token):
            raise ValueError("the token file must contain one nonempty bearer token")
        self.store, self.token, self.tls, self.bookmark_seconds = Store(plan), token, tls, bookmark_seconds
        self.lists: Counter[str] = Counter()
        self.unexpected: list[str] = []
        self.stopping = threading.Event()
        self._lock = threading.Lock()
        super().__init__(address, Handler)

    def get_request(self):
        # The TLS handshake runs in the connection's own thread (Handler.setup), not here in the accept loop, so a client
        # that connects and never speaks TLS (a TCP probe) holds only its own thread.
        sock, address = self.socket.accept()
        return self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address

    def handle_error(self, request, client_address) -> None:
        log.warning(json.dumps({"event": "connection_error", "client": client_address[0]}))

    def record_list(self, collection: str) -> None:
        with self._lock:
            self.lists[collection] += 1

    def record_unexpected(self, call: str) -> None:
        call = call.replace(self.token, "[redacted]")
        with self._lock:
            self.unexpected.append(call)
        log.warning(json.dumps({"event": "unexpected_call", "call": call}))

    def close(self) -> None:
        """Ends every watch, then the server."""
        self.stopping.set()
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: StandIn
    timeout = 300                   # an idle keep-alive connection's socket closes after this many seconds

    def setup(self) -> None:
        super().setup()
        self.request.do_handshake()

    def log_message(self, format: str, *args: Any) -> None:   # noqa: A002 - BaseHTTPRequestHandler's own signature
        pass                                                    # each list is logged on its own line; a watch is not

    def __getattr__(self, name: str):
        if name.startswith("do_") and name[3:] == self.command:
            return self._unsupported_method
        raise AttributeError(name)

    def _unsupported_method(self) -> None:
        self.close_connection = True  # The body, if any, has not been consumed.
        if self._authorized():
            self._refuse(self.command, urlsplit(self.path).path)

    def do_GET(self) -> None:
        if not self._authorized():
            return
        url = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        parts = url.path.strip("/").split("/")
        if url.path == "/version":
            self._json(200, {"major": "0", "minor": "0", "gitVersion": "v0.0.0-cmapi-standin", "platform": "linux/amd64"})
        elif url.path == "/apis/user.openshift.io/v1/users/~":
            self._json(404, status(404, "NotFound", "the server could not find the requested resource"))
        elif len(parts) == 3 and parts[0] == "apis":
            self._json(404, status(404, "NotFound", "the server could not find the requested resource"))
        elif len(parts) == 3 and parts[:2] == ["api", "v1"] and parts[2] in COLLECTIONS:
            if query.get("watch") in ("1", "true"):
                self._watch(parts[2], query)
            else:
                self._list(parts[2], query)
        else:
            self._refuse("GET", url.path)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))     # the body, so the connection can be reused
        if not self._authorized():
            return
        path = urlsplit(self.path).path
        if path == "/apis/authentication.k8s.io/v1/selfsubjectreviews":
            self._json(201, {"kind": "SelfSubjectReview", "apiVersion": "authentication.k8s.io/v1", "metadata": {},
                             "status": {"userInfo": {"username": READER_IDENTITY, "groups": READER_GROUPS}}})
        else:
            self._refuse("POST", path)

    def _authorized(self) -> bool:
        sent = self.headers.get("Authorization", "")
        if hmac.compare_digest(sent.encode(), f"Bearer {self.server.token}".encode()):
            return True
        self._json(401, status(401, "Unauthorized", "Unauthorized"))
        return False

    def _refuse(self, method: str, path: str) -> None:
        self.server.record_unexpected(f"{method} {path}")
        self._json(404, status(404, "NotFound", "the server could not find the requested resource"))

    def _list(self, collection: str, query: dict[str, str]) -> None:
        unknown = set(query) - LIST_PARAMS
        if unknown:
            # A selector the stand-in would ignore must not answer as if it held: the caller would read a wrong list.
            self.server.record_unexpected(f"GET /api/v1/{collection} with {sorted(unknown)}")
            self._json(400, status(400, "BadRequest", f"the stand-in does not serve {sorted(unknown)}"))
            return
        store = self.server.store
        try:
            start = int(query.get("continue") or 0)
            limit = int(query["limit"]) if query.get("limit") else None
            if start < 0 or start > len(store.items[collection]) or (limit is not None and limit < 1):
                raise ValueError
        except ValueError:
            self._json(400, status(400, "BadRequest", "invalid limit or continue"))
            return
        began = time.monotonic()
        body, count = (store.whole[collection], len(store.items[collection])) if start == 0 and limit is None \
            else store.page(collection, start, limit)
        self.server.record_list(collection)
        self._send(200, body)
        log.info(json.dumps({"event": "list", "collection": collection, "items": count, "bytes": len(body),
                             "seconds": round(time.monotonic() - began, 4)}))

    def _watch(self, collection: str, query: dict[str, str]) -> None:
        unknown = set(query) - WATCH_PARAMS
        if unknown:
            self.server.record_unexpected(f"GET /api/v1/{collection} watch with {sorted(unknown)}")
            self._json(400, status(400, "BadRequest", f"the stand-in does not serve {sorted(unknown)}"))
            return
        current = self.server.store.resource_version
        try:
            seconds = float(query.get("timeoutSeconds") or WATCH_SECONDS)
        except ValueError:
            self._json(400, status(400, "BadRequest", "invalid timeoutSeconds"))
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            if query.get("resourceVersion") != current:
                self._event("ERROR", status(410, "Expired", f"too old resource version: {query.get('resourceVersion')} "
                                                            f"({current})"))
            else:
                bookmarks = query.get("allowWatchBookmarks") == "true"
                deadline = time.monotonic() + seconds
                while not self.server.stopping.is_set():
                    left = deadline - time.monotonic()
                    if left <= 0 or self.server.stopping.wait(min(self.server.bookmark_seconds, left)):
                        break
                    if bookmarks and time.monotonic() < deadline:
                        self._event("BOOKMARK", {"kind": COLLECTIONS[collection], "apiVersion": "v1",
                                                 "metadata": {"resourceVersion": current}})
            self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True                       # the client went away during the watch

    def _event(self, kind: str, obj: dict[str, Any]) -> None:
        """One watch event: a JSON document on its own line, in its own chunk."""
        data = json.dumps({"type": kind, "object": obj}, separators=(",", ":")).encode() + b"\n"
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def _json(self, code: int, body: dict[str, Any]) -> None:
        self._send(code, json.dumps(body).encode())

    def _send(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


def serve(plan: Plan, token: str, cert: Path, key: Path, *, host: str = "0.0.0.0", port: int = 6443,
          bookmark_seconds: float = BOOKMARK_SECONDS) -> StandIn:
    """The stand-in, bound and not yet serving: the caller runs serve_forever, in a thread or not, and close() ends it."""
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert, key)
    return StandIn((host, port), plan, token, tls, bookmark_seconds=bookmark_seconds)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="The Kubernetes API stand-in of cmapi's load test (#92), cluster SEED.")
    parser.add_argument("--cert", type=Path, required=True, help="the server certificate, PEM")
    parser.add_argument("--key", type=Path, required=True, help="its private key, PEM")
    parser.add_argument("--token-file", type=Path, required=True, help="the file that holds the bearer token to accept")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=6443)
    parser.add_argument("--bookmark-seconds", type=float, default=BOOKMARK_SECONDS)
    parser.add_argument("--run-plan", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    began = time.monotonic()
    plan = run_plan() if args.run_plan else Plan()
    server = serve(plan, args.token_file.read_text().strip(), args.cert, args.key, host=args.host, port=args.port,
                   bookmark_seconds=args.bookmark_seconds)
    log.info(json.dumps({"event": "serving", "port": server.server_address[1], "counts": plan.counts(),
                         "resourceVersion": server.store.resource_version,
                         "listBytes": {c: len(b) for c, b in server.store.whole.items()},
                         "startSeconds": round(time.monotonic() - began, 3)}))
    server.serve_forever()


if __name__ == "__main__":
    main()
