"""The committed sample reports must match what the real projection produces."""

import json
import re

import pytest

from backend.ai import report_view as rv
from tests import report_fixtures as rf
from tests import test_evidence_validator as fx
from tests.test_ai_workflow import DIFF, no_external_network  # noqa: F401

FILES = {f"{name}.json" for name in rf.SCENARIOS}
UNSAFE = re.compile(
    r"(?i)CANARY|SECRET|api[_-]?key|bearer\s|private key|password|AIza|gsk_|"
    r"sk-[A-Za-z0-9]|[A-Z]:\\\\|/Users/|\"snippet\"|\"prompt\"|rejected_|"
    r"tokens|latency|provider\"|model_id|expires_at"
)


def stored(name):
    return (rf.FOLDER / name).read_text(encoding="utf-8")


def report(name):
    return rv.PublicReport.model_validate_json(stored(f"{name}.json"))


def test_folder_holds_exactly_the_generated_files():
    found = {p.name for p in rf.FOLDER.iterdir()}
    assert found == FILES | {"index.json", "schema.json"}


def test_committed_files_match_regeneration():
    first, second = rf.render(), rf.render()
    assert first == second
    for name, text in first.items():
        assert stored(name) == text, f"{name}: run python -m tests.report_fixtures"


@pytest.mark.parametrize("name", rf.SCENARIOS)
def test_sample_matches_the_schema_and_is_safe(name):
    data = json.loads(stored(f"{name}.json"))
    schema = json.loads(stored("schema.json"))
    assert set(data) == set(schema["properties"])
    assert data == report(name).model_dump(mode="json")
    text = stored(f"{name}.json")
    assert not UNSAFE.search(text), UNSAFE.search(text)
    assert DIFF not in text
    assert not any(item["snippet"] in text for item in fx.EVIDENCE)
    assert data["observed_test_results"] == []  # nothing was run
    assert "no code or tests were run" in " ".join(data["limitations"])


def test_statuses_and_severity():
    low, high = report("completed_low_risk"), report("completed_high_risk")
    assert (low.status, low.risk.level) == ("completed", "low")
    assert (high.status, high.risk.level) == ("completed", "high")
    for name in ("unknown_score", "oversized_repository"):
        risk = report(name).risk
        assert risk.score is None and risk.level == "unknown"
        assert risk.unknown_factors
    for name in (
        "partial_missing_evidence",
        "partial_provider_failure",
        "oversized_repository",
        "truncated_diff",
    ):
        assert report(name).status == "partial", name
    for name in ("ai_disabled", "ai_consent_denied"):
        assert report(name).status == "completed" and not report(name).messages


def test_origins_are_distinguished():
    origins = {
        item.origin
        for name in rf.SCENARIOS
        for item in (*report(name).recommendations, *report(name).tests)
    }
    assert origins == {"model_assisted", "rule_based", "discovered"}
    for name in ("partial_provider_failure", "ai_disabled", "ai_consent_denied"):
        assert {r.origin for r in report(name).recommendations} == {"rule_based"}


def test_impacts_are_predictions():
    for name in rf.SCENARIOS:
        for line in report(name).impacts:
            if "may be affected" in line:
                assert "Not observed at runtime" in line


def test_b007_is_labelled_unresolved_outside_the_report():
    entry = json.loads(stored("index.json"))["b007_score_discrepancy"]
    assert entry["unresolved_issue"] == "B-007"
    assert entry["review_score"] == report("b007_score_discrepancy").risk.score
    assert entry["existing_app_score"] > entry["review_score"]
