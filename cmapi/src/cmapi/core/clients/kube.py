"""The Kubernetes API client and the watch cache (docs/01, "Reads are live").

KubeClient speaks to one cluster's API over HTTPS with that cluster's imported token, verified in the cluster's trust mode
(core/clients/trust.py, #434).
Every call is counted in cmapi_cluster_api_calls_total. It is used for reads through cmapi-reader
and, by the worker's delivery job only, for server-side apply with the deliverer identity.

WatchCache keeps namespaces, ResourceQuotas and LimitRanges of one cluster current from a
list-then-watch loop per kind, in a daemon thread, with a full relist every 30 minutes and a
reconnect with backoff on any error. A read never calls the cluster; a cluster that cannot be
reached keeps its rows, marked stale with the time of the last good read.
"""
from __future__ import annotations

import json
import re
import ssl
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any, Callable, Iterator, Mapping
from urllib.parse import quote

import httpx

from cmapi.core.clients.redact import redact, redact_field_value, secret_forms
from cmapi.core.clients.trust import Trust, file_context, require_https, trusted_context
from cmapi.core.errors import Problem
from cmapi.core.observability import CLUSTER_CALLS, cluster_http_call, log

APPLY_FIELD_MANAGER = "cmapi-deliverer"
# The largest Thanos answer read (#310). The sweep's widest answer has one series per namespace and resource: 173 bytes of JSON
# with a 63-character name, so 8 MiB holds 48,000 of them, past docs/03's 5,000 namespaces times two resources.
MONITORING_MAX_BYTES = 8 * 1024 * 1024

# kind -> (api path for cluster-scoped list, namespaced?)
RESOURCES = {
    "Namespace": ("/api/v1/namespaces", False),
    "ResourceQuota": ("/api/v1/resourcequotas", True),
    "LimitRange": ("/api/v1/limitranges", True),
    "ServiceAccount": ("/api/v1/serviceaccounts", True),
    "RoleBinding": ("/apis/rbac.authorization.k8s.io/v1/rolebindings", True),
    # The roles a ServiceAccount grant binds, read live before it is planned (core/access.py, story #23)
    "Role": ("/apis/rbac.authorization.k8s.io/v1/roles", True),
    "ClusterRole": ("/apis/rbac.authorization.k8s.io/v1/clusterroles", False),
    "Node": ("/api/v1/nodes", False),
    "Pod": ("/api/v1/pods", True),
    "PersistentVolumeClaim": ("/api/v1/persistentvolumeclaims", True),
    # Kyverno's reports and the policy kind that cmapi renders (#302), read by the reader's own rule for them.
    "PolicyReport": ("/apis/wgpolicyk8s.io/v1alpha2/policyreports", True),
    "ClusterPolicyReport": ("/apis/wgpolicyk8s.io/v1alpha2/clusterpolicyreports", False),
    "ValidatingPolicy": ("/apis/policies.kyverno.io/v1/validatingpolicies", False),
}


# The kinds that the access cache of the live reads lists and watches (core/clients/access.py, story #15), and nothing else:
# kind -> (api path for the cluster-wide list, namespaced?). Apart from RESOURCES on purpose. RESOURCES is also the set of kinds
# that read_plan gets one object of (jobs/watch_sync.py, `_live`), and holds the paths of the kinds a delivery writes, which
# are WRITTEN_KINDS (core/render/manifests.py, #924); a kind here is only ever listed and watched by the reader.
LISTED_RESOURCES = {
    "Role": ("/apis/rbac.authorization.k8s.io/v1/roles", True),
    "ClusterRole": ("/apis/rbac.authorization.k8s.io/v1/clusterroles", False),
    "ClusterRoleBinding": ("/apis/rbac.authorization.k8s.io/v1/clusterrolebindings", False),
    "SecurityContextConstraints": ("/apis/security.openshift.io/v1/securitycontextconstraints", False),
    "User": ("/apis/user.openshift.io/v1/users", False),
    "Group": ("/apis/user.openshift.io/v1/groups", False),
    "Application": ("/apis/argoproj.io/v1alpha1/applications", True),
}


def resource_path(kind: str, namespace: str | None = None) -> str:
    """The collection path of a kind, in one namespace when the kind is namespaced and a namespace is given:
    /api/v1/namespaces/<ns>/pods, /apis/<group>/<version>/namespaces/<ns>/<plural>."""
    return _collection(RESOURCES[kind], namespace)


def list_path(kind: str, namespace: str | None = None) -> str:
    """The collection path that a list or a watch reads: a kind of RESOURCES, or a kind that is only listed and watched
    (LISTED_RESOURCES). A get, an apply and a delete use `resource_path`, which knows RESOURCES alone."""
    return _collection(RESOURCES.get(kind) or LISTED_RESOURCES[kind], namespace)


def _collection(entry: tuple[str, bool], namespace: str | None) -> str:
    path, namespaced = entry
    if namespaced and namespace:
        base, plural = path.rsplit("/", 1)
        return f"{base}/namespaces/{namespace}/{plural}"
    return path


# Each character of a body's JSON that apply_body writes as a \u escape: every one outside printable ASCII, as json.dumps
# writes it by default (ensure_ascii), but for a character past U+FFFF, which is sent as its UTF-8.
_ESCAPED = re.compile("[^\x20-\x7e\U00010000-\U0010ffff]")


def _escape(m: re.Match[str]) -> str:
    code = ord(m[0])
    if 0xD800 <= code <= 0xDFFF:
        raise ValueError("a lone UTF-16 surrogate, which no UTF-8 text holds")
    return f"\\u{code:04x}"


