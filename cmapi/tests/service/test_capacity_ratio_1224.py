"""A check decides on the commitment before rounding the reported ratios."""
import pytest

from cmapi.core.capacity import CapacitySettings
from cmapi.core.capacity_backend import SimulatedCapacity
from test_capacity_ledger_302 import quota
from test_ob3_capacity_302 import connected


@pytest.mark.parametrize("limit, committed, increase, status, over, reported", [
    ("16Ti", "16Ti", 0, "warn", (), 1.0),
    ("16Ti", "16Ti", 0.001, "exceeded", ("memory",), 1.0),
    ("20Ti", "17Ti", 0, "warn", (), 0.85),
    ("20Ti", str(17 * 2**40 - 1), 0.999, "fits", (), 0.85),  # one milli-byte below warn
])
def test_a_millibyte_matters_at_the_limit_and_warning_threshold(limit, committed, increase, status, over, reported):
    reg, st, kube = connected()
    st.policy.simulated_capacity["memory"] = limit
    kube.objects["ResourceQuota", "a", "q"] = quota("a", {"requests.memory": committed})
    st.cache._list("ResourceQuota")
    cap = SimulatedCapacity(reg, CapacitySettings({})).check("C1", "dev", 0, increase)
    assert (cap.status, cap.over) == (status, over)
    assert cap.detail["memory"] == reported
