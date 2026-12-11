"""The `file:line` citations of docs/14, docs/15, docs/16 and docs/21 point at the code that they name (#178, BUG-47).

scripts/doc-citations.py holds each citation to the text in docs/citations.lock.json. The first test is the check on this
tree. The others run the script on a small copy, to show that the check can fail and that --relocate repairs a move.

The check holds a citation to the text recorded for it, so it cannot see a merge that keeps both sides: two ranges of one
thing, each recorded with whatever its line holds after the merge. The last tests look for what such a merge leaves (#942).
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "doc-citations.py"
CODE = "def one():\n    return 1\n\n\ndef two():\n    value = 2\n    return value\n"
DOC = "# Authorization\n\nOne is the first (`pkg/code.py:1-2`). Two holds a value (`code.py:6`), and returns it (`:7`).\n"


def run(root: Path, mode: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), mode, "--root", str(root)], capture_output=True, text=True)


def test_each_citation_of_the_documents_is_the_text_that_was_recorded_for_it():
    r = run(ROOT, "--check")
    assert r.returncode == 0, ("a cited file changed. Run `python scripts/doc-citations.py --relocate`; for what it cannot move, read the code, "
                               "correct the citation and run --write.\n" + r.stderr)
    assert len(json.loads((ROOT / "docs/citations.lock.json").read_text())) >= 80


@pytest.fixture
def copy(tmp_path) -> Path:
    """A repository with the four documents, one of them with three citations, and their lock."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/code.py").write_text(CODE)
    (tmp_path / "docs/14-authorization.md").write_text(DOC)
    for name in ("15-keycloak-integration.md", "16-data-model.md", "21-usage-from-thanos.md", "24-cluster-onboarding.md"):
        (tmp_path / "docs" / name).write_text("No citation here. The database is on `127.0.0.1:55432`.\n")
    for cmd in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", "-C", str(tmp_path), *cmd], check=True, capture_output=True)
    assert run(tmp_path, "--write").returncode == 0
    assert run(tmp_path, "--check").returncode == 0
    return tmp_path


def test_a_citation_resolves_a_short_name_and_a_line_alone(copy):
    listed = run(copy, "--list").stdout.splitlines()
    assert [line.split("\t")[1] for line in listed] == ["pkg/code.py:1-2", "pkg/code.py:6-6", "pkg/code.py:7-7"]
    assert set(json.loads((copy / "docs/citations.lock.json").read_text())) == {
        "docs/14-authorization.md|pkg/code.py|1-2", "docs/14-authorization.md|pkg/code.py|6-6", "docs/14-authorization.md|pkg/code.py|7-7"}


def test_lines_added_above_a_cited_range_fail_the_check_and_relocate_repairs_the_citation(copy):
    (copy / "pkg/code.py").write_text('"""A module."""\nimport os\n\n' + CODE)
    r = run(copy, "--check")
    assert r.returncode == 1 and r.stderr.count("run --relocate") == 3, r.stderr
    assert "`pkg/code.py:6` moved to line 9" in r.stderr
    r = run(copy, "--relocate")
    assert r.returncode == 0 and "3 citations moved" in r.stdout, r.stdout + r.stderr
    assert (copy / "docs/14-authorization.md").read_text() == DOC.replace("code.py:1-2", "code.py:4-5").replace("code.py:6", "code.py:9").replace("`:7`", "`:10`")
    assert run(copy, "--check").returncode == 0


def test_relocation_preserves_both_recorded_texts_when_one_would_displace_the_other(copy):
    doc = copy / "docs/14-authorization.md"
    source = copy / "pkg/code.py"
    doc.write_text("First setting (`pkg/code.py:1`). Second setting (`:2`).\n")
    source.write_text("first\nsecond\n")
    assert run(copy, "--write").returncode == 0
    source.write_text("second\n")
    assert run(copy, "--relocate").returncode != 0
    assert run(copy, "--check").returncode != 0, "the first setting disappeared"
    lock = json.loads((copy / "docs/citations.lock.json").read_text())
    assert sorted(lock.values()) == [["first"], ["second"]]


