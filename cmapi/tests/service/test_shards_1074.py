"""#1074: the service suite in CI shards (shards.py, shard_plugin.py, the service-shard and service jobs of ci.yml).

The split must give each test file to exactly one shard, the same in every process; the plugin must keep a shard's files whole
and in the order of a whole run; and the check behind the required `service` check must fail on every way a test can be lost
or run twice, on a shard that failed, and on a test that did not pass: a skip passes pytest, and must not pass the gate. The plugin's cases run pytest on a small suite of their own, in a subprocess, so
they need no database.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import shards

HERE = Path(__file__).resolve().parent
NEW = "tests/service/test_added_after_the_durations.py"


def suite_files() -> list[str]:
    return sorted(f"tests/service/{p.name}" for p in HERE.glob("test_*.py"))


# ----------------------------------------------------------------------------------------------- the split, on this suite

@pytest.mark.parametrize("total", range(1, 9))
def test_each_test_file_goes_to_one_shard(total):
    files = suite_files() + [NEW]
    parts = shards.split(files, shards.load_durations(), total)
    assert len(parts) == total
    assert sorted(f for part in parts for f in part) == sorted(files)
    for part in parts:
        assert part == [f for f in files if f in part], "a shard keeps the collection's order"


def test_the_split_is_the_same_in_every_process():
    """No hash or set order: three interpreters with three hash seeds give the split this one gives."""
    files = suite_files() + [NEW]
    here = shards.split(files, shards.load_durations(), 6)
    code = "import json, sys, shards; print(json.dumps(shards.split(json.loads(sys.argv[1]), shards.load_durations(), 6)))"
    for seed in ("0", "1", "4242"):
        out = subprocess.run([sys.executable, "-c", code, json.dumps(files)], cwd=HERE, capture_output=True, text=True,
                             env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(HERE)}, check=True).stdout
        assert json.loads(out) == here, f"PYTHONHASHSEED={seed}"


@pytest.mark.parametrize("total", range(2, 9))
def test_no_shard_carries_more_than_the_greedy_bound(total):
    """List scheduling's bound (Graham, 1969): the fullest shard holds at most the mean load plus the heaviest file."""
    seconds = shards.load_durations()
    files = suite_files()
    known = [seconds[f] for f in files if f in seconds]
    weight = {f: seconds.get(f, sum(known) / len(known)) for f in files}
    loads = [sum(weight[f] for f in part) for part in shards.split(files, seconds, total)]
    assert max(loads) <= sum(weight.values()) / total + max(weight.values()) + 1e-6


def test_the_recorded_seconds_name_test_files():
    seconds = shards.load_durations()
    assert seconds and all(f.startswith("tests/service/test_") and f.endswith(".py") for f in seconds)


def test_the_average_weighs_each_file_over_the_runs_that_measured_it(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"x.py": 10, "y.py": 4}))
    (tmp_path / "b.json").write_text(json.dumps({"x.py": 20, "z.py": 1}))
    p = subprocess.run([sys.executable, str(HERE / "shards.py"), "average", str(tmp_path / "a.json"), str(tmp_path / "b.json")],
                       capture_output=True, text=True, check=True)
    assert json.loads(p.stdout) == {"x.py": 15.0, "y.py": 4.0, "z.py": 1.0}


@pytest.mark.parametrize("spec", ["0/3", "4/3", "3", "1/0", "-1/3", "1/3/", " 1/3"])
def test_a_shard_is_i_of_n(spec):
    with pytest.raises(ValueError, match="I/N"):
        shards.parse(spec)


# ------------------------------------------------------------------------------------------- the check, on records

FILES = {"tests/service/test_a.py": ["test_one", "test_two[a::b]", "test_two[c]"],
         "tests/service/test_b.py": ["TestB::test_one", "TestB::test_two"],
         "tests/service/test_c.py": ["test_one"],
         "tests/service/test_d.py": ["test_one", "test_two"],
         "tests/service/test_e.py": ["test_one"]}
COLLECTED = [f"{f}::{t}" for f, tests in FILES.items() for t in tests]


