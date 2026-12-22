"""Fixtures for the service tests: a real PostgreSQL (CMAPI_TEST_DATABASE_URL, default the throwaway
postgres:16-alpine container on port 55432 named in CRC-BUILD-STATUS.md "Resume"; CI runs the same image
as a service), and fakes for the Git host, the cluster and the validator, so the pipeline, the routers
and the worker jobs run end to end without a cluster.

The fakes implement the same contracts as the adapters (HostGitProvider, KubeClient) and keep
their state in memory; the tests below drive every lifecycle path through them.
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Any, Iterator, Mapping
from unittest.mock import Mock

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.dependencies import models as fastapi_dependencies
from fastapi.testclient import TestClient
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT.parent / "examples"
sys.path.insert(0, str(ROOT / "src"))

from cmapi.core.auth import Authenticator, Jwks                      # noqa: E402
from cmapi.core.clients.kube import KubeClient, KubeError            # noqa: E402
from cmapi.core.context import build_context                        # noqa: E402
from cmapi.core.db import Database                                  # noqa: E402
from cmapi.core.db.migrate import run as migrate                    # noqa: E402
from cmapi.core.git.base import HostGitProvider                     # noqa: E402
from cmapi.core.ports import Finding, PrRef, PrStatus               # noqa: E402
from cmapi.core.registry import ImportSource                        # noqa: E402
from cmapi.main import create_app                                   # noqa: E402
from cmapi.core.ratelimit import DEFAULTS as RATE_LIMIT_CLASSES, Limit, RateLimiter   # noqa: E402
from cmapi.settings import Settings                                 # noqa: E402

DB_URL = os.environ.get("CMAPI_TEST_DATABASE_URL", "postgresql://cmapi:cmapi@127.0.0.1:55432/cmapi")
ISSUER = "https://keycloak.test/realms/cmapi"
AUDIENCE = "cmapi-nonprod"

# One session per database (#271). fresh_db truncates the request tables before each test, so a second session on the same
# database deletes this one's rows mid-test, and a test fails with a 404 that is not the code's. A session-level advisory
# lock, held on its own connection until the session ends, turns that into an immediate refusal that names the cause.
SESSION_LOCK_KEY = 0x636D617069  # "cmapi" in ASCII
SESSION_LOCK_EXIT = 75  # EX_TEMPFAIL of sysexits.h, "try again later": pytest's own codes are 0 to 5, and 3 is its internal error
_SESSION_LOCK = pytest.StashKey[Any]()
_SESSION_LOCK_TRIED = pytest.StashKey[bool]()


def _hold_the_database(session: pytest.Session) -> None:
    import psycopg

    if session.config.stash.get(_SESSION_LOCK_TRIED, False):
        return
    session.config.stash[_SESSION_LOCK_TRIED] = True
    # SQLAlchemy's form (postgresql+psycopg://) works for the app's engine; libpq wants the plain scheme.
    conninfo = re.sub(r"^postgres(?:ql)?\+\w+://", "postgresql://", DB_URL)
    try:
        conn = psycopg.connect(conninfo, autocommit=True, connect_timeout=5)
    except psycopg.Error:
        # No database, or a URL libpq cannot read (its message quotes the URL, password and all, so it is not shown): the
        # tests that need the database fail on their own, as they did before the lock.
        return
    if not conn.execute("select pg_try_advisory_lock(%s)", (SESSION_LOCK_KEY,)).fetchone()[0]:
        where = f"{conn.info.host}:{conn.info.port}/{conn.info.dbname}"  # from the connection: never the URL's credentials
        conn.close()
        pytest.exit(f"another service-test session holds the database {where} (advisory lock {SESSION_LOCK_KEY}): its fixtures "
                    "truncate the request tables, so two sessions would delete each other's rows. Wait for it to end, or set "
                    "CMAPI_TEST_DATABASE_URL to a database of your own.", returncode=SESSION_LOCK_EXIT)
    session.config.stash[_SESSION_LOCK] = conn


def pytest_sessionstart(session: pytest.Session) -> None:
    _hold_the_database(session)  # before collection, when this file is an initial conftest (pytest tests/service, ...)


def pytest_collection_finish(session: pytest.Session) -> None:
    # pytest calls pytest_sessionstart only for initial conftests. `pytest tests` from cmapi/ loads this file while collecting,
    # after the session started, so the lock is taken here instead: still before any fixture or test runs.
    _hold_the_database(session)


def pytest_sessionfinish(session: pytest.Session) -> None:
    conn = session.config.stash.get(_SESSION_LOCK, None)
    if conn is not None:
        conn.close()  # the advisory lock is the connection's: closing it releases the lock


# --------------------------------------------------------------------------- tokens

class Keys:
    def __init__(self):
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "test-kid-1"
        pub = self.private.public_key()
        self.jwk = {**jwt.algorithms.RSAAlgorithm.to_jwk(pub, as_dict=True), "kid": self.kid, "use": "sig", "alg": "RS256"}
        self.pem = self.private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption())

    def token(self, username: str, *, roles=(), groups=(), employee_id="1001", sub=None, aud=AUDIENCE, iss=ISSUER,
              exp_in=300, client="cmapi-portal", extra: Mapping[str, Any] | None = None, kid=None, alg="RS256",
              typ: str | None = "at+jwt") -> str:
        """`typ` is the JOSE header: an access token of cmapi's realm has at+jwt (RFC 9068). None removes the header type."""
        now = int(time.time())
        claims = {"iss": iss, "aud": [aud, "account"], "sub": sub or f"sub-{username}", "azp": client, "iat": now,
                  "exp": now + exp_in, "preferred_username": username, "email": f"{username}@ephico2real.com",
                  "given_name": username.title(), "family_name": "Doe", "groups": list(groups),
                  "resource_access": {aud: {"roles": list(roles)}}}
        if employee_id:
            claims["employee_id"] = employee_id
        claims.update(extra or {})
        headers = {"kid": kid or self.kid, "typ": typ}      # PyJWT deletes a header typ that is None, and writes JWT when the key is absent
        if alg == "none":
            return jwt.encode(claims, key=None, algorithm="none", headers=headers)
        return jwt.encode(claims, self.pem, algorithm=alg, headers=headers)