def apply_body(doc: Mapping[str, Any]) -> bytes:
    """The body of a server-side apply: the document as JSON, which "All JSON messages are valid YAML" makes an
    application/apply-patch+yaml body (Kubernetes, "Server-Side Apply"), in UTF-8. TypeError or ValueError for a value that
    JSON cannot carry, before anything is sent: core/sync.py builds every document's body with this before an apply's first
    write (#1048).

    The API server reads the body as YAML: apimachinery's util/yaml.Unmarshal (apiserver, endpoints/handlers/patch.go), that
    is sigs.k8s.io/yaml over go-yaml v2. So the JSON is written as that reader takes it back. allow_nan=False, as RFC 8259
    permits no NaN or Infinity: json.dumps would otherwise write the token NaN, which sigs.k8s.io/yaml takes as the string
    "NaN" (measured, v1.6.0). A character past U+FFFF is written as itself: JSON escapes it by "encoding the UTF-16
    surrogate pair" (RFC 8259, section 7), and go-yaml's scanner refuses each surrogate escape ("found invalid Unicode
    character escape code", scannerc.go), so an annotation holding an emoji made the server answer 400 after the documents
    before it were written (#1048's review). Every other character keeps json.dumps's escape, so a body of such characters
    alone is the bytes it was: a literal U+0085, U+2028 or U+2029 is a line break to YAML 1.1, which would fold it, and
    go-yaml's reader refuses U+007F to U+009F but U+0085 ("control characters are not allowed", readerc.go). A lone
    surrogate is refused."""
    return _ESCAPED.sub(_escape, json.dumps(doc, ensure_ascii=False, allow_nan=False)).encode()


_JSON_TYPES = {list: "array", str: "string", int: "number", float: "number", bool: "boolean", type(None): "null"}


class ClusterUnreachable(RuntimeError):
    pass


class BadResponse(ValueError):
    """An answer of the cluster that the client cannot read: a body that is not JSON, JSON that is not an object, or an
    object without a field the call needs. docs/02 "Client rules" names the outcome bad-response (#419).

    A ValueError, as json's own decode error is, so every loop that already retries on a ValueError (`WatchCache._loop`,
    `NodeCache`) keeps doing so. The message never holds the body: it names the path, the status and what was wrong."""

    def __init__(self, path: str, status: int, why: str):
        super().__init__(f"bad response on {path} ({status}): {why}")
        self.path, self.status = path, status


def json_object(r: httpx.Response, path: str, redact: Callable[[str], str] | None) -> dict[str, Any]:
    """The JSON object of a successful answer, or BadResponse: a proxy's login page, a truncated body or a JSON list is the
    cluster's answer, never a crash of the caller (#419).

    The Content-Type is the one text of the server's that the error names. RFC 9110 §5.6.6 lets its parameters hold any
    quoted string, so a proxy can echo the credential there: `redact` removes it from the whole value, and only then is the
    value cut to 60 characters (docs/02 "Client rules", #803). None names no text of the server's: the answer may hold one."""
    try:
        body = r.json()
    except (ValueError, RecursionError):            # JSONDecodeError, UnicodeDecodeError; a body nested past the limit
        pass                                        # raised below, outside the handler: the decode error holds the body
    else:
        if not isinstance(body, dict):
            raise BadResponse(path, r.status_code, f"a JSON {_JSON_TYPES.get(type(body), 'value')}, not an object")
        return body
    if redact is None:
        raise BadResponse(path, r.status_code, "not JSON")
    value = r.headers.get("content-type")           # the words for a missing header are this function's own: not redacted
    content_type = "no content type" if value is None else redact_field_value(value, redact)[:60]
    raise BadResponse(path, r.status_code, f"not JSON ({content_type})")


def list_items(body: Mapping[str, Any], path: str, status: int) -> list[dict[str, Any]]:
    """The items of a list answer, or BadResponse (#421; docs/02 "Client rules": a 200 response without an items field is
    never read as an empty list). Every Kubernetes list type has `items` (API conventions, "Lists and Simple kinds"; the API
    server tests for it in an empty list since kubernetes#126286), so an answer without it is not a list: a Status, or a
    proxy's own JSON. Read as an empty list, it would retire every imported cluster or drop every cached object.

    `items: null` is an empty list: Go writes a nil slice as null, and the API's own guidance is that null and [] mean the
    same in a list field (kubernetes#43422)."""
    if "items" not in body:
        raise BadResponse(path, status, "no items field: not a list")
    items = body["items"]
    if items is None:
        return []
    if not isinstance(items, list):
        raise BadResponse(path, status, f"items is a JSON {_JSON_TYPES.get(type(items), 'object')}, not an array")
    if not all(isinstance(item, dict) for item in items):
        raise BadResponse(path, status, "an item that is not an object")
    return items


