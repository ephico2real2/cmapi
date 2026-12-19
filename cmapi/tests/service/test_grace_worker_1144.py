"""#1144: the expiry worker's grace row when a valid grace ends past 9999-12-31.

It imports the worker, which needs SQLAlchemy, so it lives in the service suite: tests/core is also the reference-code
job's tests/ (a symlink), where only examples/local/requirements.txt is installed (test_config_import_693.py).
"""
import importlib
from datetime import date
from unittest.mock import MagicMock

from cmapi.plugins.expiration.rules import ExpirationRules

TODAY = date(2026, 12, 18)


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
