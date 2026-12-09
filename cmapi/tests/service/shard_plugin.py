"""pytest -p shard_plugin --shard I/N [--shard-record FILE] [--shard-durations FILE]: one CI shard of the service suite (#1074).

The shard collects the whole suite, keeps the test files that shards.split() gives it and deselects the rest, so it runs its
files in the order of a whole run. With --shard-record it writes what it collected, kept and ran, with each file's seconds,
for `shards.py check`. Without --shard the plugin does nothing. shards.py explains the split and the check."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

import shards


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("shard", "one CI shard of the service suite (#1074, tests/service/shards.py)")
    group.addoption("--shard", metavar="I/N", help="keep the test files of the I-th of N shards, and deselect the others")
    group.addoption("--shard-record", metavar="FILE", help="write what this shard collected, kept and ran to FILE, as JSON")
    group.addoption("--shard-durations", metavar="FILE", default=str(shards.DURATIONS),
                    help="the seconds of each test file that the split weighs (default: shard-durations.json beside this plugin)")


def pytest_configure(config: pytest.Config) -> None:
    spec = config.getoption("shard")
    if spec is None:
        if config.getoption("shard_record"):
            raise pytest.UsageError("--shard-record needs --shard I/N")
        return
    try:
        index, total = shards.parse(spec)
        seconds = shards.load_durations(config.getoption("shard_durations"))
    except (OSError, ValueError) as e:
        raise pytest.UsageError(f"--shard {spec}: {e}") from None
    config.pluginmanager.register(Shard(index, total, seconds, config.getoption("shard_record")), "service-shard")


class Shard:
    def __init__(self, index: int, total: int, seconds: dict[str, float], record: str | None):
        self.index, self.total, self.known, self.record = index, total, seconds, record
        self.started = time.monotonic()
        self.collected: list[str] = []
        self.selected: list[str] = []
        self.ran: list[str] = []
        self.seconds: dict[str, float] = {}
        self.files = 0
        self.new: list[str] = []

    @property
    def name(self) -> str:
        return f"{self.index}/{self.total}"

    # Last, so the split sees the collection as every other hook left it: the suite a whole run would run.
    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config: pytest.Config, items: list[pytest.Item]) -> None:
        self.collected = [item.nodeid for item in items]
        files = list(dict.fromkeys(shards.file_of(n) for n in self.collected))
        mine = set(shards.split(files, self.known, self.total)[self.index - 1])
        if not mine:
            raise pytest.UsageError(f"shard {self.name} has no test file: the suite has {len(files)} files for {self.total} shards")
        keep = [item for item in items if shards.file_of(item.nodeid) in mine]
        drop = [item for item in items if shards.file_of(item.nodeid) not in mine]
        if drop:
            config.hook.pytest_deselected(items=drop)
        items[:] = keep
        self.selected = [item.nodeid for item in keep]
        self.files = len(files)
        self.new = [f for f in files if f not in self.known]

    # Each test's whole protocol (setup, call, teardown, reports), timed from outside: a subtest's report is not counted twice.
    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: pytest.Item | None):
        start = time.perf_counter()
        result = yield
        f = shards.file_of(item.nodeid)
        self.seconds[f] = self.seconds.get(f, 0.0) + time.perf_counter() - start
        self.ran.append(item.nodeid)
        return result

    def pytest_terminal_summary(self, terminalreporter) -> None:
        kept = len({shards.file_of(n) for n in self.selected})
        new = f"; files with no recorded seconds, weighed at the mean: {len(self.new)}" if self.new else ""
        terminalreporter.write_line(f"shard {self.name}: {kept} of {self.files} test files, {len(self.selected)} of "
                                    f"{len(self.collected)} tests kept, {len(self.ran)} ran{new}")

    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if not self.record:
            return
        Path(self.record).write_text(json.dumps({
            "shard": self.name, "index": self.index, "total": self.total, "exitstatus": int(exitstatus),
            "wall": round(time.monotonic() - self.started, 1),
            "collected": self.collected, "selected": self.selected, "ran": self.ran,
            "seconds": {f: round(s, 3) for f, s in sorted(self.seconds.items())},
        }, indent=0) + "\n")