def records(total: int = 3) -> list[dict]:
    """The records of a whole run: each shard kept and ran the tests of its files."""
    parts = shards.split(list(FILES), {"tests/service/test_a.py": 9.0}, total)
    out = []
    for i, part in enumerate(parts, 1):
        kept = [n for n in COLLECTED if shards.file_of(n) in part]
        out.append({"shard": f"{i}/{total}", "index": i, "total": total, "exitstatus": 0, "wall": 1.0,
                    "collected": list(COLLECTED), "selected": kept, "ran": list(kept),
                    "outcomes": {n: "passed" for n in kept}, "reasons": {}, "collect_skipped": {},
                    "seconds": {f: 1.0 for f in part}})
    return out


def lose(rs):
    rs[1]["selected"].pop()
    rs[1]["ran"].pop()


def lose_a_run(rs):
    rs[0]["ran"].pop()


def twice(rs):
    rs[0]["selected"].append(rs[1]["selected"][0])
    rs[0]["ran"].append(rs[1]["ran"][0])


def stranger(rs):
    rs[0]["ran"].append("tests/service/test_z.py::test_never_collected")


def other_suite(rs):
    rs[2]["collected"] = rs[2]["collected"][:-1]


def missing(rs):
    del rs[2]


def again(rs):
    rs.append(json.loads(json.dumps(rs[0])))


def outside(rs):
    rs[2]["index"] = 4


def totals(rs):
    rs[1]["total"] = 4


def failed(rs):
    rs[1]["exitstatus"] = 1


def none(rs):
    rs.clear()


def torn(rs):
    """test_a.py's last test moved to another shard: no test lost or twice, but the file is no longer whole."""
    holder = next(r for r in rs if "tests/service/test_a.py::test_two[c]" in r["selected"])
    other = next(r for r in rs if r is not holder)
    for key in ("selected", "ran"):
        holder[key].remove("tests/service/test_a.py::test_two[c]")
        other[key].append("tests/service/test_a.py::test_two[c]")


def skipped(rs):
    n = rs[0]["ran"][0]
    rs[0]["outcomes"][n], rs[0]["reasons"][n] = "skipped", "Skipped: helm is not installed"


def xfailed(rs):
    n = rs[1]["ran"][0]
    rs[1]["outcomes"][n], rs[1]["reasons"][n] = "xfailed", "a known bug"


def unrecorded(rs):
    del rs[2]["outcomes"][rs[2]["ran"][0]]


def module_skipped(rs):
    """A module skipped while it is collected: every shard collects it, so every record names it; the check names it once."""
    for r in rs:
        r["collect_skipped"]["tests/service/test_f.py"] = "Skipped: jq is not installed"


def test_the_records_of_a_whole_run_pass():
    assert shards.check(records(), "success") == []
    assert shards.check(records(1), "success") == []


MUTANTS = [
    (lose, "success", "no shard kept 1 of the collected tests"),
    (lose_a_run, "success", "no shard ran 1 of the collected tests"),
    (twice, "success", "kept more than once (1): tests/service/test_b.py::TestB::test_one"),
    (stranger, "success", "a shard ran what was not collected (1): tests/service/test_z.py::test_never_collected"),
    (other_suite, "success", "shard 3/3 collected another suite than shard 1/3"),
    (missing, "success", "no record from shard 3/3"),
    (again, "success", "more than one record from shard 1/3"),
    (outside, "success", "a record from a shard outside 1 to 3: [4]"),
    (totals, "success", "the records disagree on the number of shards: [3, 4]"),
    (failed, "success", "shard 2/3 ended with pytest's exit status 1"),
    (none, "success", "no shard record"),
    (torn, "success", "a test file's tests were kept by more than one shard: tests/service/test_a.py"),
    (skipped, "success", "1 tests did not pass, and the suite passes every test: "
                         "tests/service/test_a.py::test_one skipped (Skipped: helm is not installed)"),
    (xfailed, "success", "1 tests did not pass, and the suite passes every test: tests/service/test_b.py::TestB::test_one xfailed "
                         "(a known bug)"),
    (unrecorded, "success", "a shard ran 1 tests with no outcome recorded: 3/3: tests/service/test_c.py::test_one"),
    (module_skipped, "success", "1 files or classes were skipped at collection: tests/service/test_f.py (Skipped: jq is not installed)"),
    (None, "failure", "result is 'failure'"),
    (None, "cancelled", "result is 'cancelled'"),
    (None, "skipped", "result is 'skipped'"),
]