@pytest.fixture(scope="session")
def keys() -> Keys:
    return Keys()


# --------------------------------------------------------------------------- fakes

class FakeGit(HostGitProvider):
    """An in-memory Git host: branches are dicts of files; a PR is a record with statuses."""

    def __init__(self):
        self.branches: dict[str, dict[str, str]] = {"main": {"README.md": "cluster-configs (test)\n"}}
        self.heads: dict[str, str] = {"main": "a" * 40}
        self.main_history: list[str] = ["a" * 40]
        self.prs: dict[int, dict[str, Any]] = {}
        self.statuses: dict[str, dict[str, str]] = {}
        self.commits: list[str] = ["aaaaaaaa initial"]
        self.based_on: dict[str, dict[str, str]] = {}
        self.repository = "cmapi/cluster-configs-test"
        self.default_branch = "main"
        self.web_url = "https://git.test"
        self.down = False
        self.owners: dict[str, tuple[str, str]] = {}
        self.based_on_sha: dict[str, str] = {}
        self.pushes: list[str] = []
        self.submodules: set[str] = set()          # paths whose entry is a submodule (a gitlink), for list_folder

    def _check(self):
        if self.down:
            from cmapi.core.git.base import GitUnavailable
            raise GitUnavailable("fake git is down")

    def _sha(self, branch: str) -> str:
        import hashlib
        h = hashlib.sha1(("".join(sorted(f"{k}={v}" for k, v in self.branches[branch].items()))).encode()).hexdigest()
        self.heads[branch] = h
        if branch == "main":
            self.main_history.append(h)
        return h

    def branch_head(self, branch):
        self._check()
        return self.heads.get(branch) if branch in self.branches else None

    def _branch_of(self, ref):
        self._check()
        ref = ref or "main"
        # Only a branch that still exists: a merged branch is deleted and its head stays in self.heads, and a later head with
        # the same content has the same hash here (#154).
        branch = ref if ref in self.branches else next((b for b, h in self.heads.items() if h == ref and b in self.branches), None)
        if branch is None:
            from cmapi.core.git.base import GitUnavailable
            raise GitUnavailable(f"no branch {ref}")
        return branch

    def read_folder(self, path, ref=None):
        branch = self._branch_of(ref)
        # The .yaml files directly in the folder, as github.py, gitea.py and workspace.py list one folder, not its subfolders (#578).
        prefix = path.rstrip("/") + "/"
        files = {p: t for p, t in self.branches[branch].items()
                 if p.startswith(prefix) and "/" not in p[len(prefix):] and p.endswith(".yaml")}
        return files, self.heads[branch]

    def list_folder(self, path, ref=None):
        """Every path under the folder, at any depth, as the real listings give it (#616). A path in submodules is one."""
        branch = self._branch_of(ref)
        prefix = path.rstrip("/") + "/"
        return ({p: ("commit" if p in self.submodules else "blob") for p in self.branches[branch] if p.startswith(prefix)},
                self.heads[branch])

    def contains(self, revision, sha):
        self._check()
        history = self.main_history
        return revision == sha or (revision in history and sha in history and history.index(sha) <= history.index(revision))

    def changed_paths(self, head):
        self._check()
        branch = next(b for b, h in self.heads.items() if h == head and b in self.branches)      # as in read_folder (#154)
        before, after = self.based_on.get(branch, self.branches[branch]), self.branches[branch]
        return {p for p in set(before) | set(after) if before.get(p) != after.get(p)}

    def find_pr(self, branch):
        for n, p in self.prs.items():
            # As the adapters (#812): only a PR into main is the branch's; a test may add one into another base.
            if p["branch"] == branch and p["state"] == "open" and p.get("base", "main") == "main":
                return PrRef(n, p["url"], branch, self.heads[branch], body=p.get("body"))
        return None

    def push_request_branch(self, req):
        """The Git layer's contract (#286), in memory: the branch from main with the plan's files. A branch that exists is
        adopted when it is this request's with these files, replaced when it is this request's stale attempt of this plan,
        refused otherwise (#797)."""
        from cmapi.core.git.base import PushResult
        from cmapi.core.git.workspace import BranchRefused, request_branch

        self._check()
        branch = request_branch(req.cluster_id, req.request_id)
        base = self.heads["main"]
        want = dict(self.branches["main"])
        for p, t in req.files.items():
            if t is None:
                want.pop(p, None)
            else:
                want[p] = t
        if branch in self.branches:
            owner = self.owners.get(branch)
            if owner == (req.request_id, req.plan_hash) and self.branches[branch] == want:
                return PushResult(self.heads[branch], self.based_on_sha.get(branch, base), "adopted")
            if owner != (req.request_id, req.plan_hash):
                raise BranchRefused(f"branch {branch} exists and its head is not cmapi's commit for {req.request_id}")
        self.branches[branch] = want
        self.based_on[branch] = dict(self.branches["main"])
        self.based_on_sha[branch] = base
        self.owners[branch] = (req.request_id, req.plan_hash)
        self.pushes.append(branch)
        return PushResult(self._sha(branch), base, "created")

    def open_pr(self, branch, head, title, body):
        self._check()
        if (pr := self.find_pr(branch)) is not None:
            return pr
        assert branch in self.branches and self.heads[branch] == head, "PR opened on a head that is not the pushed one"
        n = len(self.prs) + 1
        self.prs[n] = {"branch": branch, "base": "main", "state": "open", "title": title, "body": body,
                       "url": f"https://git.test/pulls/{n}", "merge_sha": None}
        return PrRef(n, self.prs[n]["url"], branch, head, body=body)

    def comment(self, pr, text):
        self.prs[pr.number].setdefault("comments", []).append(text)

    def delete_branch(self, branch, expected):
        if branch not in self.branches:
            return True
        if self.heads.get(branch) != expected:
            return False
        del self.branches[branch]
        return True

    def list_open(self, prefix):
        return [PrRef(n, p["url"], p["branch"], self.heads.get(p["branch"], ""), body=p.get("body")) for n, p in self.prs.items()
                if p["state"] == "open" and p["branch"].startswith(prefix)]

    def list_branches(self, prefix):
        return {b: self.heads[b] for b in self.branches if b.startswith(prefix)}

    def pr_branches(self, prefix, since):
        """Every PR's head branch, open or closed: each PR of this in-memory host was opened during the test (#855). Like
        list_branches, it answers while `down`, so a test that takes the host down keeps the outcome it had before #855."""
        return {p["branch"] for p in self.prs.values() if p["branch"].startswith(prefix)}

    def branch_time(self, sha):
        return 0

    def request_of(self, sha):
        branch = next((b for b, h in self.heads.items() if h == sha and b in self.branches), None)
        return (self.owners.get(branch) or (None,))[0]

    def attempt_of(self, sha):
        branch = next((b for b, h in self.heads.items() if h == sha and b in self.branches), None)
        owner = self.owners.get(branch)
        return tuple(owner) if owner else None

    def pr_status(self, pr):
        self._check()
        p = self.prs[pr.number]
        head = self.heads[pr.branch] if pr.branch in self.heads else pr.head_sha
        checks = {k: ("success" if v == "success" else "pending" if v == "pending" else "failure")
                  for k, v in self.statuses.get(head, {}).items()}
        return PrStatus(state=p["state"], checks=checks, merge_sha=p["merge_sha"], head_sha=head, base=p.get("base", "main"))

    def set_check(self, sha, context, state, description, target_url=None):
        self._check()
        self.statuses.setdefault(sha, {})[context] = state

    def merge(self, pr, expected_head):
        """The merge lands on the PR's base as it is now: the hosts' merge endpoints name no base (#818, #827 item 3)."""
        self._check()
        p = self.prs[pr.number]
        if p["state"] != "open":
            # GitHub: 405 "if merge cannot be performed"; Gitea: 405 "The PR is already merged" (#839).
            from cmapi.core.git.base import NotMergeable
            raise NotMergeable(f"merge PR {pr.number}: the pull request is {p['state']}")
        assert self.heads[pr.branch] == expected_head, "head moved"
        required = self.statuses.get(expected_head, {})
        assert all(required.get(c) == "success" for c in ("ci/kubeconform", "ci/kyverno", "cmapi/check")), "protection refused the merge"
        target = p.get("base", "main")
        base = self.based_on.get(pr.branch)
        if base is None:
            self.branches[target] = dict(self.branches[pr.branch])
        else:
            # A merge, as a host makes it: the target keeps what it gained since the branch left main, and takes the branch's
            # own changes. Copying the branch over the target would drop a path added to it before the merge (#616).
            merged, branch = dict(self.branches[target]), self.branches[pr.branch]
            for path in set(base) | set(branch):
                if base.get(path) != branch.get(path):
                    if path in branch:
                        merged[path] = branch[path]
                    else:
                        merged.pop(path, None)
            self.branches[target] = merged
        merge_sha = self._sha(target)
        p["state"], p["merge_sha"] = "merged", merge_sha
        if target == "main":
            self.commits.append(f"{merge_sha[:8]} Merge {pr.branch}")
        del self.branches[pr.branch]
        return merge_sha

    def retarget(self, number: int, base: str) -> None:
        """A person changes an open PR's base, as GitHub's and Gitea's "update a pull request" do (#818)."""
        assert self.prs[number]["state"] == "open", "the base of a merged or closed PR is not changed here"
        self.branches.setdefault(base, dict(self.branches["main"]))
        self.heads.setdefault(base, self.heads["main"])
        self.prs[number]["base"] = base

    def close(self, pr, comment):
        self.prs[pr.number]["state"] = "closed"
        self.prs[pr.number]["comment"] = comment

    def log(self, n=20):
        return list(reversed(self.commits))[:n]

    # test helper: a hand edit on the bot branch after approval
    def tamper(self, branch: str, path: str, text: str) -> None:
        self.branches[branch][path] = text
        self._sha(branch)


