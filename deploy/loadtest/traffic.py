"""Real apply-mode writes and their request receipts. All names belong to this disposable run."""

import time
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase

from cluster import cm, k, until
from oracle import Expected, delivery, managed_coverage, quota_efficiency
from plan import Request, recovery_requests, run_plan


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


class ClockPrecisionError(Exception):
    pass


def database_time():
    # The fixture inherits the same CNPG connection URI and TLS settings as the seed job.
    output = cm(
        "exec", "load-fixture", "--", "python3", "-c",
        "import os, psycopg\n"
        "with psycopg.connect(os.environ['CMAPI_DATABASE_URL']) as db:\n"
        "    print(db.execute('SELECT clock_timestamp()').fetchone()[0].isoformat())",
    )
    return instant(output)


def measure_clock(report, phase):
    samples = []
    for _ in range(5):
        start = datetime.now(timezone.utc)
        server = database_time()
        end = datetime.now(timezone.utc)
        samples.append((server - end, server - start))
    low = max(a for a, _ in samples)
    high = min(b for _, b in samples)
    checks = "request creation, approval HTTP call, lifecycle receipt end"
    report.setdefault("clockOffsets", {})[phase] = dict(
        source="PostgreSQL clock_timestamp() minus runner UTC",
        samplesSeconds=[(a.total_seconds(), b.total_seconds()) for a, b in samples],
        lowerSeconds=low.total_seconds(),
        upperSeconds=high.total_seconds(),
        maxWidthSeconds=2,
        checks=checks,
    )
    if not timedelta() <= high - low <= timedelta(seconds=2):
        raise ClockPrecisionError(
            f"{phase} {checks} require a nonempty offset interval at most 2 s wide. "
            f"Measured lower {low.total_seconds()} s and upper {high.total_seconds()} s."
        )
    return low, high


def kind_counts():
    import json

    result = Counter()
    for item in json.loads(k("get", "ns", "-o", "json"))["items"]:
        m = item["metadata"]
        if m.get("labels", {}).get("cmapi.net/managed") == "true":
            result["managed"] += 1
        elif any(
            fnmatchcase(m["name"], p)
            for p in (
                "default",
                "openshift",
                "openshift-*",
                "kube-*",
                "cmapi-system",
                "cmapi-imports",
                "ocp-*",
                "kubernetes-*",
            )
        ):
            result["excluded"] += 1
        else:
            result["unmanaged"] += 1
    return result


