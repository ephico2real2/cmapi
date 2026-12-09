#!/usr/bin/env python3
"""The service suite in CI shards (#1074): which test files each shard runs, and the check that the shards ran the suite.

CI's `service-shard` job runs this suite on N runners, each with its own PostgreSQL. Every runner collects the whole suite and
keeps the test files that split() gives its shard (shard_plugin.py). The required check `service` then reads each shard's
record and fails unless every shard passed and the shards, between them, kept and ran each collected test exactly once, and
each of those tests passed: a skip, an xfail or a skip at collection fails it too, naming the test and its reason (check()).
`main`'s single service job reported no skip (4,723 and 4,802 passed, nothing else, on 854132b8 and 27664abc), and pytest
exits 0 on a skip, so without this a tool missing from one shard's runner would pass the gate with its tests unrun.

The split is by file, so a file's tests stay in one process, in their order and with their module fixtures, as in a whole run.
It is longest processing time first (Graham, 1969): the files in falling order of their recorded seconds, each to the shard
that has the fewest seconds so far. Every shard computes the same split from the same collection and the same
shard-durations.json, and nothing in it depends on hash or set order, so the shards agree without talking to each other. A
file with no recorded seconds weighs the mean of the files that have them. Stale seconds only unbalance the shards; they
cannot lose a test.

usage: shards.py check <records dir> --result <needs.service-shard.result> [--durations <out.json>] [--summary <file>]
           Exit 1 when a shard failed, or a test was not kept or not run by exactly one shard. --durations writes the
           measured seconds of each test file: the `service` job uploads it as the artifact service-durations.
       shards.py average <service-durations.json>...
           Each file's mean seconds over the runs given. To refresh the split, average two or more runs on main:
           `shards.py average a.json b.json > shard-durations.json`.
Standard library only: the `service` job runs it with no install."""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Mapping

DURATIONS = Path(__file__).with_name("shard-durations.json")
RECORD_KEYS = {"shard": str, "index": int, "total": int, "exitstatus": int, "wall": (int, float),
               "collected": list, "selected": list, "ran": list, "outcomes": dict, "reasons": dict, "collect_skipped": dict,
               "seconds": dict}
SHOWN = 20      # node IDs named per problem; the count says how many more


def file_of(nodeid: str) -> str:
    """The test file of a node ID: the part before the first "::". A parameter ID may hold "::"; a file path does not."""
    return nodeid.split("::", 1)[0]


def parse(spec: str) -> tuple[int, int]:
    """"I/N" as (I, N), for 1 <= I <= N."""
    m = re.fullmatch(r"([1-9][0-9]*)/([1-9][0-9]*)", spec)
    if not m or int(m[1]) > int(m[2]):
        raise ValueError(f"a shard is I/N with 1 <= I <= N, not {spec!r}")
    return int(m[1]), int(m[2])


def load_durations(path: str | Path = DURATIONS) -> dict[str, float]:
    """The recorded seconds of each test file: a JSON object of file to a number of seconds, 0 or more."""
    data = json.loads(Path(path).read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path} holds a {type(data).__name__}, not an object of test file to seconds")
    bad = sorted(k for k, v in data.items() if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0)
    if bad:
        raise ValueError(f"{path}: the seconds of {bad} are not a number, 0 or more")
    return {k: float(v) for k, v in data.items()}


def split(files: list[str], seconds: Mapping[str, float], total: int) -> list[list[str]]:
    """The files of each of `total` shards, each list in the order of `files`. Every file is in exactly one list."""
    if total < 1:
        raise ValueError(f"the number of shards is {total}, not 1 or more")
    if len(set(files)) != len(files):
        raise ValueError("a test file is listed twice")
    known = [seconds[f] for f in files if f in seconds]
    mean = sum(known) / len(known) if known else 1.0
    weight = {f: seconds.get(f, mean) for f in files}
    loads, parts = [0.0] * total, [[] for _ in range(total)]
    for f in sorted(files, key=lambda f: (-weight[f], f)):
        k = min(range(total), key=lambda i: (loads[i], i))
        parts[k].append(f)
        loads[k] += weight[f]
    order = {f: i for i, f in enumerate(files)}
    return [sorted(part, key=order.__getitem__) for part in parts]