class FakeWrites:
    """A fake deliverer's prepared writes. The client builds each write before the first is sent (KubeClient.prepare_apply,
    #1048's review); a fake has nothing to build, so its prepared write is its own `apply` or `delete`, called when
    ApplyDelivery sends it."""

    def prepare_apply(self, doc):
        return partial(self.apply, doc)

    def prepare_delete(self, kind, namespace, name):
        return partial(self.delete, kind, namespace, name)


def deliverer_mock() -> Mock:
    """A Mock deliverer whose prepared writes call its `apply` and `delete` when they are sent, so that a test reads what was
    written from those, as before ApplyDelivery built every request first (KubeClient.prepare_apply, #1048's review)."""
    client = Mock()
    client.prepare_apply.side_effect = lambda doc: partial(client.apply, doc)
    client.prepare_delete.side_effect = lambda kind, namespace, name: partial(client.delete, kind, namespace, name)
    return client


def sent_paths(monkeypatch, write) -> list[str]:
    """The raw path of each request that `write(client)` sends with a real KubeClient, over a transport that answers 200: what
    the API server receives, as httpx encodes it, the query left out."""
    paths: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.raw_path.decode().split("?")[0])
        return httpx.Response(200, json={"kind": "Status"})

    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(answer)))
    with closing(KubeClient("CRC", "https://cluster.invalid", "test")) as client:
        write(client)
    return paths


