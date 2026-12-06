"""Story #27, criterion 3: "Email approval links enforce identity and current request state; notification retries do not
duplicate approvals" (#997). Owner decision 33, 2026-12-05: an email approval link only opens the request, and approving
happens in the portal with the person's own sign-in.

Each test starts from the message that the email channel really sends (channel_notify through EmailChannel, SMTP faked at
EmailChannel._send) and takes the request ID and the link ID out of its link. Then:

1. The link grants nothing by itself. Its request ID and link ID ride in the URL's fragment, which a browser or a mail scanner
   never sends to a server (RFC 3986, section 3.5). No operation of the API names a parameter for the link, and every route
   answers the link, as a query, a bearer token or a cookie, exactly as it answers no credential at all: 401 on each route that
   takes a token. Opening the request the link names, and a GET or HEAD of a decision, changes nothing (RFC 9110, 9.2.1).
2. A person signed in without the approver role for that request cannot approve or reject it, link or not: 403.
3. A request already approved, rejected or cancelled answers :approve and :reject with 409 not-pending and its current state,
   and two approvals sent at once from the same email make one decision.
4. A notification sent again records no approval. A stale worker sends no message at all:
   test_third_pass_converged.py::test_stale_channel_notify_sends_no_message.

The research behind each check is in docs/reviews/2026-12-05-issue-997/README.md."""
from __future__ import annotations

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import func, select

from cmapi.core.authz import RolePolicy
from cmapi.core.channels import EmailChannel
from cmapi.core.db.models import ApprovalNotificationRow, ApprovalRow, AuditEventRow, JobRow, RequestEventRow
from cmapi.core.db.repo import JobRepo, RequestRepo
from cmapi.core.docs import api_routes
from test_decisions_story_18 import PLATFORM, decision_state, pending
from test_flow import AMY, OLA, auth, run_jobs

PORTAL = "https://portal.example.com"


def emailed(world, monkeypatch, namespace: str = "payments-mail") -> tuple[str, dict[str, str], list[str]]:
    """A request that waits for approver-platform, and the message the email channel sent for it: (request ID, the link's
    query as the portal reads it, every message body sent)."""
    client, ctx, git, kube, validator, keys = world
    monkeypatch.setitem(ctx.integrations, "notifier", {"smtp": {"host": "smtp.test"}})
    monkeypatch.setitem(ctx.cfg.raw_instance["instance"], "portalUrl", PORTAL + "/")
    sent: list[str] = []
    monkeypatch.setattr(EmailChannel, "_send", lambda self, to, subject, body: sent.append(body))
    rid = pending(client, keys, namespace)
    assert "channel_notify" in run_jobs(ctx)
    [body] = sent
    [url] = [word for word in body.split() if word.startswith(PORTAL)]
    parts = urlsplit(url)
    tab, _, query = parts.fragment.partition("?")
    link = {name: values[0] for name, values in parse_qs(query).items()}
    assert (parts.scheme, parts.netloc, parts.path, parts.query) == ("https", "portal.example.com", "/", ""), url
    assert tab == f"{ctx.cfg.name}/approvals" and link["request"] == rid, url
    return rid, link, sent


def decide(client, keys, rid: str, verb: str, who: str, link: dict[str, str], **identity):
    body = {"comment": "Use the medium tier"} if verb == "reject" else {}
    return client.post(f"/api/v1/requests/{rid}:{verb}", params=link, json=body, headers=auth(keys, who, **identity))


def is_problem(response) -> bool:
    return response.headers.get("content-type", "").startswith("application/problem+json")


def count(ctx, model, *where) -> int:
    with ctx.db.session() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where))


# ------------------------------------------------------------------ 1. the link grants nothing by itself

def test_the_link_names_the_request_in_its_fragment_and_its_id_is_the_recorded_one(world, monkeypatch):
    """The request ID and the link ID are in the fragment only: the request a browser or a mail scanner sends for the link is
    GET / with no query, so no server receives either of them (RFC 3986, section 3.5). The link ID is the one channel_notify
    recorded with the message, and it is no credential (the next tests)."""
    client, ctx, git, kube, validator, keys = world
    rid, link, sent = emailed(world, monkeypatch)
    assert set(link) == {"request", "link"}
    with ctx.db.session() as s:
        [row] = s.scalars(select(ApprovalNotificationRow).where(ApprovalNotificationRow.channel == "email")).all()
    assert (row.request_id, row.kind, row.link_id) == (rid, "pending", link["link"])
    assert "This link opens the request; approving happens in the portal with your own sign-in." in sent[0]