def test_a_changed_cited_line_needs_a_person_and_relocate_does_not_hide_it(copy):
    (copy / "pkg/code.py").write_text(CODE.replace("value = 2", "value = 3"))
    r = run(copy, "--check")
    assert r.returncode == 1 and "`pkg/code.py:6` changed: the cited code is not in the file any more" in r.stderr
    r = run(copy, "--relocate")
    assert r.returncode == 1 and "0 citations moved" in r.stdout and "a person must read" in r.stderr
    assert (copy / "docs/14-authorization.md").read_text() == DOC
    assert run(copy, "--check").returncode == 1


def test_text_that_is_now_at_two_places_is_not_moved_by_a_guess(copy):
    (copy / "pkg/code.py").write_text("    return value\n" + CODE)
    r = run(copy, "--check")
    assert r.returncode == 1 and "its text is now at lines [1, 8]" in r.stderr
    assert run(copy, "--relocate").returncode == 1


def test_a_new_citation_must_be_recorded(copy):
    doc = copy / "docs/14-authorization.md"
    doc.write_text(doc.read_text() + "\nThree is new (`pkg/code.py:5`).\n")
    r = run(copy, "--check")
    assert r.returncode == 1 and "is not in docs/citations.lock.json" in r.stderr
    assert run(copy, "--write").returncode == 0 and run(copy, "--check").returncode == 0


def test_a_removed_citation_leaves_no_entry_in_the_lock(copy):
    doc = copy / "docs/14-authorization.md"
    doc.write_text(doc.read_text().replace(", and returns it (`:7`)", ""))
    r = run(copy, "--check")
    assert r.returncode == 1 and "which no document cites" in r.stderr


def test_a_name_that_fits_two_files_or_none_is_an_error(copy):
    (copy / "other").mkdir()
    (copy / "other/code.py").write_text(CODE)
    subprocess.run(["git", "-C", str(copy), "add", "-A"], check=True)
    doc = copy / "docs/16-data-model.md"
    doc.write_text("Two is here (`code.py:5`).\n")
    r = run(copy, "--check")
    assert r.returncode == 2 and "code.py fits 2 files" in r.stderr and "write more of the path" in r.stderr
    doc.write_text("Gone (`missing.py:5`).\n")
    r = run(copy, "--check")
    assert r.returncode == 2 and "no tracked file is or ends with missing.py" in r.stderr


def test_a_range_past_the_end_of_the_file_fails(copy):
    (copy / "pkg/code.py").write_text("def one():\n    return 1\n")
    r = run(copy, "--check")
    assert r.returncode == 1 and r.stderr.count("changed") == 2


def test_one_range_that_a_document_cites_twice_is_moved_in_both_places(copy):
    """#491: two citations of one range share a lock key. relocate popped it for the first and raised KeyError on the
    second, after it had written the documents and before the lock, so the tree was left half relocated."""
    doc = copy / "docs/14-authorization.md"
    doc.write_text(DOC + "\nTwo again (`pkg/code.py:6`).\n")
    assert run(copy, "--write").returncode == 0
    (copy / "pkg/code.py").write_text('"""A module."""\nimport os\n\n' + CODE)
    r = run(copy, "--relocate")
    assert r.returncode == 0 and "4 citations moved" in r.stdout, (r.stdout, r.stderr)
    assert doc.read_text().count("`pkg/code.py:9`") == 1 and "Two holds a value (`code.py:9`)" in doc.read_text()
    assert run(copy, "--check").returncode == 0


def test_relocate_recovers_after_process_death_between_documents_and_lock(copy):
    second = copy / "docs/16-data-model.md"
    second.write_text("The return value is `pkg/code.py:7`.\n")
    assert run(copy, "--write").returncode == 0
    (copy / "pkg/code.py").write_text("# inserted\n" + CODE)
    stop_after_first_doc = """
import os, runpy, sys
from pathlib import Path
script, root = sys.argv[1:]
replace = os.replace
def interrupt(src, dst):
    replace(src, dst)
    if Path(dst).name == "14-authorization.md":
        os._exit(73)
os.replace = interrupt
sys.argv = [script, "--relocate", "--root", root]
runpy.run_path(script, run_name="__main__")
"""
    child = subprocess.run([sys.executable, "-c", stop_after_first_doc, str(SCRIPT), str(copy)])
    assert child.returncode == 73
    retry = run(copy, "--relocate")
    assert retry.returncode == 0, retry.stderr
    checked = run(copy, "--check")
    assert checked.returncode == 0, checked.stderr
    assert "`pkg/code.py:2-3`" in (copy / "docs/14-authorization.md").read_text()
    assert "`pkg/code.py:8`" in second.read_text()


