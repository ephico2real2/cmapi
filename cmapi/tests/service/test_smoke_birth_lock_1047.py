"""The smoke create's first delivery by watch_sync must not wait on its own request row (#765 merged with #1040).

watch_sync holds the request's row lock for its whole job (#1040), and make_smoke_namespace records the namespace's birth in
its own transaction under that lock (#765). Taken FOR UPDATE, the row blocked the birth record's write, and with no lock_timeout
the worker waited for itself for ever, the Namespace made and its birth never recorded. Found by the Opus validation of the
#1047 merge. Every connection here gets lock_timeout = 5s, so such a wait fails this test instead of hanging the suite."""
import pytest
from sqlalchemy import event

from cmapi.core.db.models import ChangeRequestRow
from cmapi.core.db.repo import RequestRepo
from test_cluster_onboard_smoke_765 import opened_create, request, smoke_world  # noqa: F401 - the fixture
from test_flow import run_jobs
from test_operations_26 import drive


@pytest.fixture
def bounded_waits(smoke_world):
    """smoke_world, with every new database connection refusing to wait for a lock more than 5 s."""
    engine = smoke_world[1].db.engine

    def lock_timeout(dbapi_connection, _record):
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET lock_timeout = '5s'")

    event.listen(engine, "connect", lock_timeout)
    engine.dispose()                    # pooled connections were made before the listener: make new ones
    yield smoke_world
    event.remove(engine, "connect", lock_timeout)


def test_after_a_hand_merge_with_no_namespace_watch_sync_makes_it_and_records_its_birth(bounded_waits):
    from cmapi.core.ports import PrRef

    client, ctx, git, kube, validator, keys = bounded_waits
    op_id, name, create_id = opened_create(bounded_waits)
    for _ in range(10):
        if request(bounded_waits, create_id)["status"] == "pr_open":
            break
        run_jobs(ctx, limit=1)
    with ctx.db.session() as s:
        pr = dict(s.get(ChangeRequestRow, create_id).pr)
    head = git.heads[pr["branch"]]
    git.statuses[head] = {c: "success" for c in ("ci/kubeconform", "ci/kyverno", "cmapi/check")}
    git.merge(PrRef(pr["number"], pr["url"], pr["branch"], head), head)        # a person merges it on the host
    assert kube.get_object("Namespace", None, name) is None                     # nothing under the name yet
    drive(ctx)
    with ctx.db.session() as s:
        events = [(e.event, e.note) for e in RequestRepo(s).events(create_id)]
    assert "namespace_created" in [e for e, _ in events], events
    assert kube.get_object("Namespace", None, name) is not None
    assert request(bounded_waits, create_id)["status"] == "synced", events