def test_no_route_takes_the_link_as_a_credential(world, monkeypatch, tmp_path):
    """Every route and method of the service, HEAD included, with each path parameter filled in: the link as a query, as a
    bearer token and as a cookie gets the answer that no credential gets, status and problem code. That is 401 on each route
    that takes a sign-in, the decisions included. The two webhook receivers run with a secret, as a deployment that turns them
    on does, so they refuse it with their own checks: Argo CD 401 webhook-token-invalid, the Git host 403
    webhook-signature-invalid; without a secret both answer 404 before any check. Nothing of the request, its events, its
    approvals, the audit or the job queue changes."""
    client, ctx, git, kube, validator, keys = world
    rid, link, _ = emailed(world, monkeypatch)
    (tmp_path / "CRC").write_text("test-cluster-token")
    monkeypatch.setattr(ctx.settings, "argocd_webhook_tokens_dir", tmp_path)
    monkeypatch.setattr(ctx.settings, "git_webhook_secret", "test-git-secret")
    document = client.app.openapi()
    names = {p["name"].lower() for item in document["paths"].values() for op in item.values() if isinstance(op, dict)
             for p in op.get("parameters", [])}
    assert not names & {"link", "linkid", "link_id"}, "an operation names a parameter for the email link"

    values = {"request_id": rid, "cluster_id": "CRC", "id": "CRC", "ns": "payments-mail"}
    before = decision_state(ctx)
    answers: dict[tuple[str, str], list[tuple[int, str | None]]] = {}
    for route in api_routes(client.app):          # the routes of the included routers too (FastAPI 0.137.0 and later)
        path = re.sub(r"{(\w+)}", lambda m: values.get(m.group(1), "x"), route.path_format)
        for method in sorted(route.methods):
            client.cookies.clear()
            plain = client.request(method, path)
            as_query = client.request(method, path, params=link)
            as_bearer = client.request(method, path, headers={"Authorization": f"Bearer {link['link']}"})
            client.cookies.set("link", link["link"])
            as_cookie = client.request(method, path, params={"request": rid})
            client.cookies.clear()
            # A HEAD answer has the headers of its GET and no body (RFC 9110, 9.3.2), so it has no code to read.
            answers[(method, route.path_format)] = [(r.status_code, r.json().get("code") if method != "HEAD" and is_problem(r)
                                                     else None) for r in (plain, as_query, as_bearer, as_cookie)]
    assert len(answers) > 100, f"only {len(answers)} operations were tried"
    differs = {op: codes for op, codes in answers.items() if len(set(codes)) != 1}
    assert differs == {}, f"the link changed the answer of: {differs}"
    schemes = {(m.upper(), p): {name for need in op.get("security") or [] for name in need}
               for p, item in document["paths"].items() for m, op in item.items() if isinstance(op, dict)}
    signed_in = {op for op, names in schemes.items() if "keycloak" in names}
    assert len(signed_in) > 100 and signed_in <= set(answers), signed_in - set(answers)
    granted = {op: answers[op] for op in signed_in if answers[op] != [(401, "unauthenticated")] * 4}
    assert granted == {}, f"a route that takes a sign-in answered the link with something other than 401: {granted}"
    heads = {path: answers[("HEAD", path)] for method, path in signed_in if method == "GET"}
    assert heads and all(codes == [(401, None)] * 4 for codes in heads.values()), heads
    for path, expected in (("argocd", (401, "webhook-token-invalid")), ("git", (403, "webhook-signature-invalid"))):
        assert answers[("POST", f"/api/v1/webhooks/{path}")] == [expected] * 4
    for verb in ("approve", "reject", "cancel"):
        assert answers[("POST", f"/api/v1/requests/{{request_id}}:{verb}")] == [(401, "unauthenticated")] * 4
    assert decision_state(ctx) == before


def test_an_unauthenticated_decision_from_the_link_is_401(world, monkeypatch):
    client, ctx, git, kube, validator, keys = world
    rid, link, _ = emailed(world, monkeypatch)
    before = decision_state(ctx)
    for verb, body in (("approve", {}), ("reject", {"comment": "no"})):
        r = client.post(f"/api/v1/requests/{rid}:{verb}", params=link, json=body)
        assert (r.status_code, r.json()["code"]) == (401, "unauthenticated"), r.text
        assert r.headers["www-authenticate"].startswith("Bearer"), r.headers
    assert decision_state(ctx) == before