class FakeKube(FakeWrites, KubeClient):
    """One cluster in memory: namespaces, quotas and limit ranges, applied by the deliverer.

    #302: `served_groups` is what API discovery serves (empty: Kyverno is not installed, as on CRC), `forbidden_kinds` the
    kinds whose list answers 403, and `calls` each discovery and list call by kind, so a test can show that no call was made.
    A list with `limit` pages by `continue`, as the API server does.

    The watch is silent by default: the suite's tests relist the cache (`_list`) where they need it current. A test that holds a
    cache list across a change, and needs the change seen without a relist, sets `live_watch`: then each apply and delete is a
    watch event (ADDED, MODIFIED, DELETED) after the resourceVersion the watch gives, as the API server serves one (#751)."""

    verified = True                 # as the client of an import whose TLS is verified (KubeClient.verified)

    def __init__(self, cluster_id="CRC", identity="system:serviceaccount:cmapi-system:cmapi-reader"):
        self.cluster_id, self.identity = cluster_id, identity
        self.objects: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.rv = 1
        self.applied: list[str] = []
        self.unreachable = False
        self.served_groups: set[str] = set()
        self.forbidden_kinds: set[str] = set()
        self.calls: list[str] = []
        self.live_watch = False
        self._events: list[tuple[int, str, dict[str, Any]]] = []    # (resourceVersion, kind, event), only with live_watch
        self._changed = threading.Condition()

    def close(self):
        pass

    def _k(self, kind, ns, name):
        return (kind, ns or "", name)

    def version(self):
        if self.unreachable:
            from cmapi.core.clients.kube import ClusterUnreachable
            raise ClusterUnreachable("fake cluster down")
        return "v1.35.6-fake"

    def whoami(self):
        return self.identity

    def served(self, group_version):
        self.calls.append(f"discovery {group_version}")
        if self.unreachable:
            from cmapi.core.clients.kube import ClusterUnreachable
            raise ClusterUnreachable("fake cluster down")
        return group_version in self.served_groups

    def list(self, kind, namespace=None, label_selector=None, resource_version=None, *, limit=None, continue_=None):
        self.calls.append(kind)
        if kind in self.forbidden_kinds:
            raise KubeError(403, f"list {kind}", "forbidden")
        items = [o for (k, ns, _), o in self.objects.items() if k == kind and (namespace is None or ns == namespace)]
        if limit is None:
            return {"items": items, "metadata": {"resourceVersion": str(self.rv)}}
        items.sort(key=lambda o: (o["metadata"].get("namespace", ""), o["metadata"]["name"]))
        start = int(continue_ or 0)
        more = start + limit < len(items)
        return {"items": items[start:start + limit],
                "metadata": {"resourceVersion": str(self.rv), **({"continue": str(start + limit)} if more else {})}}

    def get_object(self, kind, namespace, name):
        if kind in ("ServiceAccount", "RoleBinding"):
            # The reader's grant: list, not get (deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml, #748).
            raise KubeError(403, f"get {kind}", "forbidden: the reader may list ServiceAccounts and RoleBindings, not get them")
        return self.objects.get(self._k(kind, namespace, name))

    def watch(self, kind, resource_version, timeout_seconds=300):
        if not self.live_watch:
            time.sleep(0.05)
            return iter(())
        since = int(resource_version or 0)

        def due():
            return [ev for rv, k, ev in self._events if k == kind and rv > since]

        with self._changed:
            self._changed.wait_for(due, timeout=0.05)
            return iter(due())

    def _emit(self, kind: str, kind_of_change: str, obj: dict[str, Any]) -> None:
        """One watch event at the current resourceVersion, carried in the object's metadata as the API server sets it."""
        if not self.live_watch:
            return
        event = {"type": kind_of_change, "object": {**obj, "metadata": {**obj["metadata"], "resourceVersion": str(self.rv)}}}
        with self._changed:
            self._events.append((self.rv, kind, event))
            self._changed.notify_all()

    def apply(self, doc, field_manager="cmapi-deliverer"):
        kind, meta = doc["kind"], doc["metadata"]
        key = self._k(kind, meta.get("namespace"), meta["name"])
        obj = dict(doc)
        if kind == "ResourceQuota":
            obj = {**doc, "status": {"hard": dict(doc["spec"]["hard"]), "used": {k: "0" for k in doc["spec"]["hard"]}}}
        if kind == "Namespace":
            obj = {**doc, "status": {"phase": "Active"}}
            # The API server gives an object its UID when it makes it, and an apply to it keeps it (#765: a delete is bound
            # to the UID it read). An adoption's write carries the UID its plan read.
            held = (self.objects.get(key) or {}).get("metadata", {})
            uid = doc["metadata"].get("uid") or held.get("uid") or str(uuid.uuid4())
            obj["metadata"] = {**doc["metadata"], "creationTimestamp": datetime.now(timezone.utc).isoformat(), "uid": uid}
            obj["metadata"]["resourceVersion"] = str(self.rv + 1)
        existed = key in self.objects
        self.objects[key] = obj
        self.rv += 1
        self._emit(kind, "MODIFIED" if existed else "ADDED", obj)
        self.applied.append(f"{kind}/{meta.get('namespace', '')}/{meta['name']}")
        return obj

    def create(self, doc):
        """POST: a create-only write, 409 AlreadyExists when the name is held (the API conventions' "name idempotency")."""
        meta = doc["metadata"]
        if self._k(doc["kind"], meta.get("namespace"), meta["name"]) in self.objects:
            raise KubeError(409, f"create {doc['kind']} {meta['name']}", "AlreadyExists")
        return self.apply(doc)

    def delete(self, kind, namespace, name, *, uid=None, resource_version=None):
        held = self.objects.get(self._k(kind, namespace, name))
        if uid is not None and held is not None and held.get("metadata", {}).get("uid") != uid:
            # DeleteOptions.preconditions: "If not possible, a 409 Conflict status will be returned."
            raise KubeError(409, f"delete {kind} {name}", f"Precondition failed: UID in precondition: {uid}, "
                                                          f"UID in object meta: {held.get('metadata', {}).get('uid')}")
        if resource_version is not None and held is not None and held["metadata"].get("resourceVersion") != resource_version:
            raise KubeError(409, f"delete {kind} {name}",
                            f"Precondition failed: ResourceVersion in precondition: {resource_version}, "
                            f"ResourceVersion in object meta: {held['metadata'].get('resourceVersion')}")
        obj = self.objects.pop(self._k(kind, namespace, name), None)
        gone = [] if obj is None else [(kind, obj)]
        if kind == "Namespace":
            for key in [k for k in self.objects if k[1] == name]:
                gone.append((key[0], self.objects.pop(key)))
        self.rv += 1
        for k, o in gone:
            self._emit(k, "DELETED", o)

    def add_unmanaged_namespace(self, name: str):
        # "Every Kubernetes object also has a UID" (kubernetes.io, Object Names and IDs): a delete's plan reads it (#1051).
        self.objects[self._k("Namespace", None, name)] = {"kind": "Namespace",
                                                          "metadata": {"name": name, "labels": {}, "uid": str(uuid.uuid4())}}


