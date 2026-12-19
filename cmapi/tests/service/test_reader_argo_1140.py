"""#1140, review B2: the reader's Argo CD grant is a Role in the Argo CD namespace
(deploy/manifests/bootstrap/30-containment/30-reader-applications.yaml), not the cluster baseline, so a refusal names that
Role and its RoleBinding: applying the baseline again cannot fix it.

A service test, though it needs no database: it imports core/clients/kube.py, which imports structlog, and the core tests
also run in CI's reference-code job, whose examples/local/requirements.txt has no structlog (test_config_import_693)."""
from unittest.mock import Mock

from cmapi.core.clients.kube import KubeError
from cmapi.ops import _root_application
from cmapi.plugins.sync import _per_namespace, _root


def test_application_refusals_point_to_the_namespaced_grant():
    ctx, st = Mock(), Mock()
    ctx.delivery.mode_for.return_value = "argocd"
    ctx.delivery.argocd_namespace = "site-argo"
    ctx.delivery.argocd_root_application = "root"
    st.client.get.side_effect = st.client.pages.side_effect = KubeError(403, "/apps", "Forbidden")
    status, message, _ = _root_application(ctx, "CRC", st)
    assert status == "finding"
    root = _root(st.client, "site-argo", "root")
    [child] = _per_namespace(st.client, "site-argo", ["app"])
    assert root["state"] == child["state"] == "forbidden"
    for detail in (message, root["detail"], child["detail"]):
        assert "Role and RoleBinding in site-argo" in detail
        assert "baseline grants" not in detail
    assert "get" in message and "get" in root["detail"] and "list" in child["detail"]
