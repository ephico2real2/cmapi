"""#1196: a quantity in Git's quota that cmapi cannot read makes a recommendation stale, with the quantity named. It was a
ValueError: :apply answered 500, and the weekly loop stopped before the namespaces after it."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from cmapi.capacity import rightsizing
from cmapi.core.errors import Problem
from cmapi.core.pipeline import folder_etag
from cmapi.core.render.manifests import objects_of
from cmapi.plugins.capacity import router
from test_capacity_analysis_27_29 import NAME, ONE, RECOS, apply_headers, headers, judged, open_reco, sweep_now
from test_capacity_rules_27_29 import _folder, _reco, _Tiers
from test_conc_weekly_loop import FIRST, ON, SECOND, rightsizing_requests, two_recommendations


def sentence(keys: str) -> str:
    return f"cmapi cannot read the quantity of {keys} in the quota that Git holds for payments-dev"


def unreadable_in_git(pipeline, monkeypatch, namespace: str) -> None:
    """Git's quota of `namespace` as a hand edit could leave it: its pods value is not a quantity. Every read of the folder
    sees it (_read_folder), so the ETag that GET .../namespaces/{ns} gives is the one that :apply compares."""
    real = pipeline._read_folder

    def read_folder(cluster_id, ns):
        files, sha = real(cluster_id, ns)
        if ns == namespace:
            # By its kind, as the service finds it (objects_of): the rendered file is resourcequota-<name>.yaml.
            path = next(p for p, text in files.items() if objects_of({p: text}, "ResourceQuota"))
            files = {**files, path: files[path].replace("pods:", "pods: 12x #")}
        return files, sha

    monkeypatch.setattr(pipeline, "_read_folder", read_folder)


# ---- no database

@pytest.mark.parametrize("hard,keys", [
    ({"pods": "12x"}, "pods"),
    ({"requests.cpu": "12x"}, "requests.cpu"),
    ({"requests.memory": "1e1000000"}, "requests.memory"),
    ({"pods": "9223372036854775808"}, "pods"),                 # one above the largest quantity that cmapi reads (#1174)
    ({"cpu": "12x"}, "cpu"),                                    # the other name of requests.cpu: the smaller of the two binds
    ({"requests.storage": "12x"}, "requests.storage"),          # not compared here, and the plan of the change reads it
    ({"requests.cpu": "12x", "pods": "13x"}, "pods, requests.cpu"),
])
def test_an_unreadable_quantity_in_git_is_a_reason_that_names_it(hard, keys):
    assert rightsizing.stale_reason(_reco(), _folder(**hard), _Tiers(), "dev") == sentence(keys)


def test_a_readable_quota_is_compared_as_before():
    assert rightsizing.stale_reason(_reco(), _folder(**{"requests.storage": "100Gi"}), _Tiers(), "dev") is None
    assert "pods 9223372036854775807 now" in rightsizing.stale_reason(_reco(), _folder(pods=str(2**63 - 1)), _Tiers(), "dev")


def test_apply_answers_a_problem(monkeypatch):
    files = _folder(pods="12x")
    ctx = MagicMock()
    ctx.pipeline.read_folder.return_value = (files, "sha")
    today = datetime.now(timezone.utc).date()
    row = SimpleNamespace(**vars(_reco()), state="open", created_on=today, recommendation_id="r1", evidence={})
    monkeypatch.setattr(router, "_scoped_cluster", lambda *args: SimpleNamespace(cluster_id="CRC", environment="dev"))
    monkeypatch.setattr(router, "_recommendation", lambda *args, **kwargs: row)
    with pytest.raises(Problem) as refused:
        router.apply_recommendation("CRC", "payments-dev", "r1", dry_run=True, etag=folder_etag(files), key=None, who=Mock(),
                                    c=ctx)
    assert (refused.value.status, refused.value.code, refused.value.detail) == (409, "recommendation-stale", sentence("pods"))


def test_the_weekly_loop_goes_on_to_the_next_namespace(monkeypatch):
    """Two open decreases that the loop applies itself: Git's quota of the first cannot be read, the second is applied."""
    def decrease(ns):
        made = _reco(quotaAmounts={"requests.cpu": 5.0, "requests.memory": 8.0 * 2**30})
        return SimpleNamespace(**{**vars(made), "namespace": ns}, cluster_id="CRC", recommendation_id=ns, state="open",
                               created_on=today, evidence={"verdicts": [{"resource": "cpu", "verdict": "idle", "kind": "waste",
                                                                         "reason": "idle"}]}, direction="decrease")

    def folder(cluster_id, ns):
        files = _folder(pods="12x" if ns == "broken" else "50")
        return {p: t.replace("payments-dev", ns) for p, t in files.items()}, "sha"

    today = datetime.now(timezone.utc).date()
    rows = [decrease("broken"), decrease("later")]
    opted_in = {"metadata": {"labels": {"cmapi.net/rightsizing": "auto"}}}
    ctx = MagicMock(analysis=ON)
    ctx.cfg.allowed_environments = {"dev"}
    ctx.registry.connected.return_value = [SimpleNamespace(cluster_id="CRC", environment="dev",
                                                           cache=SimpleNamespace(namespace=lambda ns: opted_in))]
    ctx.pipeline.read_folder.side_effect = folder
    ctx.pipeline.plan_rightsizing.return_value = SimpleNamespace(prev={}, files={})
    repo = Mock()
    repo.open_of_states.return_value = rows
    repo.move.side_effect = lambda row, state, **by: setattr(row, "state", state)
    monkeypatch.setattr(rightsizing, "RecommendationRepo", lambda session: repo)
    monkeypatch.setattr(rightsizing, "VerdictRepo", lambda session: Mock(first_days=lambda: {}))
    monkeypatch.setattr(rightsizing, "notifier_for", lambda ctx: None)
    counts = rightsizing.loop(ctx, MagicMock(), today)
    assert [r.state for r in rows] == ["superseded", "applied"]
    assert (counts["superseded"], counts["applied"], counts["failed"]) == (1, 1, 0)
    assert [call.args[1] for call in ctx.pipeline.plan_rightsizing.call_args_list] == ["later"]


# ---- through the API and the loop, with the database

def test_apply_through_the_api_supersedes_the_recommendation(world, monkeypatch):
    judged(world)
    sweep_now(world)
    reco = open_reco(world)
    unreadable_in_git(world[1].pipeline, monkeypatch, NAME)
    r = world[0].post(f"{ONE}/recommendations/{reco['id']}:apply", headers=apply_headers(world))
    assert r.status_code == 409 and r.json()["code"] == "recommendation-stale", r.text
    assert r.json()["detail"] == sentence("pods")
    assert world[0].get(RECOS + "?state=superseded", headers=headers(world)).json()["items"][0]["id"] == reco["id"]


def test_the_stored_loop_applies_the_decrease_after_the_unreadable_one(world, monkeypatch):
    recos = two_recommendations(world)
    ctx = world[1]
    unreadable_in_git(ctx.pipeline, monkeypatch, FIRST)
    with ctx.db.session() as s:
        counts = rightsizing.loop(ctx, s)
    assert (counts["superseded"], counts["applied"], counts["failed"]) == (1, 1, 0), counts
    assert rightsizing_requests(ctx) == [SECOND]
    with ctx.db.session() as s:
        assert s.get(rightsizing.RecommendationRow, recos[FIRST]).state == "superseded"