def test_opening_the_request_from_the_link_changes_nothing(world, monkeypatch):
    """What the portal reads when the link opens the request, for the signed-in approver, records nothing. A GET or HEAD of a
    decision is never the decision: 405 (RFC 9110, 9.2.1: a resource MUST disallow an unsafe action on a safe method)."""
    client, ctx, git, kube, validator, keys = world
    rid, link, _ = emailed(world, monkeypatch)
    amy = auth(keys, "amy", **AMY)
    before = decision_state(ctx)
    for path in (f"/api/v1/requests/{rid}", f"/api/v1/requests/{rid}/events", f"/api/v1/requests/{rid}/approval-status"):
        r = client.get(path, params=link, headers=amy)
        assert r.status_code == 200, r.text
    mine = client.get("/api/v1/requests", params={"status": "pending_approval", "approver": "me", **link}, headers=amy)
    assert [item["requestId"] for item in mine.json()["items"]] == [rid], mine.text
    for verb in ("approve", "reject", "cancel"):
        for method in ("GET", "HEAD"):
            r = client.request(method, f"/api/v1/requests/{rid}:{verb}", params=link, headers=amy)
            assert (r.status_code, r.headers.get("allow")) == (405, "POST"), (method, verb, r.status_code, r.headers)
    assert decision_state(ctx) == before
    view = client.get(f"/api/v1/requests/{rid}", headers=amy).json()
    assert (view["status"], view["approval"]["approvals"]) == ("pending_approval", [])


# ------------------------------------------------------------------ 2. the sign-in decides, not the link

APPROVER_ELSEWHERE = {"roles": {"approver-rnd": {"inherits": ["cmapi-approver"], "environments": ["rnd"]}}}
NOT_THE_APPROVER = {
    "a requester": (dict(roles=["cmapi-requester"], groups=["/cmapi/app-cmapi-rbac-requester"]), "forbidden"),
    "a viewer in the approving group": (dict(roles=["cmapi-viewer"], groups=[PLATFORM]), "forbidden"),
    "the approval relay as a person": (dict(roles=["cmapi-approval-relay"], groups=[PLATFORM]), "forbidden"),
    "an approver of another group": (dict(roles=["cmapi-approver"], groups=["/cmapi/app-cmapi-rbac-approver-security"]), "not-eligible"),
    "an approver of another environment": (dict(roles=["approver-rnd"], groups=[PLATFORM]), "environment-forbidden"),
}


@pytest.mark.parametrize("person", NOT_THE_APPROVER)
def test_a_person_without_the_approver_role_for_the_request_cannot_decide_it(world, monkeypatch, person):
    client, ctx, git, kube, validator, keys = world
    rid, link, _ = emailed(world, monkeypatch)
    identity, code = NOT_THE_APPROVER[person]
    before = decision_state(ctx)
    stock = ctx.cfg.roles
    monkeypatch.setattr(ctx.cfg, "roles", RolePolicy(APPROVER_ELSEWHERE, {"rnd", "dev"}))
    try:
        refused = [decide(client, keys, rid, verb, "rex", link, **identity) for verb in ("approve", "reject")]
    finally:
        monkeypatch.setattr(ctx.cfg, "roles", stock)
    assert [(r.status_code, r.json()["code"]) for r in refused] == [(403, code)] * 2, [r.text for r in refused]
    assert decision_state(ctx) == before
    # The control: the same link, with an eligible person's own sign-in, approves.
    ok = decide(client, keys, rid, "approve", "amy", link, **AMY)
    assert (ok.status_code, ok.json()["status"]) == (200, "approved"), ok.text


# ------------------------------------------------------------------ 3. the current state decides, and one decision wins

@pytest.mark.parametrize("ending", ["approved", "rejected", "cancelled"])
def test_a_decided_request_answers_409_with_its_current_state(world, monkeypatch, ending):
    client, ctx, git, kube, validator, keys = world
    rid, link, _ = emailed(world, monkeypatch)
    if ending == "cancelled":
        first = client.post(f"/api/v1/requests/{rid}:cancel", headers=auth(keys, "ola", **OLA))
    else:
        first = decide(client, keys, rid, {"approved": "approve", "rejected": "reject"}[ending], "amy", link, **AMY)
    assert (first.status_code, first.json()["status"]) == (200, ending), first.text
    decided = decision_state(ctx)
    late = [decide(client, keys, rid, verb, "bob", link, **AMY) for verb in ("approve", "reject")]
    assert [(r.status_code, r.json()["code"], r.json().get("state")) for r in late] == [(409, "not-pending", ending)] * 2, \
        [r.text for r in late]
    assert decision_state(ctx) == decided