# What a merge that keeps both sides leaves behind (#942): a row twice in its table, a cell "x; x", one range of a file cited
# twice or two overlapping ranges of it in one line, and two "Endpoints not yet wired" paragraphs in docs/08.
SEPARATOR_ROW = re.compile(r"\|[\s:|-]+\|?")
CITED = re.compile(r"`(?P<path>[A-Za-z0-9_./-]+\.[A-Za-z][A-Za-z0-9]*)?:(?P<start>\d+)(?:-(?P<end>\d+))?`")
OPERATION = re.compile(r"`(GET|POST|PUT|PATCH|DELETE) (/[^`\s]+)`")
DESIGN_PATH = re.compile(r"/api/v1/[A-Za-z0-9_{}/.:\-]+")


def _script():
    """scripts/doc-citations.py as a module, for its parser: the same resolution of short names and continuations as --check."""
    spec = importlib.util.spec_from_file_location("doc_citations", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module             # dataclasses resolve their module's annotations through sys.modules
    spec.loader.exec_module(module)
    return module


def _tables(text: str) -> list[list[tuple[int, list[str]]]]:
    """Each table of a Markdown text outside code fences: its rows, each with its line number and cells, without the separator."""
    tables, rows, fence = [], [], False
    for number, line in enumerate(text.splitlines(), 1):
        fence ^= line.startswith("```")
        if not fence and line.startswith("|"):
            if not SEPARATOR_ROW.fullmatch(line.strip()):
                rows.append((number, [c.strip() for c in line.strip().strip("|").split(" | ")]))
            continue
        if rows:
            tables.append(rows)
            rows = []
    return tables + ([rows] if rows else [])


def merge_artefacts_in_tables(text: str) -> list[str]:
    """A row whose first two cells (each up to its first parenthesis) another row of the table has; a cell that says one phrase
    twice, joined by "; " ("x; x" or "x; x. More"); a cell whose parts are citations only and cite one file twice
    ("`a.py:3`; `a.py:9`")."""
    found = []
    for rows in _tables(text):
        seen: dict[str, int] = {}
        for number, cells in rows:
            key = " | ".join(cell.split(" (")[0] for cell in cells[:2])
            if key in seen:
                found.append(f"line {number}: the row of line {seen[key]} again: {key[:80]}")
            seen.setdefault(key, number)
            for cell in cells:
                parts = [p.strip() for p in cell.split("; ")]
                found += [f"line {number}: {a[:80]!r} twice in one cell" for a, b in zip(parts, parts[1:])
                          if a and (b == a or b.startswith(a + ". "))]
                files: set[str] = set()
                last = ""                           # the file of a continuation such as `:12`: the one cited before it
                for part in parts:
                    named = set()
                    for m in CITED.finditer(part):
                        last = m.group("path") or last
                        named.add(last)
                    if not named or CITED.sub("", part).replace(",", "").strip():
                        continue                    # a part with words is a statement, not a citation list
                    found += [f"line {number}: {f} cited again after '; '" for f in sorted(named & files)]
                    files |= named
    return found


def test_each_row_of_docs_14_is_once_in_its_table_and_no_cell_repeats_itself():
    found = merge_artefacts_in_tables((ROOT / "docs/14-authorization.md").read_text())
    assert not found, "docs/14 keeps both sides of a merge: make each one true row, citing what holds it now\n" + "\n".join(found)


def test_the_merge_artefacts_of_a_table_are_found():
    """The check above fails on what docs/14 held at 85270eb9, so its pass means something; two rows that share only a first
    cell, as the 403s of "Each 401 and 403 in one place" do, are not one row."""
    table = ("| Route group | Where | Source |\n|---|---|---|\n"
             "| List requests | Only the environments | `requests.py:32`; `requests.py:32` |\n"
             "| List quotas | Only | `quotas/__init__.py:62`; `quotas/__init__.py:70`, `quotas/__init__.py:71` |\n"
             "| Read the namespaces | The cluster's environment; The cluster's environment. More | `router.py:199` |\n"
             "| List the adoption candidates (#739) | The cluster's environment | `router.py:61` |\n"
             "| List the adoption candidates (#739), or scan | The cluster's environment | `router.py:57` |\n"
             "| Approve | The request's environment | `requests.py:199`; `pipeline.py:794` |\n"
             "\n| Status | Code | Meaning |\n|---|---|---|\n"
             "| 403 | `forbidden` | No role |\n| 403 | `environment-forbidden` | Not here |\n")
    found = merge_artefacts_in_tables(table)
    assert len(found) == 5, found
    assert any("requests.py:32" in f and "twice" in f for f in found)
    assert any("quotas/__init__.py cited again" in f for f in found)
    assert any(f.startswith("line 5:") and "twice in one cell" in f for f in found)
    assert any("line 7: the row of line 6 again" in f for f in found)


def rows_with_one_lead(text: str) -> list[str]:
    """A row whose first cell starts as another row's of its table does, up to the first colon or parenthesis. docs/08 names
    one area in a row ("Caller and clusters: ..."), so a merge that kept both sides leaves the area twice, each side's cell
    with its own words after the lead; the two cells of `merge_artefacts_in_tables` differ then, and it sees nothing."""
    found = []
    for rows in _tables(text):
        seen: dict[str, int] = {}
        for number, cells in rows:
            lead = cells[0].split(":")[0].split(" (")[0]
            if lead in seen:
                found.append(f"line {number}: the row of line {seen[lead]} again: {lead[:80]}")
            seen.setdefault(lead, number)
    return found


@pytest.mark.parametrize("doc", ["docs/08-code-status.md", "docs/15-keycloak-integration.md", "docs/16-data-model.md",
                                 "docs/21-usage-from-thanos.md"])
def test_the_other_documents_that_merges_touch_keep_no_merge_artefact_in_a_table(doc):
    """#942 asked for docs/08 and the cited documents as for docs/14: its two duplicated rows of docs/08 passed every test."""
    text = (ROOT / doc).read_text()
    found = merge_artefacts_in_tables(text) + (rows_with_one_lead(text) if doc == "docs/08-code-status.md" else [])
    assert not found, f"{doc} keeps both sides of a merge: make each one true row\n" + "\n".join(found)


def test_two_rows_of_one_area_are_found_when_their_other_cells_differ():
    """What docs/08 held at 85270eb9, lines 50 to 54: `merge_artefacts_in_tables` passes it, so its pass on docs/08 meant nothing."""
    table = ("| What | Where | Status |\n|---|---|---|\n"
             "| Admin: `prune:confirm`, KPIs | `routers/admin.py`, `core/kpi.py`, `core/kpi_catalog.py` | Built; every KPI of docs/17 |\n"
             "| Caller and clusters: `GET /me`, `GET /clusters`, `GET /metadata-keys` | `routers/me.py:22-91` | Built and tested |\n"
             "| Admin: `prune:confirm`, KPIs | `routers/admin.py`, `core/kpi.py` | Built; KPIs read the database |\n"
             "| Caller and clusters: `GET /me`, `GET /clusters`, `GET /clusters/{id}` | `routers/me.py` | Built and tested |\n"
             "| Tiers, directory, quotas (list, suggest, CSV export) | `plugins/tiers` | Built |\n")
    assert merge_artefacts_in_tables(table) == []
    assert rows_with_one_lead(table) == ["line 5: the row of line 3 again: Admin", "line 6: the row of line 4 again: Caller and clusters"]


def test_write_keeps_what_was_read_and_takes_a_changed_citation_only_by_name(copy):
    """#942: after a merge the lock was written again, and each citation was recorded with whatever its line held. --write
    records what is new; a recorded text that differs now stops it until the person names the line that they read."""
    lock = copy / "docs/citations.lock.json"
    before = lock.read_text()
    (copy / "pkg/code.py").write_text("import os\n" + CODE)                 # every cited line now holds the line above it
    r = run(copy, "--write")
    assert r.returncode == 2 and "nothing was written" in r.stderr, r.stdout + r.stderr
    assert r.stderr.count("changed since it was recorded") == 3 and "--write --accept docs/14-authorization.md:3" in r.stderr
    assert lock.read_text() == before and run(copy, "--check").returncode == 1
    r = subprocess.run([sys.executable, str(SCRIPT), "--write", "--accept", "docs/16-data-model.md:1", "--root", str(copy)],
                       capture_output=True, text=True)
    assert r.returncode == 2 and "--accept docs/16-data-model.md:1: no changed citation is there" in r.stderr
    assert lock.read_text() == before
    r = subprocess.run([sys.executable, str(SCRIPT), "--write", "--accept", "docs/14-authorization.md:3", "--root", str(copy)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(lock.read_text())["docs/14-authorization.md|pkg/code.py|6-6"] == ["def two():"]
    assert run(copy, "--check").returncode == 0


def test_a_lock_that_a_merge_left_in_conflict_stops_write_with_what_to_do(copy):
    lock = copy / "docs/citations.lock.json"
    conflicted = "<<<<<<< ours\n" + lock.read_text() + "=======\n{}\n>>>>>>> theirs\n"
    lock.write_text(conflicted)
    for mode in ("--write", "--check"):
        r = run(copy, mode)
        assert r.returncode == 2 and "is not JSON" in r.stderr and "take either side's" in r.stderr, r.stdout + r.stderr
    assert lock.read_text() == conflicted


def test_a_line_of_the_documents_cites_a_range_of_a_file_once():
    """One thing, one citation: a merge that kept both sides cites the same code at the line numbers of each side."""
    by_line: dict[tuple[str, int], list] = {}
    for c in _script().citations(ROOT):
        by_line.setdefault((c.doc, c.line), []).append(c)
    found = [f"{doc}:{line}: {a.path}:{a.start}-{a.end} and {b.start}-{b.end}"
             for (doc, line), cs in by_line.items() for i, a in enumerate(cs) for b in cs[i + 1:]
             if a.path == b.path and a.start <= b.end and b.start <= a.end]
    assert not found, "one range of a file cited twice, or two ranges that overlap, in one line:\n" + "\n".join(found)


def _operation(path: str) -> str:
    """A path as the contract keys it: under /api/v1, each parameter one placeholder (`{clusterId}` is `{cluster_id}`)."""
    path = path.split("?")[0].rstrip("/.:,;)")      # prose ends a path with its sentence's punctuation
    if path.startswith("/clusters/"):
        path = "/api/v1" + path
    return re.sub(r"\{[^}]*\}", "{}", path)


def test_docs_08_says_once_what_is_not_built_and_names_the_endpoints_the_contract_lacks():
    text = (ROOT / "docs/08-code-status.md").read_text()
    section = text.split("\n## 4. Not built yet\n", 1)[1].split("\n## ", 1)[0]
    leads = re.findall(r"^\*\*([^*]+)\*\*", section, re.M)
    assert len(leads) == len(set(leads)), f"two paragraphs with one lead in docs/08, section 4: {sorted(leads)}"
    lead = "**Endpoints not yet wired:**"
    starts = [i for i, line in enumerate(text.splitlines()) if line.startswith(lead)]
    assert len(starts) == 1, f"{len(starts)} paragraphs of docs/08 start {lead}"
    paragraph = text[text.index(lead):].split("\n\n", 1)[0]
    contract = {_operation(p) for p in json.loads((ROOT / "cmapi/contract/openapi.json").read_text())["paths"]}
    named = {_operation(path) for _, path in OPERATION.findall(paragraph)}
    built = named & contract
    assert named and not built, f"docs/08 calls these not wired, and the contract has them: {sorted(built)}"
    design = {_operation(p) for doc in ("docs/01-design-and-architecture.md", "docs/02-technical-design-v2.md",
                                        "docs/03-usage-analysis.md")
              for p in DESIGN_PATH.findall((ROOT / doc).read_text())}
    unsaid = (design - contract) - named
    assert not unsaid, f"the design names these, the contract lacks them, and docs/08 does not say so: {sorted(unsaid)}"
