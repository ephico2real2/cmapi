"""#258: with the owner's company metadata (teamKey company.net/mnemonic) a namespace's team is its mnemonic.

Before the fix core/pipeline.py read `cmapi.net/team`, which the company file does not declare: no namespace had a team, so
change_requests.team was empty and the daily auto-approval allowance per team (approval-rules.yaml maxPerTeamPerDay) never
applied. Here the allowance is 1: the team's second auto-approvable create of the day waits for an approver.
"""
from __future__ import annotations

import shutil

import pytest

from cmapi.core.db.models import ChangeRequestRow
from conftest import EXAMPLES, build_world
from test_flow import OLA, auth

URL = "/api/v1/clusters/CRC/namespaces"
SENT = {"company.net/mnemonic": "abc", "company.net/lob": "amgsst", "company.net/cl": "1"}


@pytest.fixture
def company(test_config, fresh_db, keys, monkeypatch, tmp_path):
    d = tmp_path / "config"
    shutil.copytree(test_config, d)
    shutil.copy(EXAMPLES / "cluster-configs/policies/metadata-keys.company.yaml", d / "metadata-keys.yaml")
    with build_world(d, keys, monkeypatch) as world:
        yield world


def create(world, namespace: str) -> dict:
    client, ctx, git, kube, validator, keys = world
    r = client.post(URL, json={"namespace": namespace, "tier": "small", "labels": dict(SENT), "annotations": {},
                               "justification": "The owner's sample namespace"}, headers=auth(keys, "ola", **OLA))
    assert r.status_code == 202, r.text
    return r.json()


def test_the_mnemonic_is_the_team_and_the_daily_allowance_applies(company, monkeypatch):
    client, ctx, git, kube, validator, keys = company
    monkeypatch.setattr(ctx.cfg.approvals, "max_per_team", 1)
    first = create(company, "abc-dev")
    assert first["status"] == "approved", first
    second = create(company, "abc-two")
    assert second["status"] == "pending_approval", second
    with ctx.db.session() as s:
        rows = {rid: s.get(ChangeRequestRow, rid) for rid in (first["requestId"], second["requestId"])}
        assert {r.team for r in rows.values()} == {"abc"}
        assert rows[second["requestId"]].plan["facts"]["team"] == "abc"
        assert rows[second["requestId"]].requirement["autoFallback"] == "team-allowance", rows[second["requestId"]].requirement
    assert ctx.cfg.metadata.team_key == "company.net/mnemonic"