def test_the_api_document_shows_the_state_of_each_state_conflict(world):
    """Each route raises 409 not-pending and invalid-transition with the request's or operation's `state` (#998), so every
    example of the two codes in the API document shows it too, as read-unavailable shows its `state`."""
    client, *_ = world
    spec = client.get("/openapi.json").json()
    shown = [(method, path, value["code"], value.get("state"))
             for path, item in spec["paths"].items() for method, op in item.items() if isinstance(op, dict)
             for answer in op.get("responses", {}).values() for media in answer.get("content", {}).values()
             for value in (example.get("value") for example in media.get("examples", {}).values())
             if isinstance(value, dict) and value.get("code") in ("not-pending", "invalid-transition")]
    assert {code for _, _, code, _ in shown} == {"not-pending", "invalid-transition"}, shown
    assert [s for s in shown if not s[3]] == []


@pytest.mark.parametrize("people", [("amy", "bob"), ("amy", "amy")], ids=["two approvers", "one approver in two tabs"])
def test_two_approvals_from_the_email_at_once_make_one_decision(world, monkeypatch, people):
    """Both calls are inside the service before either takes the request's row lock (a barrier on get_for_update); the lock
    lets one decide, and the other then reads the decided request: 409 not-pending, approved."""
    client, ctx, git, kube, validator, keys = world
    rid, link, _ = emailed(world, monkeypatch)
    go, waited, real = threading.Barrier(2), threading.local(), RequestRepo.get_for_update

    def both_in_flight(self, request_id):
        if not getattr(waited, "done", False):
            waited.done = True
            go.wait(10)
        return real(self, request_id)

    monkeypatch.setattr(RequestRepo, "get_for_update", both_in_flight)
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda who: decide(client, keys, rid, "approve", who, link, **AMY), people))
    monkeypatch.setattr(RequestRepo, "get_for_update", real)
    outcomes = sorted((r.status_code, r.json()["status"] if r.status_code == 200 else r.json().get("state"), r.json().get("code"))
                      for r in answers)
    assert outcomes == [(200, "approved", None), (409, "approved", "not-pending")], [r.text for r in answers]

    assert count(ctx, ApprovalRow, ApprovalRow.request_id == rid) == 1
    assert count(ctx, RequestEventRow, RequestEventRow.request_id == rid, RequestEventRow.event == "approved") == 1
    assert count(ctx, AuditEventRow, AuditEventRow.target == rid, AuditEventRow.action == "request.approve") == 1
    assert count(ctx, JobRow, JobRow.request_id == rid, JobRow.kind == "push_branch") == 1
    assert count(ctx, JobRow, JobRow.request_id == rid, JobRow.kind == "channel_notify",
                 JobRow.payload["kind"].astext == "approved") == 1
    run_jobs(ctx)
    assert len(git.prs) == 1, git.prs


# ------------------------------------------------------------------ 4. a notification sent again approves nothing

def test_a_notification_sent_again_records_no_approval(world, monkeypatch):
    """A channel_notify that runs again for the same request sends its link again, and that is all: no approval, no event, and
    the request still waits. A stale worker sends nothing: test_stale_channel_notify_sends_no_message."""
    client, ctx, git, kube, validator, keys = world
    rid, link, sent = emailed(world, monkeypatch)
    before = count(ctx, RequestEventRow, RequestEventRow.request_id == rid)
    with ctx.db.session() as s:
        assert JobRepo(s).enqueue("channel_notify", request_id=rid, cluster_id="CRC", payload={"kind": "pending"}) is not None
    assert run_jobs(ctx) == ["channel_notify"]
    assert len(sent) == 2 and all(f"request={rid}&link=" in body for body in sent)
    assert count(ctx, ApprovalRow, ApprovalRow.request_id == rid) == 0
    assert count(ctx, RequestEventRow, RequestEventRow.request_id == rid) == before
    view = client.get(f"/api/v1/requests/{rid}", headers=auth(keys, "amy", **AMY)).json()
    assert (view["status"], view["approval"]["approvals"]) == ("pending_approval", [])
