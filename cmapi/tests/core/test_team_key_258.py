"""#258: the label that names a namespace's team is metadata-keys.yaml `teamKey`, not a key hard-coded in the pipeline.

Before the fix core/pipeline.py read `cmapi.net/team` for placement, the approval fact `team`, the daily auto-approval
allowance per team and change_requests.team. The owner's company example declares no `cmapi.net/team`, so with it no
namespace had a team and the allowance never applied. The loader now reads `teamKey`, `cmapi.net/team` when it is left out,
and refuses one that the file does not declare as a label: the allowance would then apply to no namespace, silently.
"""
from __future__ import annotations

import copy
import re

import pytest
import yaml

from cmapi.core.metadata import DEFAULT_TEAM_KEY, MetadataKeys
from conftest import EX
from test_metadata_loader_shape_338 import shipped

COMPANY = EX / "cluster-configs/policies/metadata-keys.company.yaml"
REFERENCE = EX / "cluster-configs/policies/metadata-keys.yaml"


@pytest.fixture
def company() -> dict:
    return copy.deepcopy(yaml.safe_load(COMPANY.read_text()))


def test_the_company_example_names_the_mnemonic_as_its_team(company):
    keys = MetadataKeys(company)
    assert keys.team_key == "company.net/mnemonic"
    assert keys.team_of({"company.net/mnemonic": "abc", "cmapi.net/team": "other"}) == "abc"


def test_a_file_without_team_key_keeps_cmapi_net_team():
    raw = yaml.safe_load(REFERENCE.read_text())
    raw.pop("teamKey", None)
    keys = MetadataKeys(raw)
    assert keys.team_key == DEFAULT_TEAM_KEY == "cmapi.net/team"
    assert keys.team_of({"cmapi.net/team": "payments"}) == "payments"
    assert keys.team_of({}) is None and keys.team_of(None) is None


def test_a_team_key_in_extra_labels_is_accepted(company):
    company["extraLabels"]["keys"] = {"company.net/squad": {"pattern": "^[a-z]{2,20}$", "example": "checkout"}}
    company["teamKey"] = "company.net/squad"
    assert MetadataKeys(company).team_key == "company.net/squad"


@pytest.mark.parametrize("value, message", [
    ("cmapi.net/team", "teamKey: cmapi.net/team is not a label that requiredLabels or extraLabels.keys declares"),
    ("company.net/mnemonic-confluence", "(it is declared as an annotation)"),
    ("cmapi.net/tier", "teamKey: cmapi.net/tier is not a label that requiredLabels or extraLabels.keys declares"),
    ("", "teamKey must be a label key, as text, not the text ''"),
    (["company.net/mnemonic"], "teamKey must be a label key, as text, not a list"),
])
def test_a_team_key_that_is_not_a_declared_label_is_refused(company, value, message):
    company["teamKey"] = value
    with pytest.raises(ValueError, match=re.escape(message)):
        MetadataKeys(company)


def test_a_misspelt_team_key_stanza_is_refused(company):
    company["teamkey"] = company.pop("teamKey")
    with pytest.raises(ValueError, match=re.escape("unknown stanza 'teamkey': did you mean teamKey?")):
        MetadataKeys(company)


@pytest.mark.parametrize("name", sorted(shipped()))
def test_every_shipped_copy_names_a_declared_team_label(name):
    """A shipped file whose team label is not declared would give no namespace a team, and the allowance would apply to none."""
    keys = MetadataKeys(shipped()[name])
    assert keys.team_key in keys.rules["label"], (name, keys.team_key)


def test_company_create_schema_identifies_the_placement_team(company):
    labels = MetadataKeys(company).keys_view()["labels"]
    assert labels["x-cmapi-team-key"] == "company.net/mnemonic"


def test_additional_company_example_declares_its_effective_team_key():
    keys = MetadataKeys.load(EX / "cluster-configs/policies/metadata-keys.company-479.yaml")
    assert keys.team_key in keys.rules["label"]