@pytest.mark.parametrize("mutant, result, named", MUTANTS, ids=[m.__name__ if m else f"result-{r}" for m, r, _ in MUTANTS])
def test_the_check_fails_on_each_way_a_test_is_lost(mutant, result, named):
    rs = records()
    if mutant:
        mutant(rs)
    problems = shards.check(rs, result)
    assert any(named in p for p in problems), problems


def test_a_lost_test_is_named():
    rs = records()
    lost = rs[1]["selected"][-1]
    lose(rs)
    assert [p for p in shards.check(rs, "success") if lost in p] != []


# -------------------------------------------------------------------------------- the plugin, on a suite of its own

SUITE = {
    "test_a.py": 'import pytest\n\n@pytest.mark.parametrize("v", ["x::y", "z"])\ndef test_param(v):\n    assert v\n\n\n'
                 "def test_plain():\n    pass\n",
    # A file's tests stay in one shard: the module fixture runs once, and the second test sees the first's call.
    "test_b.py": "import pytest\n\nCALLS = []\n\n\n@pytest.fixture(scope='module')\ndef once():\n    CALLS.append(1)\n"
                 "    return len(CALLS)\n\n\ndef test_first(once):\n    assert once == 1\n\n\n"
                 "def test_second(once):\n    assert once == 1 and CALLS == [1]\n",
    # SHARD_TEST_MODE makes a test skip, in its body or its fixture, or xfail, or a module skip, or a test fail.
    "test_c.py": "import os\n\nimport pytest\n\nMODE = os.environ.get('SHARD_TEST_MODE', '')\n\n\n@pytest.fixture\ndef tool():\n"
                 "    if MODE == 'setup-skip':\n        pytest.skip('no tool on this runner')\n\n\n"
                 "def test_skipped_when_told(tool):\n    if MODE == 'skip':\n        pytest.skip('told to skip')\n\n\n"
                 "def test_xfail_when_told():\n    if MODE == 'xfail':\n        pytest.xfail('told to xfail')\n\n\n"
                 "def test_c():\n    pass\n",
    "test_d.py": "import os\n\nimport pytest\n\nif os.environ.get('SHARD_TEST_MODE') == 'module-skip':\n"
                 "    pytest.skip('no tool for this module', allow_module_level=True)\n\n\n"
                 "class TestD:\n    def test_one(self):\n        pass\n\n    def test_two(self):\n        pass\n",
    "test_e.py": "import os\n\n\ndef test_e():\n    assert os.environ.get('SHARD_TEST_MODE') != 'fail', 'told to fail'\n",
}
SECONDS = {"test_a.py": 30, "test_b.py": 20, "test_c.py": 10, "test_d.py": 10}     # test_e.py is new: the mean, 17.5
# Longest first, each to the emptiest shard: a 30 to 1, b 20 to 2, e 17.5 to 3, c 10 to 3 (27.5), d 10 to 2 (30).
EXPECTED = {1: ["test_a.py"], 2: ["test_b.py", "test_d.py"], 3: ["test_c.py", "test_e.py"]}


@pytest.fixture
def suite(tmp_path):
    for name, text in SUITE.items():
        (tmp_path / name).write_text(text)
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "seconds.json").write_text(json.dumps(SECONDS))
    (tmp_path / "records").mkdir()
    return tmp_path


def run_shard(suite: Path, *args: str, mode: str = "") -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_") and k != "SHARD_TEST_MODE"}
    env.update(PYTHONPATH=str(HERE), PYTHONDONTWRITEBYTECODE="1", SHARD_TEST_MODE=mode)
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "shard_plugin", *args],
                          cwd=suite, env=env, capture_output=True, text=True, timeout=120)