class FakeValidator:
    def __init__(self):
        self.findings: list[Finding] = []
        self.calls = 0
        self.previous: list = []        # the previous folder that each call gave (#212: a held value is not refused)
        self.held: list[Finding] = []   # the failures that a previous version holds, given to a caller that asks (#248)

    def validate(self, files, cluster_id, environment, previous=None, held=None):
        self.calls += 1
        self.previous.append(previous)
        if held is not None:
            held.extend(self.held)
        return list(self.findings)


class OneSecret(ImportSource):
    """The import of the fake cluster, and `more`: other imports a test adds, listed after it (#92: a stand-in's)."""

    def __init__(self, cluster_id="CRC", more: tuple[dict[str, Any], ...] = ()):
        self.cluster_id, self.more = cluster_id, more
        self.issuers: list[dict[str, Any]] = []     # the token-issuer imports (#24): none unless a test adds one

    def issuer_imports(self, cluster_id=None):
        return [s for s in self.issuers if cluster_id is None or s["labels"].get("cmapi.net/cluster-id") == cluster_id]

    def list(self):
        return [{"name": "cmapi-cluster-crc", "labels": {"cmapi.net/secret-type": "cluster", "cmapi.net/cluster-id": self.cluster_id},
                 "annotations": {}, "data": {"apiUrl": "https://fake.cluster:6443", "token": "fake-token-1234567890"}},
                *self.more]