def load_records(folder: str | Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Every *.json shard record in the folder, and a problem for each file that is not one."""
    records, problems = [], []
    for path in sorted(Path(folder).glob("*.json")) if Path(folder).is_dir() else []:
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            problems.append(f"{path.name} is not JSON: {e}")
            continue
        wrong = [k for k, t in RECORD_KEYS.items() if not isinstance(record, dict) or not isinstance(record.get(k), t)]
        if wrong:
            problems.append(f"{path.name} is not a shard record: {wrong} missing or of the wrong type")
            continue
        records.append(record)
    return records, problems


def _named(ids: list[str]) -> str:
    more = f" and {len(ids) - SHOWN} more" if len(ids) > SHOWN else ""
    return ", ".join(ids[:SHOWN]) + more


def check(records: list[dict[str, Any]], result: str | None) -> list[str]:
    """Each way the shards failed to run the suite; [] when every shard passed and they ran each collected test once."""
    problems = []
    if result != "success":
        problems.append(f"the service-shard jobs' result is {result!r}, not 'success': a shard failed, was cancelled or did not run")
    if not records:
        return problems + ["no shard record: no shard uploaded what it ran"]
    totals = sorted({r["total"] for r in records})
    if len(totals) != 1:
        return problems + [f"the records disagree on the number of shards: {totals}"]
    total = totals[0]
    seen = Counter(r["index"] for r in records)
    missing = [i for i in range(1, total + 1) if not seen[i]]
    if missing:
        problems.append(f"no record from shard {', '.join(f'{i}/{total}' for i in missing)}")
    twice = sorted(i for i, n in seen.items() if n > 1)
    if twice:
        problems.append(f"more than one record from shard {', '.join(f'{i}/{total}' for i in twice)}")
    stray = sorted(i for i in seen if not 1 <= i <= total)
    if stray:
        problems.append(f"a record from a shard outside 1 to {total}: {stray}")
    for r in records:
        if r["exitstatus"] != 0:
            problems.append(f"shard {r['shard']} ended with pytest's exit status {r['exitstatus']}")
    first = records[0]
    full = first["collected"]
    if not full:
        problems.append(f"shard {first['shard']} collected no test")
    if len(set(full)) != len(full):
        problems.append(f"shard {first['shard']} collected a node ID twice: {_named(sorted(n for n, c in Counter(full).items() if c > 1))}")
    for r in records[1:]:
        if r["collected"] != full:
            differ = sorted(set(r["collected"]) ^ set(full))
            problems.append(f"shard {r['shard']} collected another suite than shard {first['shard']} "
                            f"({len(r['collected'])} tests against {len(full)}; differing: {_named(differ)})")
    suite = set(full)
    for key, verb in (("selected", "kept"), ("ran", "ran")):
        counts = Counter(n for r in records for n in r[key])
        lost = [n for n in full if not counts[n]]
        again = sorted(n for n, c in counts.items() if c > 1)
        unknown = sorted(n for n in counts if n not in suite)
        if lost:
            problems.append(f"no shard {verb} {len(lost)} of the collected tests: {_named(lost)}")
        if again:
            problems.append(f"{verb} more than once ({len(again)}): {_named(again)}")
        if unknown:
            problems.append(f"a shard {verb} what was not collected ({len(unknown)}): {_named(unknown)}")
    unrecorded = [f"{r['shard']}: {n}" for r in records for n in r["ran"] if n not in r["outcomes"]]
    if unrecorded:
        problems.append(f"a shard ran {len(unrecorded)} tests with no outcome recorded: {_named(unrecorded)}")
    not_passed = [f"{n} {r['outcomes'][n]} ({r['reasons'].get(n, '')})" for r in records for n in r["ran"]
                  if r["outcomes"].get(n, "passed") != "passed"]
    if not_passed:
        problems.append(f"{len(not_passed)} tests did not pass, and the suite passes every test: {_named(not_passed)}")
    skipped_whole = sorted({f"{n} ({why})" for r in records for n, why in r["collect_skipped"].items()})
    if skipped_whole:
        problems.append(f"{len(skipped_whole)} files or classes were skipped at collection: {_named(skipped_whole)}")
    holders: dict[str, set[str]] = {}
    for r in records:
        for f in {file_of(n) for n in r["selected"]}:
            holders.setdefault(f, set()).add(r["shard"])
    split_files = sorted(f for f, h in holders.items() if len(h) > 1)
    if split_files:
        problems.append(f"a test file's tests were kept by more than one shard: {_named(split_files)}")
    return problems


def durations(records: list[dict[str, Any]]) -> dict[str, float]:
    """The measured seconds of each test file, from every record: what shard-durations.json holds."""
    seconds: dict[str, float] = {}
    for r in records:
        for f, s in r["seconds"].items():
            seconds[f] = seconds.get(f, 0.0) + s
    return {f: round(seconds[f], 1) for f in sorted(seconds)}


def average(runs: list[Mapping[str, float]]) -> dict[str, float]:
    """Each test file's mean seconds over the runs that measured it. A file's seconds vary from run to run (a median of 11 to
    19% between two runs, docs/reviews/2026-12-09-issue-1074), so the mean of several runs weighs it more steadily than one."""
    files = sorted({f for run in runs for f in run})
    return {f: round(sum(run[f] for run in runs if f in run) / sum(1 for run in runs if f in run), 1) for f in files}


def summary(records: list[dict[str, Any]], problems: list[str]) -> str:
    """A Markdown table of the shards, for the job's summary page."""
    lines = ["### The service shards (#1074)", "",
             "| Shard | Exit | Files | Tests kept | Tests ran | Passed | Seconds in tests | Seconds in pytest |",
             "|---|---|---|---|---|---|---|---|"]
    for r in sorted(records, key=lambda r: r["index"]):
        files = len({file_of(n) for n in r["selected"]})
        passed = sum(1 for n in r["ran"] if r["outcomes"].get(n) == "passed")
        lines.append(f"| {r['shard']} | {r['exitstatus']} | {files} | {len(r['selected'])} | {len(r['ran'])} | {passed} "
                     f"| {sum(r['seconds'].values()):.0f} | {r['wall']:.0f} |")
    full = records[0]["collected"] if records else []
    lines += ["", f"Collected: {len(full)} tests in {len({file_of(n) for n in full})} files.", ""]
    lines += [f"- FAIL {p}" for p in problems] or ["Every shard passed, and between them they kept, ran and passed each collected test once."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("check", help="fail unless every shard passed and the shards ran each collected test once")
    run.add_argument("records", help="the folder of the shards' records (*.json)")
    run.add_argument("--result", required=True, help="needs.service-shard.result")
    run.add_argument("--durations", help="write the measured seconds of each test file here (JSON)")
    run.add_argument("--summary", help="append a Markdown table of the shards here ($GITHUB_STEP_SUMMARY)")
    mean = sub.add_parser("average", help="each test file's mean seconds over several service-durations files, as JSON")
    mean.add_argument("runs", nargs="+", help="service-durations files (shard-durations.json of a run)")
    args = parser.parse_args(argv)
    if args.command == "average":
        print(json.dumps(average([load_durations(path) for path in args.runs]), indent=1))
        return 0
    records, problems = load_records(args.records)
    problems += check(records, args.result)
    for r in sorted(records, key=lambda r: r["index"]):
        passed = sum(1 for n in r["ran"] if r["outcomes"].get(n) == "passed")
        print(f"  shard {r['shard']}: exit {r['exitstatus']}, {len(r['selected'])} of {len(r['collected'])} tests kept, "
              f"{len(r['ran'])} ran, {passed} passed, {sum(r['seconds'].values()):.0f} s in tests, {r['wall']:.0f} s in pytest")
    for p in problems:
        print(f"  FAIL {p}")
    if args.durations and records:
        Path(args.durations).write_text(json.dumps(durations(records), indent=1) + "\n")
    if args.summary:
        with open(args.summary, "a") as f:
            f.write(summary(records, problems))
    print(f"service shards: {len(records)} records, problems: {len(problems)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
