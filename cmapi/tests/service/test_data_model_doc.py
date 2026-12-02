"""docs/16-data-model.md holds the schema as scripts/db-schema-doc.py reads it from the migrated test database.
A migration that changes the schema without the document fails here."""
from __future__ import annotations

import ast
import importlib.util
import re
from pathlib import Path

from cmapi.core.lifecycle import Event
from conftest import DB_URL

ROOT = Path(__file__).resolve().parents[3]


def test_the_data_model_document_is_the_schema_of_the_migrations(database):
    spec = importlib.util.spec_from_file_location("db_schema_doc", ROOT / "scripts" / "db-schema-doc.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    doc = (ROOT / "docs" / "16-data-model.md").read_text()
    begin, end = "<!-- schema:begin -->\n", "<!-- schema:end -->"
    assert begin in doc and end in doc, "docs/16-data-model.md has lost its marker lines"
    written = doc.split(begin, 1)[1].split(end, 1)[0]
    assert written == module.render(DB_URL), \
        "the schema changed: run scripts/db-schema-doc.py and replace the text between the marker lines of docs/16-data-model.md"


def test_documented_request_events_cover_the_service_writers():
    source = ROOT / "cmapi" / "src"
    # insert() and move() write the lifecycle enum's value. All other notes go through event().
    written = {event.value for event in Event if event != Event.PLAN_FAILED}
    for path in (source / "cmapi").rglob("*.py"):
        module = ".".join(path.relative_to(source).with_suffix("").parts)
        for call in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if (module != "cmapi.core.lifecycle" and isinstance(call, ast.Attribute)
                    and call.attr == "PLAN_FAILED"):
                raise AssertionError(f"review the unwritten plan_failed event in docs/16: {path}:{call.lineno}")
            if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute) or call.func.attr != "event":
                continue
            name = call.args[1] if len(call.args) > 1 else next(kw.value for kw in call.keywords if kw.arg == "event")
            if isinstance(name, ast.Constant):
                written.add(name.value)
            elif isinstance(name, ast.Name):
                written.add(getattr(importlib.import_module(module), name.id))
            elif module == "cmapi.core.db.repo" and ast.unparse(name) in {"event.value", "first_event.value"}:
                continue
            else:
                raise AssertionError(f"unrecognized request event at {path}:{call.lineno}")

    doc = (ROOT / "docs" / "16-data-model.md").read_text()
    section = doc.split("### `request_events`", 1)[1].split("\n### ", 1)[0]
    event_row = next(line for line in section.splitlines() if line.startswith("| `event` |"))
    missing = written - set(re.findall(r"`([\w-]+)`", event_row))
    assert not missing, f"request_events.event is missing {sorted(missing)}"
    assert "`plan_failed`" in section and "no code writes it" in section