class KubeClient:
    def __init__(self, cluster_id: str, api_url: str, token: str, trust: Trust | str | None = None, *,
                 insecure: bool = False, timeout: float = 10.0):
        """`trust` is the cluster's mode from its import Secret (core/clients/trust.py), the path of a PEM file that alone is
        trusted (a ServiceAccount's ca.crt), or None: the trusted mode, the system store and CMAPI_TRUSTED_CA_FILE. Never httpx's
        `verify=True`, which is certifi or whatever SSL_CERT_FILE names (#434). The context is built here, so a caData that is no
        certificate raises ssl.SSLError from the constructor (#419)."""
        self.cluster_id, self.api_url = cluster_id, api_url.rstrip("/")
        self._forms = secret_forms(token)            # what `redact` removes from every error this client builds (#420)
        server_name = trust.server_name if isinstance(trust, Trust) else None
        verify: ssl.SSLContext | bool
        if insecure or (isinstance(trust, Trust) and trust.source == "insecure"):
            verify = False
        elif isinstance(trust, Trust):
            verify = trust.verify()
        elif trust:
            verify = file_context(trust)
        else:
            verify = trusted_context()
        hooks = {"request": [self._name_server(server_name)]} if server_name else {}
        self._client = httpx.Client(base_url=self.api_url, verify=verify, timeout=timeout, event_hooks=hooks,
                                    headers={"Authorization": f"Bearer {token}"})
        self._verify, self._trust = verify, trust
        self._monitoring: httpx.Client | None = None    # made on the first monitoring_get (#310)
        self._monitoring_lock = threading.Lock()        # a plan's queries run in parallel: one client, made once
        self._closed = False

    @staticmethod
    def _name_server(name: str) -> Callable[[httpx.Request], None]:
        """kubeconfig's tls-server-name: the name sent in SNI and checked against the certificate, for a cluster reached by an
        address its certificate does not name. It is RFC 9525's reference identity, from the import and never from the server;
        httpcore takes the request extension `sni_hostname` as the TLS server_hostname, on every request and stream of a direct
        connection. Its HTTP-proxy tunnel ignores the extension, so a verifying mode also carries the name in its SSLContext
        (trust._NamedContext); the hook remains for the insecure mode's SNI."""
        def hook(request: httpx.Request) -> None:
            request.extensions["sni_hostname"] = name
        return hook

    @property
    def verified(self) -> bool:
        """Whether this client authenticates the server it reads: False in the import's `insecure` mode, where any party on
        the path answers as the cluster. An answer that names the cluster is proof only when this is True (#983)."""
        return self._verify is not False

    def close(self) -> None:
        self._client.close()
        with self._monitoring_lock:
            self._closed = True                     # a query still running for a replaced client makes no new one
            if self._monitoring is not None:
                self._monitoring.close()

    def monitoring_get(self, url: str, params: Mapping[str, Any], timeout: float) -> httpx.Response:
        """GET an absolute URL of the cluster's monitoring stack, its Thanos Querier (docs/02, "Capacity plugin"), with
        this client's token and trust (#310). The reader's own grant is the platform Role cluster-monitoring-metrics-api
        in openshift-monitoring (examples/baseline, #724). Its own httpx client: the Route has its own host, so the API
        server's tls-server-name, when the import names one, is left out of the trust. The cluster's trust mode holds
        for its Route as for its API (docs/02, "TLS: one mode per cluster"): on OpenShift the reader's caData, its
        ServiceAccount's ca.crt, holds the default ingress CA that signs the Route
        (cluster-kube-controller-manager-operator, manageServiceAccountCABundle: "include the ca bundle needed to
        recognize default certificates generated by cluster-ingress-operator"). A URL that is not https is refused
        before the token is sent. The answer is read within `timeout` overall and up to MONITORING_MAX_BYTES, so a
        server that drips or never stops cannot hold the plan's thread. A transport failure is ClusterUnreachable, its
        text without the token."""
        try:
            require_https(url, "The Thanos Querier URL")
        except ValueError as exc:
            raise ClusterUnreachable(f"{self.cluster_id}: {exc}") from None
        with self._monitoring_lock:
            if self._closed:
                raise ClusterUnreachable(f"{self.cluster_id}: the cluster's client was replaced")
            if self._monitoring is None:
                verify = self._verify
                if isinstance(self._trust, Trust) and self._trust.server_name and verify is not False:
                    verify = replace(self._trust, server_name=None).verify()
                self._monitoring = httpx.Client(verify=verify, headers={"Authorization": self._client.headers["Authorization"]})
            client = self._monitoring
        deadline = time.monotonic() + timeout
        try:
            with cluster_http_call(), client.stream("GET", url, params=params, timeout=timeout) as r:
                body = bytearray()
                for chunk in r.iter_bytes():
                    body += chunk
                    if len(body) > MONITORING_MAX_BYTES:
                        raise ClusterUnreachable(f"{self.cluster_id}: the Thanos answer is over {MONITORING_MAX_BYTES:,} bytes")
                    if time.monotonic() > deadline:
                        raise ClusterUnreachable(f"{self.cluster_id}: the Thanos answer took over {timeout:g} seconds")
        except ClusterUnreachable:
            CLUSTER_CALLS.labels(self.cluster_id, "error").inc()
            raise
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            CLUSTER_CALLS.labels(self.cluster_id, "error").inc()
            raise ClusterUnreachable(self.redact(f"{self.cluster_id}: {type(exc).__name__}: {exc}")) from exc
        CLUSTER_CALLS.labels(self.cluster_id, "ok" if r.status_code < 400 else str(r.status_code)).inc()
        # The body as read, already decoded: no Content-Encoding is passed on, or the copy would be decoded twice.
        return httpx.Response(r.status_code, content=bytes(body))

    def redact(self, text: str) -> str:
        """`text` without this client's token in any form; the whole text, before anything cuts it (#420)."""
        return redact(text, self._forms)

    def _error(self, status: int, path: str, body: str) -> KubeError:
        return KubeError(status, path, self.redact(body))

    def _request(self, method: str, path: str, *, sensitive: bool = False, **kw: Any) -> httpx.Response:
        return self._send(self._client.build_request(method, path, **kw), sensitive=sensitive)

    def _send(self, request: httpx.Request, *, sensitive: bool = False) -> httpx.Response:
        try:
            with cluster_http_call():
                r = self._client.send(request)
        except httpx.HTTPError as exc:
            CLUSTER_CALLS.labels(self.cluster_id, "error").inc()
            if not sensitive:
                raise ClusterUnreachable(self.redact(f"{self.cluster_id}: {type(exc).__name__}: {exc}")) from exc
        else:
            CLUSTER_CALLS.labels(self.cluster_id, "ok" if r.status_code < 400 else str(r.status_code)).inc()
            return r
        # Raising outside the handler also keeps the raw diagnostic out of __context__.
        raise ClusterUnreachable("TokenRequest transport failed")

    def _object(self, r: httpx.Response, path: str, *, sensitive: bool = False) -> dict[str, Any]:
        """`json_object` with this client's redaction; a sensitive answer's error names no text of the server's."""
        return json_object(r, path, None if sensitive else self.redact)

    @staticmethod
    def _text(body: Mapping[str, Any], r: httpx.Response, path: str, *keys: str) -> str:
        """The non-empty string at body[keys[0]][keys[1]]..., or BadResponse naming the field."""
        value: Any = body
        for k in keys:
            value = value.get(k) if isinstance(value, Mapping) else None
        if not isinstance(value, str) or not value:
            raise BadResponse(path, r.status_code, f"no {'.'.join(keys)}")
        return value

    def get(self, path: str, params: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        r = self._request("GET", path, params=params)
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise self._error(r.status_code, path, r.text)
        return self._object(r, path)

    def version(self) -> str:
        r = self._request("GET", "/version")
        if r.status_code >= 400:
            raise self._error(r.status_code, "/version", r.text)
        version = self._object(r, "/version").get("gitVersion")
        return version if isinstance(version, str) and version else "?"

    def request_token(self, namespace: str, name: str, expiration_seconds: int,
                      audiences: list[str] | None = None) -> IssuedToken:
        """A TokenRequest (authentication.k8s.io/v1) for the ServiceAccount `namespace/name`, with this client's identity: the
        reader's or the issuer's renewal of its own import (jobs/token_renew.py), or the issuer's for a workload's
        ServiceAccount (plugins/sa_tokens). No `audiences`: the field is left out, and the API server issues for its own
        audiences ("Default unset spec audiences to API server audiences", registry/core/serviceaccount/storage/token.go).

        Both the request and the answer carry a credential (this client's and the new one), so every error here names the
        status and the path only, never a text of the server's: a proxy can echo either. A 404 that is the API server's
        NotFound of this ServiceAccount is ServiceAccountMissing; any other refusal is KubeError."""
        path = f"/api/v1/namespaces/{quote(namespace, safe='')}/serviceaccounts/{quote(name, safe='')}/token"
        spec: dict[str, Any] = {"expirationSeconds": expiration_seconds}
        if audiences:
            spec["audiences"] = list(audiences)
        r = self._request("POST", path, sensitive=True,
                          json={"apiVersion": "authentication.k8s.io/v1", "kind": "TokenRequest", "spec": spec})
        if r.status_code == 404 and self._names_missing(r, path, "serviceaccounts", name):
            raise ServiceAccountMissing(path)
        if not r.is_success:
            raise KubeError(r.status_code, path, "TokenRequest failed")
        body = self._object(r, path, sensitive=True)
        spec_out = body.get("spec")
        issued_for = spec_out.get("audiences") if isinstance(spec_out, Mapping) else None
        if not (isinstance(issued_for, list) and all(isinstance(a, str) and a for a in issued_for)):
            issued_for = None
        return IssuedToken(self._text(body, r, path, "status", "token"),
                           self._text(body, r, path, "status", "expirationTimestamp"), issued_for)

    @staticmethod
    def _names_missing(r: httpx.Response, path: str, resource: str, name: str) -> bool:
        """Whether a 404 is the API server's own NotFound of `resource` `name`: a proxy or a missing API route also answers 404
        (as get_object reads it). The body is read for these fields only, and an error names none of its text."""
        try:
            status = r.json()
        except (ValueError, RecursionError):
            return False
        details = status.get("details") if isinstance(status, Mapping) else None
        return (isinstance(details, Mapping) and status.get("kind") == "Status" and status.get("reason") == "NotFound"
                and details.get("kind") == resource and details.get("name") == name)

    def whoami(self) -> str:
        """OpenShift's users/~ names the identity; on plain Kubernetes a SelfSubjectReview does."""
        path = "/apis/user.openshift.io/v1/users/~"
        r = self._request("GET", path)
        if r.status_code == 200:
            return self._text(self._object(r, path), r, path, "metadata", "name")
        path = "/apis/authentication.k8s.io/v1/selfsubjectreviews"
        r = self._request("POST", path, json={"apiVersion": "authentication.k8s.io/v1", "kind": "SelfSubjectReview"})
        if r.status_code in (200, 201):
            return self._text(self._object(r, path), r, path, "status", "userInfo", "username")
        raise self._error(r.status_code, "whoami", r.text)

    def access_review(self, namespace: str, user: str, groups: list[str], attributes: Mapping[str, str]) -> bool | None:
        """Whether `user` with exactly `groups` may do `attributes` in `namespace`, by a LocalSubjectAccessReview (#724).

        The API server judges the spec's user and groups as written (kubernetes pkg/registry/authorization/util/helpers.go,
        AuthorizationAttributesFrom: `Groups: spec.Groups`), so a group the caller leaves out, system:authenticated, grants
        nothing here. The namespaced kind needs only `create localsubjectaccessreviews` in that namespace (its API type:
        "Having a namespace scoped resource makes it much easier to grant namespace scoped policy that includes permissions
        checking"). None when the answer is no with an `evaluationError`: an authorizer failed to decide ("EvaluationError is
        an indication that some error occurred during the authorization check", authorization/v1 types.go), so the grant
        is unknown, not missing; a yes stands. A refusal is KubeError, an answer without a boolean `status.allowed`
        BadResponse."""
        path = f"/apis/authorization.k8s.io/v1/namespaces/{namespace}/localsubjectaccessreviews"
        r = self._request("POST", path, json={"apiVersion": "authorization.k8s.io/v1", "kind": "LocalSubjectAccessReview",
                                              "metadata": {"namespace": namespace},
                                              "spec": {"user": user, "groups": list(groups),
                                                       "resourceAttributes": {**attributes, "namespace": namespace}}})
        if r.status_code >= 400:
            raise self._error(r.status_code, path, r.text)
        status = self._object(r, path).get("status")
        allowed = status.get("allowed") if isinstance(status, Mapping) else None
        if not isinstance(allowed, bool):
            raise BadResponse(path, r.status_code, "no boolean status.allowed")
        if not allowed and status.get("evaluationError"):
            return None
        return allowed

    def served(self, group_version: str) -> bool:
        """Whether the API server serves a group version, from discovery (GET /apis/<group>/<version>).

        Discovery is open to every authenticated identity (system:discovery), so it tells "not installed" (404) from "not
        granted": a list of a kind that the API server does not serve answers 403 to an identity without the grant, because
        authorization runs before the 404 (measured on CRC, #302 design A)."""
        r = self._request("GET", f"/apis/{group_version}")
        if r.status_code == 404:
            return False
        if r.status_code >= 400:
            raise self._error(r.status_code, f"/apis/{group_version}", r.text)
        return True

    def list(self, kind: str, namespace: str | None = None, label_selector: str | None = None,
             resource_version: str | None = None, *, limit: int | None = None, continue_: str | None = None) -> dict[str, Any]:
        """One list call. `limit` and `continue_` page a large collection (API concepts, "Retrieving large results sets in
        chunks"); without them the API server answers in one response. The answer always has `items`, a list of objects:
        anything else is BadResponse (`list_items`, #421)."""
        path = list_path(kind, namespace)
        params: dict[str, Any] = {}
        if label_selector:
            params["labelSelector"] = label_selector
        if resource_version is not None:
            params["resourceVersion"] = resource_version
        if limit is not None:
            params["limit"] = limit
        if continue_:
            params["continue"] = continue_
        r = self._request("GET", path, params=params)
        if r.status_code == 404:
            raise KubeError(404, path, "list not found")
        if r.status_code >= 400:
            raise self._error(r.status_code, path, r.text)
        out = self._object(r, path)
        out["items"] = list_items(out, path, r.status_code)
        return out

    def pages(self, kind: str, namespace: str | None = None) -> Iterator[dict[str, Any]]:
        """Each object of a collection, listed in pages of 500 (`limit` and `continue`). One page at most is held: a caller
        that keeps what it needs of each object never holds the collection. A page that fails raises, as `list` does."""
        token: str | None = None
        while True:
            page = self.list(kind, namespace=namespace, limit=500, continue_=token)
            yield from page["items"]
            token = WatchCache._continue(kind, page)
            if token is None:
                return
            del page                        # the page's objects go before the next page arrives

    def get_object(self, kind: str, namespace: str | None, name: str) -> dict[str, Any] | None:
        collection = resource_path(kind, namespace)
        path = f"{collection}/{quote(name, safe='')}"
        r = self._request("GET", path)
        if r.status_code == 404:
            # A proxy or a missing API route can also answer 404. Only a named
            # Kubernetes NotFound establishes that the object itself is gone.
            status = self._object(r, path)
            details = status.get("details")
            if (status.get("kind") == "Status" and status.get("reason") == "NotFound"
                    and isinstance(details, dict) and details.get("name") == name
                    and details.get("kind") == collection.rsplit("/", 1)[-1]):
                return None
            raise BadResponse(path, 404, "no NotFound status for the requested object")
        if r.status_code >= 400:
            raise self._error(r.status_code, path, r.text)
        return self._object(r, path)

    def watch(self, kind: str, resource_version: str, timeout_seconds: int = 300) -> Iterator[dict[str, Any]]:
        path = list_path(kind)
        params = {"watch": "1", "resourceVersion": resource_version, "timeoutSeconds": timeout_seconds,
                  "allowWatchBookmarks": "true"}
        try:
            with ExitStack() as stack:
                with cluster_http_call():
                    r = stack.enter_context(self._client.stream("GET", path, params=params, timeout=timeout_seconds + 10))
                if r.status_code >= 400:
                    raise KubeError(r.status_code, path, "watch refused")
                for line in r.iter_lines():
                    if line:
                        yield json.loads(line)
        except httpx.HTTPError as exc:
            raise ClusterUnreachable(self.redact(f"{self.cluster_id}: watch {kind}: {exc}")) from exc

    # ---- the one write path, used only by the delivery job with the deliverer identity. Each write is built whole first
    # (prepare_apply, prepare_delete: the URL with the cluster's address, the query, the body) and sent later, so that an
    # apply builds every request before its first write and its loop builds nothing (core/sync.py, ApplyDelivery; #1048).
    def _built(self, method: str, url: str, **kw: Any) -> httpx.Request:
        """A request built and not sent. ValueError when httpx cannot build it: its parser refuses a URL longer than 65,536
        characters (httpx 0.28.1, _urlparse.py: "URL too long"), so a name of 65,537 letters failed after the writes before it
        (#1048's review)."""
        try:
            return self._client.build_request(method, url, **kw)
        except httpx.InvalidURL:
            raise ValueError("a request whose URL httpx cannot build") from None

    def prepare_apply(self, doc: Mapping[str, Any], field_manager: str = APPLY_FIELD_MANAGER) -> Callable[[], dict[str, Any]]:
        """The server-side apply of `doc`, built and not sent: the call it returns sends it. ValueError or TypeError for a
        document whose request cannot be built (apply_body, _built), before anything is sent."""
        kind, meta = doc["kind"], doc["metadata"]
        path = resource_path(kind, meta.get("namespace"))
        # Quoted as in delete: httpx would read a "#" or "?" in the name as a fragment or a query, and write another object.
        request = self._built("PATCH", f"{path}/{quote(meta['name'], safe='')}",
                              params={"fieldManager": field_manager, "force": "true"}, content=apply_body(doc),
                              headers={"Content-Type": "application/apply-patch+yaml"})
        return partial(self._applied, request, path)

    def _applied(self, request: httpx.Request, path: str) -> dict[str, Any]:
        r = self._send(request)
        if r.status_code >= 400:
            raise self._error(r.status_code, path, r.text)
        return self._object(r, path)

    def create(self, doc: Mapping[str, Any]) -> dict[str, Any]:
        """A create-only write: `POST /<resourceNamePlural> - Create a new resource`, and the API server answers 409 "when a
        request is made to POST an object that has the same name as an existing object" (the API conventions, Idempotency),
        which server-side apply never does: it combines its write with an object that exists. The answer is the object made,
        its UID included (#765, the smoke namespace's birth)."""
        path = resource_path(doc["kind"], doc["metadata"].get("namespace"))
        r = self._request("POST", path, params={"fieldManager": APPLY_FIELD_MANAGER}, content=json.dumps(doc),
                          headers={"Content-Type": "application/json"})
        if r.status_code >= 400:
            raise self._error(r.status_code, path, r.text)
        return self._object(r, path)

    def apply(self, doc: Mapping[str, Any], field_manager: str = APPLY_FIELD_MANAGER) -> dict[str, Any]:
        return self.prepare_apply(doc, field_manager)()

    def prepare_delete(self, kind: str, namespace: str | None, name: str, *, uid: str | None = None,
                       resource_version: str | None = None) -> Callable[[], None]:
        """The delete of one object, built and not sent, as prepare_apply.

        `uid`: delete only the object with that UID. DeleteOptions.preconditions "Must be fulfilled before a deletion is
        carried out. If not possible, a 409 Conflict status will be returned" (k8s.io/apimachinery, meta/v1 types.go), so an
        object made under the same name since the caller read it is never the one deleted (#765).
        `resource_version` also guards against a change to the same object since that read (#1202)."""
        path = resource_path(kind, namespace)
        options: dict[str, Any] = {}
        preconditions = {}
        if uid is not None:
            preconditions["uid"] = uid
        if resource_version is not None:
            preconditions["resourceVersion"] = resource_version
        if preconditions:
            options = {"content": json.dumps({"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": preconditions}),
                       "headers": {"Content-Type": "application/json"}}
        # Quoted: httpx reads "#" and "?" in a name as the start of a fragment or a query, and would delete another object.
        return partial(self._deleted, self._built("DELETE", f"{path}/{quote(name, safe='')}", **options), path)

    def _deleted(self, request: httpx.Request, path: str) -> None:
        r = self._send(request)
        if r.status_code not in (200, 202, 404):
            raise self._error(r.status_code, path, r.text)

    def delete(self, kind: str, namespace: str | None, name: str, *, uid: str | None = None,
               resource_version: str | None = None) -> None:
        self.prepare_delete(kind, namespace, name, uid=uid, resource_version=resource_version)()


class KubeError(RuntimeError):
    """An HTTP error answer. `body` is cut to 300 characters here, so a KubeClient redacts it first (`_error`, #420)."""

    def __init__(self, status: int, path: str, body: str):
        super().__init__(f"{status} on {path}: {body[:300]}")
        self.status, self.path = status, path
        # A delete whose UID precondition failed: the API server's 409 names the UID it found, and the cut above can drop it
        # (#1052). Kubernetes v1.31.4 writes "UID in object meta: B" (namespace/storage/storage.go Delete, apiserver
        # storage/interfaces.go Check) or "does not match the UID in record (B)" (apiserver registry/rest/delete.go BeforeDelete).
        found = re.search(r"UID in object meta: ([\w-]+)|UID in record \(([\w-]+)\)", body) if status == 409 else None
        self.found_uid: str | None = (found.group(1) or found.group(2)) if found else None


def uid_of(obj: Mapping[str, Any] | None) -> str | None:
    """metadata.uid of an object read from a cluster, or None when there is no object or it holds no usable UID."""
    meta = (obj or {}).get("metadata")
    uid = meta.get("uid") if isinstance(meta, Mapping) else None
    return uid if isinstance(uid, str) and uid else None


class ServiceAccountMissing(KubeError):
    """The API server's NotFound of the ServiceAccount a TokenRequest names (KubeClient.request_token)."""

    def __init__(self, path: str):
        super().__init__(404, path, "ServiceAccount not found")


@dataclass(frozen=True)
class IssuedToken:
    """The answer of a TokenRequest: the token, its `status.expirationTimestamp` as the API server wrote it, and the
    `spec.audiences` it was issued for (the API server echoes the spec it defaulted; None when the answer has no list of
    names). `repr` leaves the token out, so no log or traceback that prints the value shows it."""
    token: str = field(repr=False)
    expires_at: str
    audiences: list[str] | None


@dataclass
class CacheState:
    items: dict[str, Any] = field(default_factory=dict)                  # key -> object, or its projection
    resource_version: str | None = None
    last_good: float | None = None                                       # time.time() of the last list or event
    error: str | None = None
    error_status: int | None = None                                      # the HTTP status of the last error, when it had one


class WatchCache:
    """List-then-watch of the kinds cmapi reads, for one cluster.

    `project(kind, obj)` keeps what a reader needs instead of the object (#302: a PolicyReport is reduced to its non-pass
    results and counters). It must be pure: a chunked list projects each page as it arrives, so the raw objects of one page
    at most are held, never the whole collection. `admit(kind, key, value)` sees each projected value as it enters the
    cache (a committed list or an event) and returns what is stored, after `dropped(kind, key)` was told of each key that
    left: by a DELETED event, or by a relist that no longer holds it. `chunk` lists in pages of that size (`limit` and
    `continue`): a 410 on a continue token restarts the list after the backoff, like any other failed list."""

    KINDS = ("Namespace", "ResourceQuota", "LimitRange")
    RELIST_SECONDS = 1800

    def __init__(self, client: KubeClient, kinds: tuple[str, ...] = KINDS, clock: Callable[[], float] = time.time, *,
                 project: Callable[[str, dict[str, Any]], Any] | None = None,
                 admit: Callable[[str, str, Any], Any] | None = None,
                 dropped: Callable[[str, str], None] | None = None, chunk: int | None = None):
        self.client, self.kinds, self.clock = client, kinds, clock
        self.project, self.admit, self.dropped, self.chunk = project, admit, dropped, chunk
        self.state: dict[str, CacheState] = {k: CacheState() for k in kinds}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    @staticmethod
    def _key(obj: Mapping[str, Any], kind: str = "object") -> str:
        """`<namespace>/<name>` of a listed or watched object, or BadResponse: an object without metadata.name is no object
        of the kind, and its KeyError or TypeError would end the kind's thread (#421)."""
        m = obj.get("metadata")
        if not isinstance(m, Mapping) or not isinstance(m.get("name"), str):
            raise BadResponse(kind, 200, "an object without metadata.name")
        return f"{m.get('namespace', '')}/{m['name']}"

    def _value(self, kind: str, obj: dict[str, Any]) -> Any:
        return self.project(kind, obj) if self.project else obj

    def _admitted(self, kind: str, key: str, value: Any) -> Any:
        return self.admit(kind, key, value) if self.admit else value

    def _fetch(self, kind: str) -> tuple[list[tuple[str, Any]], str]:
        """(key, projected value) of every object of the kind, and the list's resourceVersion, in one call or in chunks.
        Each page is projected before the next is asked for, so its raw objects are released page by page.

        `items` is read without a default: the client's list call has refused an answer without it (#421), and one read
        here as empty would drop every cached object. A list without a resourceVersion to watch from is BadResponse, a
        ValueError that `_loop` retries, never a KeyError that would end the kind's thread."""
        if not self.chunk:
            out = self.client.list(kind)
            return [(self._key(o, kind), self._value(kind, o)) for o in out["items"]], self._resource_version(kind, out)
        values: list[tuple[str, Any]] = []
        token: str | None = None
        seen: set[str] = set()
        while True:
            out = self.client.list(kind, limit=self.chunk, continue_=token)
            values.extend((self._key(o, kind), self._value(kind, o)) for o in out["items"])
            token = self._continue(kind, out)
            if token is None:
                return values, self._resource_version(kind, out)
            if token in seen:
                raise BadResponse(kind, 200, "list repeated a continue token")
            seen.add(token)
            del out                         # the page's raw objects go before the next page arrives

    @staticmethod
    def _continue(kind: str, out: Mapping[str, Any]) -> str | None:
        """The page's continue token, None on the last page, or BadResponse: a metadata or a token of another JSON type is
        no list page, and reading it raised AttributeError, which ended the kind's thread (#421)."""
        meta = out.get("metadata")
        if meta is None:
            return None                     # the last page; `_resource_version` then refuses it for want of one
        if not isinstance(meta, Mapping):
            raise BadResponse(kind, 200, f"metadata is a JSON {_JSON_TYPES.get(type(meta), 'value')}, not an object")
        token = meta.get("continue")
        if token is None or token == "":
            return None
        if not isinstance(token, str):
            raise BadResponse(kind, 200, f"metadata.continue is a JSON {_JSON_TYPES.get(type(token), 'value')}, not a string")
        return token

    @staticmethod
    def _resource_version(kind: str, out: Mapping[str, Any]) -> str:
        meta = out.get("metadata")
        rv = meta.get("resourceVersion") if isinstance(meta, Mapping) else None
        if not isinstance(rv, str) or not rv:
            raise BadResponse(kind, 200, "no metadata.resourceVersion")
        return rv

    def _list(self, kind: str) -> None:
        values, rv = self._fetch(kind)
        with self._lock:
            st = self.state[kind]
            fresh = {key for key, _ in values}
            # Each key leaves and enters the cache as its hook is told, as in `_event`: an admission that raises midway then
            # leaves the cache and the hook's own state (the quota ledger, the node totals) holding the same keys, and the
            # next list drops every one that is gone. Set only after all were admitted, the cache missed the keys that the
            # hook had taken, so they were never dropped (review of PR #1177, F2).
            for key in set(st.items) - fresh:
                del st.items[key]
                if self.dropped:
                    self.dropped(kind, key)
            for key, value in values:
                st.items[key] = self._admitted(kind, key, value)
            st.items = {key: st.items[key] for key, _ in values}          # in the list's order, as before
            st.resource_version = rv
            st.last_good, st.error, st.error_status = self.clock(), None, None

    def _event(self, kind: str, ev: Mapping[str, Any]) -> None:
        """One watch event into the cache: ADDED and MODIFIED through `project` and `admit`, DELETED through `dropped`; a
        BOOKMARK only moves the resourceVersion and the last good read. ERROR raises, so the loop lists again."""
        if not isinstance(ev, Mapping) or not isinstance(ev.get("object", {}), Mapping):
            raise BadResponse(kind, 200, "a watch event that is not an object with an object")
        t, obj = ev.get("type"), ev.get("object", {})
        if t == "ERROR":
            # The client redacts before the cut (#420); a test's fake client, which holds no token, has no `redact`.
            text = json.dumps(obj)
            raise KubeError(410, kind, (getattr(self.client, "redact", None) or str)(text)[:200])
        with self._lock:
            st = self.state[kind]
            meta = obj.get("metadata", {})
            if not isinstance(meta, Mapping):
                raise BadResponse(kind, 200, "a watch event's object without metadata")
            st.resource_version = meta.get("resourceVersion", st.resource_version)
            st.last_good = self.clock()
            if t in ("ADDED", "MODIFIED"):
                key = self._key(obj, kind)
                st.items[key] = self._admitted(kind, key, self._value(kind, obj))
            elif t == "DELETED":
                key = self._key(obj, kind)
                if st.items.pop(key, None) is not None and self.dropped:
                    self.dropped(kind, key)

    def _loop(self, kind: str) -> None:
        backoff = 1.0
        refused = False                                 # the last failure was a 401 or a 403
        while not self._stop.is_set():
            try:
                self._list(kind)
                if not refused:
                    # After a refusal, a list that succeeds does not start the backoff again: a reader that may list a
                    # kind and not watch it (rolebindings before story #15: `list` alone, #748) would list the whole
                    # collection every second: list, refused watch, wait 1 s. A watch that ran to its end does.
                    backoff = 1.0
                listed_at = self.clock()
                while not self._stop.is_set() and self.clock() - listed_at < self.RELIST_SECONDS:
                    rv = self.state[kind].resource_version or "0"
                    for ev in self.client.watch(kind, rv, timeout_seconds=60):
                        self._event(kind, ev)
                        if self._stop.is_set():
                            break
                    backoff, refused = 1.0, False
            except Exception as exc:                    # noqa: BLE001 - the kind's thread never ends (#421)
                if isinstance(exc, (ClusterUnreachable, KubeError, ValueError)):
                    text = str(exc)[:200]
                    log.warning("watch_cache", cluster_id=self.client.cluster_id, kind=kind, error=text, retry_in=backoff)
                else:
                    # The last net, as ClusterRegistry.refresh has one (#419): what the checks did not foresee, such as a
                    # projection of a malformed object. The cache keeps its last good list and goes stale as after any
                    # failed list; the log has the trace. The client redacts before the cut (#420).
                    text = (getattr(self.client, "redact", None) or str)(f"{type(exc).__name__}: {exc}")[:200]
                    log.exception("watch_cache_failed", cluster_id=self.client.cluster_id, kind=kind, error=text,
                                  retry_in=backoff)
                self._record_error(kind, exc, text)
                refused = isinstance(exc, KubeError) and exc.status in (401, 403)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 60.0)

    def _record_error(self, kind: str, exc: Exception, text: str) -> None:
        """The kind's last failed list or watch. A refusal (401, 403) stays until a list succeeds (`_list` clears it): the
        retry that follows it can fail in another way, a timeout or a 5xx, and that failure does not give the grant back.
        Overwritten, the readers that hide a refused kind's items (`kind_error`: the quotas of #393, the nodes, the access
        cache) would serve again what was listed before the refusal."""
        status = exc.status if isinstance(exc, KubeError) else None
        with self._lock:
            st = self.state[kind]
            if st.error_status in (401, 403) and status not in (401, 403):
                return
            st.error, st.error_status = text, status

    def start(self) -> None:
        for kind in self.kinds:
            t = threading.Thread(target=self._loop, args=(kind,), name=f"watch-{self.client.cluster_id}-{kind}",
                                 daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()

    def wait_ready(self, timeout: float = 15.0) -> bool:
        deadline = self.clock() + timeout
        while self.clock() < deadline:
            if all(self.state[k].last_good is not None for k in self.kinds):
                return True
            time.sleep(0.1)
        return False

    # ---- reads
    def all(self, kind: str) -> list[dict[str, Any]]:
        with self._lock:
            return list(self.state[kind].items.values())

    def get(self, kind: str, namespace: str | None, name: str) -> dict[str, Any] | None:
        with self._lock:
            return self.state[kind].items.get(f"{namespace or ''}/{name}")

    def stale(self) -> tuple[bool, float | None]:
        """(no good read in the last relist window, time of the last good read), over the kinds that have listed: a kind
        that never listed does not count, so a caller that needs one kind uses `kind_stale` (#393)."""
        with self._lock:
            goods = [st.last_good for st in self.state.values()]
        last = min((g for g in goods if g is not None), default=None)
        return (last is None or self.clock() - last > self.RELIST_SECONDS, last)

    def kind_stale(self, kind: str) -> tuple[bool, float | None]:
        """(the kind has not listed, or had no good read in the last relist window; the time of its last good read).
        A list, a watch event or a bookmark is a good read."""
        with self._lock:
            last = self.state[kind].last_good
        return (last is None or self.clock() - last > self.RELIST_SECONDS, last)

    def kind_error(self, kind: str) -> tuple[int | None, str | None]:
        """(HTTP status, message) of the kind's last failed list or watch, or (None, None). A successful list clears it,
        so a status here means the kind has not listed since it failed: the cached items are what it held before."""
        with self._lock:
            st = self.state[kind]
            return st.error_status, st.error

    def namespace(self, name: str) -> dict[str, Any] | None:
        """A namespace by name, falling back to a direct read when the cache has not listed yet."""
        if self.state["Namespace"].last_good is None:
            try:
                return self.client.get_object("Namespace", None, name)
            except ClusterUnreachable as exc:
                raise Problem(503, "cluster-unreachable", str(exc), extra={"retryAfter": 30}) from exc
        return self.get("Namespace", None, name)
