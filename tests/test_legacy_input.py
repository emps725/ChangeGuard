"""Offline tests for the record adapter. Records are mocks unless stated."""

import pytest
from git import Repo

from backend import demo, graph
from backend.ai import legacy_input as li
from backend.ai import risk_calculator as rc
from backend.ai import workflow as wf
from backend.services.diff_service import GitDiffService
from tests import test_ai_workflow as t
from tests import test_evidence_validator as fx
from tests.ai_fixtures import BASE, TARGET, legacy_report


def record(**over):
    """A mocked record in the worker's shape, after its status is final."""
    data = legacy_report()
    data.update(
        status="completed",
        diff="-old\n+new\n",
        contracts=[],
        cascades=[],
        removed_fields=[],
        tests=[],
    )
    data.update(over)
    return data


def run(request, reader, providers=()):
    """Offline by default. The agents are the workflow test fakes."""
    return t.run(request, providers, reader=reader)


class Reader:
    def __init__(self, text="x = 1\n", error=None):
        self.text, self.error, self.asked = text, error, []

    def read(self, commit, path):
        self.asked.append((commit, path))
        if self.error:
            raise self.error
        return self.text


def test_completed_record_becomes_a_request():
    reader = Reader()
    out = li.request_from_record(record(), reader)
    assert out.refusal is None and out.notices == ()
    assert out.request.identity.base_commit == BASE
    assert out.request.dependencies.changed == ("payment.py",)
    assert out.request.field_claims == () and out.request.test_records == ()
    assert set(reader.asked) == {(BASE, "payment.py"), (TARGET, "payment.py")}


def test_partial_record_is_converted_and_flagged():
    data = record(
        status="partial",
        parse_complete=False,
        limitations=["Python parse failed: broken.py", "File-level candidates only."],
    )
    out = li.request_from_record(data, Reader())
    assert out.request.dependencies.parse_complete is False
    assert li.Notice.DISCOVERY_INCOMPLETE in out.notices
    assert out.request.parse_failures


@pytest.mark.parametrize(
    "status,refusal",
    [
        ("pending", li.Refusal.NOT_FINISHED),
        ("running", li.Refusal.NOT_FINISHED),
        ("failed", li.Refusal.ANALYSIS_FAILED),
        ("mystery", li.Refusal.MALFORMED),
        (None, li.Refusal.MALFORMED),
    ],
)
def test_unfinished_and_failed_jobs_are_refused(status, refusal):
    out = li.request_from_record(record(status=status, error="SECRET"), Reader())
    assert out.request is None and out.refusal == refusal


def test_oversized_repository_never_reads_as_no_impact():
    data = record(
        status="partial",
        diff_only=True,
        nodes=[],
        edges=[],
        changed=[],
        evidence=[],
        eligible=0,
    )
    del data["parse_complete"], data["test_count"]  # as the worker stores it
    out = li.request_from_record(data, Reader())
    assert out.request.dependencies is None
    assert out.notices == (li.Notice.OVERSIZED,)
    result = run(out.request, None)
    assert result.report.status == "partial"
    assert result.report.risk.score is None and result.report.findings == ()


@pytest.mark.parametrize("key", ["nodes", "edges", "evidence", "parse_complete"])
def test_missing_graph_data_is_unknown(key):
    data = record()
    del data[key]
    out = li.request_from_record(data, Reader())
    assert out.request.dependencies is None and out.request.compatibility == ()
    assert li.Notice.GRAPH_UNAVAILABLE in out.notices


def test_malformed_contract_entries_do_not_invent_compatibility():
    out = li.request_from_record(record(contracts=[{"nonsense": 1}]), Reader())
    assert out.request.compatibility == ()
    assert li.Notice.COMPATIBILITY_UNAVAILABLE in out.notices


@pytest.mark.parametrize(
    "reader", [None, Reader(error=OSError("SECRET")), Reader(text=None)]
)
def test_missing_snapshots_are_flagged(reader):
    out = li.request_from_record(record(), reader)
    assert li.Notice.SOURCE_UNAVAILABLE in out.notices
    result = run(out.request, reader)
    assert result.report.findings == () and result.evidence_notes == ()
    assert result.report.status == "partial"


def test_unreadable_source_keeps_a_parse_failure_material():
    data = record(
        parse_complete=False,
        limitations=["Python parse failed: broken.py", "File-level candidates only."],
    )
    out = li.request_from_record(data, Reader(error=OSError()))
    assert all(f.sources == () for f in out.request.parse_failures)


def test_empty_diff_makes_no_request_to_any_model():
    data = record(
        diff="", files=[], changed=[], nodes=[], edges=[], evidence=[], eligible=4
    )
    out = li.request_from_record(data, Reader())
    assert out.refusal is None
    calls = []
    providers = (wf.Provider("gemini", "m", lambda *a: calls.append(a)),)
    result = run(out.request, Reader(), providers)
    assert calls == [] and result.usage.request_attempts == 0


def test_unknown_risk_factor_stays_unknown():
    out = li.request_from_record(record(), None)
    result = run(out.request, None)
    assert result.report.risk.score is None
    assert result.report.risk.level == "unknown"


@pytest.mark.parametrize(
    "bad",
    [
        {"base_commit": "short"},
        {"files": None},
        {"files": [{"status": "M"}]},
        {"diff": None},
        {"id": None},
    ],
)
def test_malformed_records_are_refused(bad):
    out = li.request_from_record(record(**bad), Reader())
    assert out.request is None and out.refusal == li.Refusal.MALFORMED


def test_non_mapping_record_is_refused():
    assert li.request_from_record(["x"]).refusal == li.Refusal.MALFORMED


def test_linked_and_truncated_records_are_flagged():
    data = record(linked=["other"], limitations=["Diff truncated."])
    out = li.request_from_record(data, Reader())
    assert {li.Notice.LINKED_EXCLUDED, li.Notice.DIFF_TRUNCATED} <= set(out.notices)


def test_real_graph_output_converts_without_importing_the_application(tmp_path):
    """Real ``graph.analyze`` on the generated fixture; the job fields are mocked."""
    demo.fixture(tmp_path)
    repo = Repo(tmp_path / "demostore")
    with repo:
        base = repo.head.commit.parents[0].hexsha
        diff = GitDiffService(tmp_path).extract("demostore", base, "HEAD")
        changed = repo.git.diff("--name-only", base, "HEAD").splitlines()
        diff["files"] = [dict(status="M", old_path=p, new_path=p) for p in changed]
        data = dict(id="d", status="completed", **diff, **graph.analyze(repo, diff))
        reader = fx.GitSnapshots(repo)
        out = li.request_from_record(data, reader)
        result = run(out.request, reader)
    assert out.notices == ()
    assert out.request.compatibility == rc.compatibility_from_legacy(data)
    assert (result.report.risk.score, result.report.risk.level) == (37.67, "low")