def shard(suite: Path, i: int, total: int = 3, seconds: str = "seconds.json", mode: str = "") -> subprocess.CompletedProcess:
    return run_shard(suite, "--shard", f"{i}/{total}", "--shard-record", str(suite / "records" / f"shard-{i}.json"),
                     "--shard-durations", str(suite / seconds), mode=mode)


def recorded(suite: Path) -> list[dict]:
    rs, problems = shards.load_records(suite / "records")
    assert problems == []
    return rs


def test_three_shards_run_the_suite_once(suite):
    runs = {i: shard(suite, i) for i in (1, 2, 3)}
    for i, p in runs.items():
        assert p.returncode == 0, p.stdout + p.stderr
    rs = recorded(suite)
    assert shards.check(rs, "success") == []
    collected = rs[0]["collected"]
    assert len(collected) == 11 and "test_a.py::test_param[x::y]" in collected
    for r in rs:
        assert sorted({shards.file_of(n) for n in r["selected"]}) == EXPECTED[r["index"]]
        assert r["selected"] == [n for n in collected if n in r["selected"]], "a shard runs its tests in the collection's order"
        assert r["ran"] == r["selected"]
        assert r["outcomes"] == {n: "passed" for n in r["ran"]} and r["reasons"] == {} and r["collect_skipped"] == {}
        assert sorted(r["seconds"]) == EXPECTED[r["index"]]
    assert "4 passed, 7 deselected" in runs[3].stdout
    assert "shard 2/3: 2 of 5 test files, 4 of 11 tests kept, 4 ran" in runs[2].stdout
    assert "shard 3/3: 2 of 5 test files, 4 of 11 tests kept, 4 ran; files with no recorded seconds, weighed at the mean: 1" \
        in runs[3].stdout


def test_the_check_fails_when_a_shard_never_ran(suite):
    shard(suite, 1)
    shard(suite, 2)
    problems = shards.check(recorded(suite), "success")
    assert "no record from shard 3/3" in problems
    assert "no shard kept 4 of the collected tests: test_c.py::test_skipped_when_told, test_c.py::test_xfail_when_told, " \
           "test_c.py::test_c, test_e.py::test_e" in problems, problems


def test_the_check_fails_when_a_shard_splits_on_other_seconds(suite):
    """Shard 3 reads no seconds, so it splits by name alone and keeps test_c.py only: test_e.py is lost."""
    (suite / "none.json").write_text("{}")
    shard(suite, 1)
    shard(suite, 2)
    assert shard(suite, 3, seconds="none.json").returncode == 0
    problems = shards.check(recorded(suite), "success")
    assert problems == ["no shard kept 1 of the collected tests: test_e.py::test_e",
                        "no shard ran 1 of the collected tests: test_e.py::test_e"]


def test_the_check_fails_when_a_shard_fails(suite):
    shard(suite, 1)
    shard(suite, 2)
    p = shard(suite, 3, mode="fail")
    assert p.returncode == 1, p.stdout
    assert shards.check(recorded(suite), "failure") == ["the service-shard jobs' result is 'failure', not 'success': "
                                                        "a shard failed, was cancelled or did not run",
                                                        "shard 3/3 ended with pytest's exit status 1",
                                                        "1 tests did not pass, and the suite passes every test: test_e.py::test_e "
                                                        "failed (AssertionError: told to fail)"]


@pytest.mark.parametrize("mode, named", [
    ("skip", "test_c.py::test_skipped_when_told skipped (Skipped: told to skip)"),
    ("setup-skip", "test_c.py::test_skipped_when_told skipped (Skipped: no tool on this runner)"),
    ("xfail", "test_c.py::test_xfail_when_told xfailed (told to xfail)"),
], ids=["skip", "setup-skip", "xfail"])
def test_the_check_fails_when_a_test_does_not_pass(suite, mode, named):
    """pytest passes a skip or an xfail, so every shard here exits 0 and its job is green: the check is what fails."""
    for i in (1, 2, 3):
        assert shard(suite, i, mode=mode).returncode == 0
    assert shards.check(recorded(suite), "success") == [f"1 tests did not pass, and the suite passes every test: {named}"]


