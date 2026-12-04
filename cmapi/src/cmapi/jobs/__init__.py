"""Worker jobs, one module each (docs/02, Worker jobs). HANDLERS maps a job kind to its function
(ctx, session, job); RECURRING names the kinds that re-enqueue themselves with their period.

Delivery (#286) is a chain of jobs with one external effect each (jobs/delivery.py): push_branch, open_pr, pr_checks, apply
(apply mode), merge, then watch_sync or prune as before, and git_cleanup at the end. merge_recheck reads the PR of a merge
whose outcome no read could confirm in the merge job's attempts (#858). git_reconcile runs every 15 minutes.
expire_check runs daily: the expiry notices, grace and the delete request after grace (#263). capacity_snapshot runs every
capacity.yaml snapshotInterval: each cluster's capacity snapshot (#21). operation_step runs one step of an operation on the
built-in engine (#26, core/operations.py). webhook_prune runs daily: the Git webhook's delivery IDs past their retention
(#783). kpi_export runs daily and writes the last complete month's KPI export once (#27, core/kpi_export.py).
capacity_weekly runs weekly: the rebalance report and the rightsizing loop (#29). placement_backtest runs daily: the
30-day placement backtest (#29). usage_sweep looks every hour for the clusters whose off-peak hour it is (#27)."""
from __future__ import annotations

from cmapi.jobs.apply import apply
from cmapi.jobs.approval_timeout import APPROVAL_TIMEOUT_EVERY, approval_timeout
from cmapi.jobs.capacity_snapshot import CAPACITY_SNAPSHOT_EVERY, capacity_snapshot
from cmapi.jobs.capacity_weekly import CAPACITY_WEEKLY_EVERY, capacity_weekly
from cmapi.jobs.channel_notify import channel_notify
from cmapi.jobs.expire_check import EXPIRE_CHECK_EVERY, expire_check
from cmapi.jobs.git_cleanup import git_cleanup
from cmapi.jobs.git_reconcile import GIT_RECONCILE_EVERY, git_reconcile
from cmapi.jobs.kpi_export import KPI_EXPORT_EVERY, kpi_export
from cmapi.jobs.merge import merge, merge_recheck
from cmapi.jobs.open_pr import open_pr, open_revert
from cmapi.jobs.placement_backtest import PLACEMENT_BACKTEST_EVERY, placement_backtest
from cmapi.jobs.pr_checks import pr_checks
from cmapi.jobs.push_branch import push_branch
from cmapi.jobs.rejections_prune import REJECTIONS_PRUNE_EVERY, rejections_prune
from cmapi.jobs.token_renew import TOKEN_RENEW_EVERY, token_renew
from cmapi.jobs.usage_sweep import USAGE_SWEEP_EVERY, usage_sweep
from cmapi.jobs.watch_sync import prune, watch_sync
from cmapi.core.operations import STEP_JOB, run_step
from cmapi.jobs.webhook_prune import WEBHOOK_PRUNE_EVERY, webhook_prune

HANDLERS = {
    "push_branch": push_branch,
    "open_pr": open_pr,
    "open_revert": open_revert,
    "pr_checks": pr_checks,
    "apply": apply,
    "token_renew": token_renew,
    "merge": merge,
    "merge_recheck": merge_recheck,         # the read that ends a merge's doubt (#858, jobs/merge.py)
    "watch_sync": watch_sync,
    "prune": prune,
    "git_cleanup": git_cleanup,
    "git_reconcile": git_reconcile,
    "approval_timeout": approval_timeout,
    "channel_notify": channel_notify,
    "rejections_prune": rejections_prune,
    "usage_sweep": usage_sweep,
    "expire_check": expire_check,
    "capacity_snapshot": capacity_snapshot,
    STEP_JOB: run_step,                     # one step of an operation on the built-in engine (#26, core/operations.py)
    "webhook_prune": webhook_prune,
    "kpi_export": kpi_export,
    "capacity_weekly": capacity_weekly,
    "placement_backtest": placement_backtest,
}

RECURRING = {"approval_timeout": APPROVAL_TIMEOUT_EVERY, "git_reconcile": GIT_RECONCILE_EVERY,
             "rejections_prune": REJECTIONS_PRUNE_EVERY, "token_renew": TOKEN_RENEW_EVERY,
             "usage_sweep": USAGE_SWEEP_EVERY, "expire_check": EXPIRE_CHECK_EVERY,
             "capacity_snapshot": CAPACITY_SNAPSHOT_EVERY, "webhook_prune": WEBHOOK_PRUNE_EVERY,
             "kpi_export": KPI_EXPORT_EVERY,
             "capacity_weekly": CAPACITY_WEEKLY_EVERY, "placement_backtest": PLACEMENT_BACKTEST_EVERY}