# --------------------------------------------------------------------------- the app

@pytest.fixture(scope="session")
def test_config(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("config")
    for name in ("instance.yaml", "approval-rules.yaml", "authz-roles.yaml", "tiers.yaml", "expiration.yaml"):
        (d / name).write_text((EXAMPLES / "instances" / "nonprod" / name).read_text())
    (d / "metadata-keys.yaml").write_text((EXAMPLES / "cluster-configs" / "policies" / "metadata-keys.yaml").read_text())
    (d / "instance.yaml").write_text((d / "instance.yaml").read_text()
                                     .replace("https://sso.ephico2real.com/realms/ephico2real", ISSUER)
                                     .replace("repository: caas/cluster-configs-nonprod", "repository: cmapi/cluster-configs-test"))
    (d / "clusters.yaml").write_text("clusters:\n  CRC:\n    environment: dev\n    gitopsPath: clusters/CRC\n"
                                     "    labels: {region: us-central}\n    simulatedCapacity: {cpu: 64, memory: 256Gi}\n")
    (d / "capacity.yaml").write_text("overcommit:\n  dev: {cpu: 2.0, memory: 1.25}\n  rnd: {cpu: 2.0, memory: 1.25}\n"
                                     "targets:\n  dev: {commitment: {warn: 0.85, critical: 0.95}}\n  rnd: {commitment: {warn: 0.85, critical: 0.95}}\n")
    (d / "integrations.yaml").write_text("delivery:\n  mode: apply\n  syncTimeout: 30s\nsyncSignal:\n  default: poll\n  pollInterval: 1s\n")
    # No shadow period on the suite's instance, so the tests of the verdicts read them from the first sweep as before #27; the
    # shadow period (30 days by default, docs/03) has its own tests in test_capacity_analysis_27_29.py.
    (d / "analysis.yaml").write_text("shadowDays: 0\n")
    return d


@pytest.fixture(scope="session")
def database() -> Iterator[Database]:
    os.environ["CMAPI_DATABASE_URL"] = DB_URL
    from cmapi.settings import settings
    settings.cache_clear()
    migrate(["head"])
    db = Database(DB_URL)
    try:
        yield db
    finally:
        db.dispose()        # both pools, the API's and the probes' (#1207)


@pytest.fixture
def fresh_db(database: Database) -> Database:
    with database.engine.begin() as c:
        # The usage tables of #310, the operations tables of #26, the Git webhook's deliveries of #783 and the KPI tables of #147
        # and #27 are truncated where the
        # migrations made them: a run of an older src (the before-run of a fix) migrates to its own head, without them.
        usage = [t for t in ("analysis_sweeps", "namespace_verdicts", "capacity_snapshots", "capacity_reservations",
                             "operation_steps", "operations", "webhook_deliveries", "component_samples", "kpi_exports",
                             "adoption_scans",
                             "recommendations", "capacity_reports")
                 if c.execute(text("SELECT to_regclass(:t)"), {"t": t}).scalar() is not None]
        c.execute(text("TRUNCATE change_requests, request_events, approvals, jobs, audit_events, admin_switches, "
                       "approval_notifications, expiration_notices, policy_rejections"
                       + "".join(f", {t}" for t in usage) + " RESTART IDENTITY CASCADE"))
    return database


# The rate limits of the suite's worlds (#689): high enough that no test meets them. One test sends hundreds of calls a second
# as one person, which no client does; the instance's own limits are tested in test_rate_limits_689.py, which passes
# instance_rate_limits=True.
UNLIMITED = {kind: Limit(1e9, 10**9) for kind in RATE_LIMIT_CLASSES}


@contextmanager
def build_world(config_dir: Path, keys: Keys, monkeypatch, *, instance_rate_limits: bool = False, metrics_port: int = 0,
                more_imports: tuple[dict[str, Any], ...] = (), real_clients: frozenset[str] = frozenset()):
    """The app on one configuration folder, with fakes wired in: yields (client, ctx, git, kube, validator, keys).

    `more_imports` are imports listed beside the fake cluster's, and each cluster of `real_clients` is read with cmapi's own
    KubeClient instead of the fake: a test's server stands in for its API (#92)."""
    git, kube, validator = FakeGit(), FakeKube(), FakeValidator()
    monkeypatch.setenv("CMAPI_DATABASE_URL", DB_URL)
    s = Settings(config_dir=config_dir, database_url=DB_URL, git_provider="gitea", git_url="https://git.test/api/v1",
                 git_token="t", cursor_key="k", link_key="l", metrics_port=metrics_port, imports_dir=None, component_sample_seconds=0,
                 kube_token_file=Path("/nonexistent"), kube_ca_file=Path("/nonexistent"))
    import cmapi.core.context as context_mod
    monkeypatch.setattr(context_mod, "make_provider", lambda *a, **k: git)
    monkeypatch.setattr(context_mod, "CliValidator", lambda *a, **k: validator)
    ctx = build_context(s, start_registry=False, import_source=OneSecret(more=more_imports))
    ctx.registry.client_factory = lambda cid, *a, **k: KubeClient(cid, *a, **k) if cid in real_clients else kube
    ctx.registry.start_caches = True
    ctx.registry.refresh()
    assert ctx.registry.clusters["CRC"].status == "connected", ctx.registry.clusters["CRC"].findings
    ctx.registry.cache("CRC").wait_ready(5)
    ctx.registry.clusters["CRC"].nodes.wait_ready(5)      # #302: the node watch's first list, so no test races it
    ctx.deliverer_factory = lambda cid: kube
    ctx.auth = Authenticator(ISSUER, AUDIENCE, Jwks(ISSUER, "https://keycloak.test/certs", fetch=lambda url: [keys.jwk]))
    if not instance_rate_limits:
        ctx.limiter = RateLimiter(limits=dict(UNLIMITED))
    app = create_app(s, ctx)
    try:
        with TestClient(app) as client:
            yield client, ctx, git, kube, validator, keys
    finally:
        ctx.registry.stop()
        free_ended_apps()


def free_ended_apps() -> None:
    """Drop FastAPI's references to the routes and dependencies of the apps built so far, so an app that ended is freed.

    FastAPI 0.162.2 keeps each endpoint and dependency it classifies in three process-wide lru_caches of 4096 entries
    (fastapi/dependencies/models.py:55-68 and :137-226), and through them every app of the run and its AppContext. By
    test_operations_26 in a CI shard the heap held about 8 million objects, a full collection paused the process for 4.0 s
    (measured locally), and one inside the first /readyz spent its 2.5 s deadline (#1228). A running app only classifies
    its callables again. The names are FastAPI's own: an upgrade that renames them fails here, not silently."""
    for cached in (fastapi_dependencies._is_gen_callable_cached, fastapi_dependencies._is_async_gen_callable_cached,
                   fastapi_dependencies._is_coroutine_callable_cached):
        cached.cache_clear()


@pytest.fixture(autouse=True)
def _free_apps_after_each_test() -> Iterator[None]:
    """The apps that a test builds without build_world (create_app, api_app, openapi_document) are freed too (#1228)."""
    yield
    free_ended_apps()


@pytest.fixture
def world(test_config: Path, fresh_db: Database, keys: Keys, monkeypatch):
    """The app with fakes wired in: returns (client, ctx, git, kube, validator, keys)."""
    with build_world(test_config, keys, monkeypatch) as w:
        yield w
