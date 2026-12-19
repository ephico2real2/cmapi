"""#1144: expiration.yaml graceDays is a whole number of days, 0 or more, checked at the start.

Grace starts on the expiry date and lasts graceDays including that date (docs/02, "Grace starts on the expiry date"), so 0
means no grace and the delete is due on the date. A negative grace has no meaning, and the latest date a plan accepts,
date.max - graceDays (rules.py, _last_date), is past year 9999 for it: every create, :extend and :set with a date raised
OverflowError, a 500.
"""
import importlib
import shutil
from datetime import date
from unittest.mock import MagicMock

import pytest

from cmapi.core.config import ConfigError, load_instance
from cmapi.core.errors import Problem
from cmapi.plugins.expiration.rules import ExpirationRules, ExpiryInfo
from conftest import EX

TODAY = date(2026, 12, 18)
TOMORROW = date(2026, 12, 19)


@pytest.mark.parametrize("raw", [
    {"environments": {"dev": {"graceDays": -1}}},
    {"defaults": {"graceDays": -1}, "environments": {"dev": {}}},
    {"defaults": {"graceDays": -1}, "environments": {}},          # a wrong default stops the start even if unused
    {"environments": {"dev": {"graceDays": "7"}}},
    {"environments": {"dev": {"graceDays": 1.5}}},
    {"environments": {"dev": {"graceDays": True}}},
])
def test_a_grace_that_is_not_a_whole_number_of_days_is_refused(raw):
    with pytest.raises(ValueError, match="graceDays is a whole number of days, 0 or more, at most 3652058"):
        ExpirationRules(raw)


def test_the_instance_does_not_start_with_a_negative_grace(tmp_path):
    d = tmp_path / "nonprod"
    shutil.copytree(EX / "instances" / "nonprod", d)
    path = d / "expiration.yaml"
    path.write_text(path.read_text().replace("graceDays: 7 ", "graceDays: -1 "))
    with pytest.raises(ConfigError, match="expiration.yaml: expiration.yaml: graceDays is a whole number of days, 0 or more, "
                                          "at most 3652058, not -1"):
        load_instance(d, EX / "cluster-configs/policies/metadata-keys.yaml")


@pytest.mark.parametrize("grace", [0, 7])
def test_a_valid_grace_plans_a_create_an_extend_and_a_set(grace):
    rules = ExpirationRules({"environments": {"dev": {"graceDays": grace}}})
    assert rules.plan_create("dev", TOMORROW, TODAY).new_date == TOMORROW
    dated = ExpiryInfo("team-a", "dev", created=TODAY, expires_at=TOMORROW)
    assert rules.plan_extend(dated, TODAY, days=3).new_date == date(2026, 12, 22)
    permanent = ExpiryInfo("team-b", "dev", created=TODAY, expires_at=None)
    assert rules.plan_set(permanent, TOMORROW, TODAY).new_date == TOMORROW
    # 0: no grace, the delete is due on the date; 7: the date and the 6 days after still run.
    assert rules.state(dated, TOMORROW) == ("pending_delete" if grace == 0 else "grace")


# Review A1: a grace longer than the calendar overflowed the same way: date.max - graceDays fell before year 1, and at a billion
# days timedelta itself refused. The calendar holds (date.max - date.min).days days, so no longer grace can fit any date.
CALENDAR_DAYS = (date.max - date.min).days


@pytest.mark.parametrize("grace", [CALENDAR_DAYS + 1, 10**9])
def test_a_grace_longer_than_the_calendar_is_refused(grace):
    with pytest.raises(ValueError, match="graceDays is a whole number of days, 0 or more, at most 3652058"):
        ExpirationRules({"environments": {"dev": {"graceDays": grace}}})


def test_the_longest_grace_refuses_a_dated_plan_with_422_not_a_500():
    rules = ExpirationRules({"environments": {"dev": {"graceDays": CALENDAR_DAYS}}})
    dated = ExpiryInfo("team-a", "dev", created=TODAY, expires_at=TOMORROW)
    permanent = ExpiryInfo("team-b", "dev", created=TODAY, expires_at=None)
    for plan in (lambda: rules.plan_create("dev", TOMORROW, TODAY),
                 lambda: rules.plan_extend(dated, TODAY, days=1),
                 lambda: rules.plan_set(permanent, TOMORROW, TODAY)):
        with pytest.raises(Problem) as err:
            plan()
        assert (err.value.status, err.value.code) == (422, "validation-failed")


def test_the_worker_records_a_grace_that_ends_past_the_calendar(monkeypatch):
    """A valid grace can still end after 9999-12-31 for a date already in Git (a reload lengthened it, or a revert): the
    worker's grace row says so instead of raising OverflowError."""
    job = importlib.import_module("cmapi.jobs.expire_check")
    ctx = MagicMock()
    ctx.cfg.expiration = ExpirationRules({"environments": {"dev": {"graceDays": 3_000_000}}})
    monkeypatch.setattr(job, "_fence", lambda *args: None)
    monkeypatch.setattr(job, "_lock_namespace", lambda *args: None)
    monkeypatch.setattr(job, "_is_recorded", lambda *args: False)
    assert job._grace(ctx, None, "CRC", "dev", "team-a", TODAY)
    session = ctx.db.session.return_value.__enter__.return_value
    assert session.add.call_args.args[0].detail == "grace ends after 9999-12-31"
