"""#923: the ServiceAccount, grant, SCC grant and ServiceAccount metadata routes (story #23) check permissions as the
namespace routes do since the review of #908.

- A replay of an Idempotency-Key checks the route's permission in the request's environment (#908, N3): the replay returns
  the request as it is now, and the plan that checks a first call never runs for it.
- A cluster with no clusters.yaml entry is in no environment, so only a role that no environment limits reads it (#908, H1).

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_serviceaccounts_authz_923.py -q -W ignore
"""
from __future__ import annotations

import pytest

from cmapi.core.authz import RolePolicy
from test_flow import AMY, OLA, auth
from test_serviceaccounts_23 import BASE, PAT, deliver, etag, sa_world, with_sa  # noqa: F401 (sa_world: the fixture)

SA_PATH = f"{BASE}/serviceaccounts/payments-deployer"
EDIT = {"kind": "ClusterRole", "name": "edit"}
LABEL = {"labels": {"app.ephico2real.com/component": "deployer"}}
PUT_KEYS = {"labels": {"cmapi.net/team": "payments", "app.ephico2real.com/component": "deployer"},
            "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}}


def _grant(world) -> None:
    client, ctx, _, _, _, keys = world
    deliver(client, ctx, keys, "POST", f"{SA_PATH}/grants", EDIT)


def _scc(world) -> None:
    client, ctx, _, _, _, keys = world
    deliver(client, ctx, keys, "POST", f"{SA_PATH}/scc", {"scc": "anyuid"}, approvers=(("amy", AMY), ("pat", PAT)))


# Each write of the four plugins: what it needs on the cluster first, then its method, path, body and whether it takes If-Match.
WRITES = {
    "create serviceaccount": (None, "POST", f"{BASE}/serviceaccounts",
                              {"name": "payments-batch", "labels": {"cmapi.net/team": "payments"},
                               "annotations": {"cmapi.net/team-dl": "payments-team@ephico2real.com"}}, False),
    "delete serviceaccount": (with_sa, "DELETE", SA_PATH, None, True),
    "create grant": (with_sa, "POST", f"{SA_PATH}/grants", EDIT, False),
    "delete grant": (_grant, "DELETE", f"{SA_PATH}/grants/payments-deployer-edit", None, True),
    "create scc grant": (with_sa, "POST", f"{SA_PATH}/scc", {"scc": "anyuid"}, False),
    "delete scc grant": (_scc, "DELETE", f"{SA_PATH}/scc/anyuid", None, True),
    "patch metadata": (with_sa, "PATCH", f"{SA_PATH}/metadata", LABEL, True),
    "put metadata": (with_sa, "PUT", f"{SA_PATH}/metadata", PUT_KEYS, True),
}


@pytest.mark.parametrize("route", list(WRITES))
def test_a_replay_checks_the_routes_permission_in_the_requests_environment(sa_world, route):
    """The caller's role is narrowed to rnd after the first call: the replay of the same key answers 403
    environment-forbidden, as a first call would, and not the dev request."""
    client, ctx, _, _, _, keys = sa_world
    setup, method, path, body, needs_etag = WRITES[route]
    if setup is not None:
        with_sa(sa_world)
        if setup is not with_sa:
            setup(sa_world)
    headers = auth(keys, "ola", **OLA)
    if needs_etag:
        headers["If-Match"] = etag(client, keys)
    first = client.request(method, path, json=body, headers=headers)
    assert first.status_code == 202, first.text
    ctx.cfg.roles = RolePolicy({"roles": {"cmapi-requester": {"environments": ["rnd"]}}})
    replay = client.request(method, path, json=body, headers=headers)
    assert replay.status_code == 403 and replay.json()["code"] == "environment-forbidden", replay.text


READS = [f"{BASE}/serviceaccounts", SA_PATH, f"{SA_PATH}/grants", f"{SA_PATH}/scc", f"{SA_PATH}/metadata"]


def test_a_cluster_without_an_environment_needs_an_unrestricted_read(sa_world):
    """A dev-only reader of a cluster that clusters.yaml does not name gets 403 on every read; an unrestricted role reads."""
    client, ctx, _, _, _, keys = sa_world
    with_sa(sa_world)
    ctx.cfg.roles = RolePolicy({"roles": {"dev-only": {"permissions": ["objects:read"], "environments": ["dev"]}}})
    ctx.registry.get("CRC").policy = None
    for path in READS:
        refused = client.get(path, headers=auth(keys, "dev", roles=["dev-only"]))
        assert refused.status_code == 403 and refused.json()["code"] == "environment-forbidden", (path, refused.text)
        assert client.get(path, headers=auth(keys, "ola", **OLA)).status_code == 200, path