def test_the_check_fails_when_a_module_is_skipped_at_collection(suite):
    """test_d.py skips itself while it is collected: it has no test to run, so only the record of collection names it."""
    for i in (1, 2, 3):
        assert shard(suite, i, mode="module-skip").returncode == 0
    assert shards.check(recorded(suite), "success") == ["1 files or classes were skipped at collection: test_d.py "
                                                        "(Skipped: no tool for this module)"]


def test_the_command_line_check(suite):
    for i in (1, 2, 3):
        shard(suite, i)
    out, summary = suite / "measured.json", suite / "summary.md"
    cmd = [sys.executable, str(HERE / "shards.py"), "check", str(suite / "records"), "--result", "success",
           "--durations", str(out), "--summary", str(summary)]
    p = subprocess.run(cmd, capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert sorted(json.loads(out.read_text())) == sorted(SUITE)
    assert "| 2/3 | 0 | 2 | 4 | 4 | 4 |" in summary.read_text()
    (suite / "records" / "shard-2.json").unlink()
    p = subprocess.run(cmd, capture_output=True, text=True)
    assert p.returncode == 1 and "  FAIL no record from shard 2/3" in p.stdout, p.stdout


@pytest.mark.parametrize("args, says", [
    (["--shard", "4/3"], "a shard is I/N with 1 <= I <= N, not '4/3'"),
    (["--shard", "0/3"], "a shard is I/N"),
    (["--shard", "6/6"], "shard 6/6 has no test file: the suite has 5 files for 6 shards"),
    (["--shard-record", "r.json"], "--shard-record needs --shard I/N"),
], ids=["past-the-total", "zero", "more-shards-than-files", "record-without-shard"])
def test_a_wrong_shard_is_a_usage_error(suite, args, says):
    p = run_shard(suite, *args, "--shard-durations", str(suite / "seconds.json"))
    assert p.returncode == 4 and says in p.stderr, (p.returncode, p.stdout, p.stderr)


def test_seconds_that_are_not_seconds_are_a_usage_error(suite):
    (suite / "bad.json").write_text(json.dumps({"test_a.py": "slow"}))
    p = run_shard(suite, "--shard", "1/3", "--shard-durations", str(suite / "bad.json"))
    assert p.returncode == 4 and "the seconds of ['test_a.py'] are not a number" in p.stderr, p.stderr


def test_without_a_shard_the_plugin_keeps_the_whole_suite(suite):
    p = run_shard(suite)
    assert p.returncode == 0 and "11 passed" in p.stdout and "deselected" not in p.stdout, p.stdout


SUBTEST = ("import os\n\nimport pytest\n\n\ndef test_sub(subtests):\n    with subtests.test(msg='one'):\n"
           "        if os.environ.get('SHARD_TEST_MODE') == 'subtest-skip':\n            pytest.skip('no tool for this subtest')\n")


@pytest.mark.parametrize("verbosity", [["-o", "verbosity_subtests=0"], []], ids=["subtests-verbosity-0", "ci-q"])
def test_the_check_fails_when_a_subtest_is_skipped_at_any_verbosity(suite, verbosity):
    """pytest's subtests give a skipped subtest no category when their verbosity is 0 (`addopts = -v` beside CI's -q, or
    verbosity_subtests = 0), and its summary then counts no skip: the record must not depend on how the summary is shown."""
    (suite / "test_f.py").write_text(SUBTEST)
    for i in (1, 2, 3):
        p = run_shard(suite, "--shard", f"{i}/3", "--shard-record", str(suite / "records" / f"shard-{i}.json"),
                      "--shard-durations", str(suite / "seconds.json"), *verbosity, mode="subtest-skip")
        assert p.returncode == 0, p.stdout + p.stderr
    assert shards.check(recorded(suite), "success") == [
        "1 tests did not pass, and the suite passes every test: test_f.py::test_sub skipped (Skipped: no tool for this subtest)"]