class Traffic:
    def __init__(self, client, anchor, templates):
        self.client = client
        self.anchor = anchor
        self.templates = templates
        self.plan = run_plan()
        self.seeded = self.plan.requests(anchor)
        self.live = {}
        self.sent = {}
        self.brackets = {}
        self.failed = []
        self.snapshot = 0.5
        self.quota = quota_efficiency(self.plan)
        self.breaches = 0
        self.receipts = []
        self.baseline_kind = None
        self.bootstrap_ids = set()

    def fixture(self, action, *args):
        cm(
            "exec",
            "load-fixture",
            "--",
            "python3",
            "/code/phase_fixture.py",
            action,
            self.anchor.isoformat(),
            *args,
        )

    def record(self, rid, approval, status, start=None):
        def read():
            return self.client.api("/requests/" + rid)

        row = until(read, lambda r: r["status"] == status, 600, f"{rid} {status}", delay=4)
        events = [(e["event"], instant(e["at"])) for e in row["events"]]
        times = dict(events)
        created = instant(row["createdAt"])
        end = datetime.now(timezone.utc)
        _, high = self.offset
        if rid in self.brackets:
            submit_end, approve_start, approve_end, (submit_low, submit_high) = self.brackets[rid]
            if not start + submit_low <= created <= submit_end + submit_high or (
                approve_start and not approve_start + submit_low <= times["approved"] <= approve_end + submit_high
            ):
                raise ValueError(f"{rid} event outside its HTTP call")
        if any(not created <= at <= end + high for _, at in events):
            raise RuntimeError(f"{rid} lifecycle timestamp outside its receipt bracket")
        if status == "sync_failed" and not any(
            "the cluster refused the apply" in (e.get("note") or "") for e in row["events"]
        ):
            raise ValueError(f"{rid} failed without the expected admission refusal")
        terminal = next(
            at
            for event, at in reversed(events)
            if event == {"sync_failed": "sync_timeout", "cancelled": "cancel"}.get(status, status)
        )
        approved = times.get("approved")
        record = Request(
            rid,
            row["namespace"],
            "",
            approval,
            status,
            created,
            approved,
            times.get("merged"),
            terminal,
            ("approver-platform",) if approved else (),
            tuple(events),
            cluster_id="KIND",
        )
        self.live[rid] = record
        self.receipts.append(
            dict(
                id=rid,
                status=status,
                approval=approval,
                submitted=created.isoformat(),
                clientStart=start.isoformat() if start else None,
                clientEnd=end.isoformat(),
                events=[(event, t.isoformat()) for event, t in events],
            )
        )
        return record

    def create(self, group, index, tier, approval, outcome="synced", defer=False):
        start = datetime.now(timezone.utc)
        name = f"lt-{group}-{index}-dev"
        body = dict(
            namespace=name,
            tier=tier,
            justification="cmapi load test",
            labels={"cmapi.net/team": "lt-" + group},
            annotations={"cmapi.net/team-dl": f"lt-{group}@ephico2real.com"},
        )
        row = self.client.api("/clusters/KIND/namespaces", body, "requester")
        submit_end = datetime.now(timezone.utc)
        approve_start = approve_end = None
        rid = row["requestId"]
        initial = "approved" if approval == "auto" else "pending_approval"
        if row["status"] != initial:
            raise RuntimeError(f"{name}: expected {initial}, got {row['status']}")
        if approval == "fallback" and row["approval"]["autoFallback"] != (
            "paused" if group == "paused" else "team-allowance"
        ):
            raise RuntimeError(f"{name}: missing fallback guard")
        if approval != "auto" and not defer:
            action = {"cancelled": "cancel", "rejected": "reject"}.get(outcome, "approve")
            if action == "approve":
                approve_start = datetime.now(timezone.utc)
            self.client.api(
                f"/requests/{rid}:{action}",
                {"comment": "load test"} if action != "cancel" else {},
                "requester" if action == "cancel" else "approver",
            )
            approve_end = datetime.now(timezone.utc)
        self.brackets[rid] = (submit_end, approve_start, approve_end, self.offset)
        self.sent[rid] = (approval, outcome, start)
        if outcome == "sync_failed":
            self.failed.append(rid)
        return rid

    def approve_after(self, rid, seconds):
        submit_end = self.brackets[rid][0]
        due = submit_end + timedelta(seconds=seconds)
        time.sleep(max(0, (due - datetime.now(timezone.utc)).total_seconds()))
        start = datetime.now(timezone.utc)
        self.client.api(f"/requests/{rid}:approve", {}, "approver")
        self.brackets[rid] = (submit_end, start, datetime.now(timezone.utc), self.offset)

    def settle(self):
        for rid, (approval, outcome, start) in self.sent.items():
            if rid not in self.live:
                self.record(rid, approval, outcome, start)
        self.sync_times()

    def sync_times(self):
        # The terminal event is inserted after the sync transition. The creation
        # report exposes the transition time for each real namespace we submitted.
        page = self.client.api("/reports/namespaces?clusterId=KIND&createdSince=1d&limit=100")
        creations = {r["requestId"]: r for r in page["items"]}
        for receipt in self.receipts:
            if receipt["status"] != "synced" or "finishedAt" in receipt:
                continue
            rid = receipt["id"]
            request = self.live[rid]
            row = creations[rid]
            finish = instant(row["createdAt"])
            if instant(row["submittedAt"]) != request.created or not request.created <= finish <= request.finished:
                raise ValueError(f"{rid}: creation time outside the request's sync receipt")
            self.live[rid] = replace(request, finished=finish)
            receipt["finishedAt"] = finish.isoformat()

    def retry(self):
        for rid in self.failed:
            self.client.api("/requests/" + rid + ":retry", {})
            self.record(rid, self.sent[rid][0], "synced", self.sent[rid][2])
        self.sync_times()

    def expected(self, now):
        rows = delivery(
            [*self.seeded, *self.live.values()], self.plan.platform_group, now - timedelta(days=30), now
        )
        counts = self.baseline_kind.copy()
        counts["managed"] += sum(
            r.status == "synced" for rid, r in self.live.items() if rid not in self.bootstrap_ids
        )
        rows.update(
            {
                "quota-efficiency": self.quota,
                "capacity-freshness": Expected(self.snapshot, 2),
                "managed-coverage": managed_coverage([self.plan.counts(), counts]),
            }
        )
        return rows

    def sweep(self, day):
        self.fixture("sweep", str(day))
        self.quota = quota_efficiency(replace(self.plan, peak_range=(0.1, 0.3)) if day == 1 else self.plan)

    def replay(self):
        self.fixture("history", *self.templates)
        self.seeded.extend(recovery_requests(self.anchor))
