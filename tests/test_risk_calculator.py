"""Offline tests for the deterministic calculator. All inputs are synthetic."""

import time

import pytest
from git import Repo
from pydantic import ValidationError

from backend import agents
from backend.ai import contracts as c
from backend.ai import risk_calculator as rc
from tests import ai_fixtures as fx

IDENTITY = c.identity_from_legacy(fx.legacy_report())


def modified(*paths):
    return tuple(c.ChangedFile(status="M", old_path=p, new_path=p) for p in paths)


CHANGES = modified("payment.py")


def graph(**over):
    """payment.py changed; order.py imports it; test_order.py imports order.py."""
    report = fx.legacy_report()
    edge = dict(kind="import", commit=fx.TARGET)
    report["nodes"].append(
        dict(
            id="test_order.py",
            depth=2,
            path=["payment.py", "order.py", "test_order.py"],
            refs=["E1", "E2"],
            commit=fx.TARGET,
        )
    )
    report["edges"].append(
        dict(source="order.py", target="test_order.py", eid="E2", **edge)
    )
    report["evidence"].append(
        dict(id="E2", commit=fx.TARGET, path="test_order.py", line=1, snippet="x")
    )
    report.update(tests=["test_order.py"], test_count=1)
    report.update(over)
    return c.dependency_input_from_legacy(report)


def claim(kind=c.CompatClass.CONDITIONAL, component="payment.py", **over):
    data = dict(
        component_id=component, classification=kind, basis="b", evidence_ids=["E1"]
    )
    return c.CompatibilityAssessment(**{**data, **over})


def score(dependencies=None, claims=None, changes=CHANGES, **kw):
    return rc.calculate_risk(
        IDENTITY,
        changes,
        graph() if dependencies is None else dependencies,
        (claim(),) if claims is None else claims,
        **kw,
    )


def reasons(result):
    return " | ".join(result.unknown_reasons)


@pytest.mark.parametrize(
    "factors, expected, level",
    [
        ((0, 0, 0), 0, "low"),
        ((39.99, 39.99, 39.99), 39.99, "low"),
        ((40, 40, 40), 40, "medium"),
        ((69.99, 69.99, 69.99), 69.99, "medium"),
        ((70, 70, 70), 70, "high"),
        ((100, 100, 100), 100, "high"),
        ((33.333, 0, 0), 13.33, "low"),
    ],
)
def test_levels_boundaries_and_rounding(factors, expected, level):
    result = rc.combine(*factors)
    assert (result.score, result.level) == (expected, level)


def test_formula_and_contributions():
    result = rc.combine(50, 60, 100)
    assert result.score == 66.0
    assert result.contributions.model_dump() == dict(
        dependency=20, compatibility=21, testing_gap=25
    )


@pytest.mark.parametrize("position", [0, 1, 2])
def test_any_unknown_factor_withholds_the_score(position):
    factors = [50, 50, 50]
    factors[position] = None
    result = rc.combine(*factors)
    assert result.score is None and result.level == "unknown"
    assert len(result.unknown_reasons) == 1


@pytest.mark.parametrize("bad", [-1, 101, float("nan"), "5", True])
def test_invalid_factor(bad):
    with pytest.raises(ValidationError):
        rc.combine(bad, 0, 0)


def test_full_calculation_with_evidence():
    result = score()
    # D: order.py direct (1) + test_order.py indirect (.5) over 4 eligible.
    assert result.factors.model_dump() == dict(
        dependency=37.5, compatibility=60, testing_gap=0
    )
    assert (result.score, result.level, result.rules_version) == (36.0, "low", "v1")
    assert result.evidence_ids == ("E1", "E2") and not result.unknown_reasons
    assert any("not a probability" in x for x in result.limitations)


def test_duplicates_and_changed_files_are_counted_once():
    base = graph()
    twice = base.model_copy(update=dict(candidates=base.candidates * 2))
    assert score(twice).factors.dependency == 37.5


def test_unaffected_change():
    alone = graph(nodes=[], edges=[], evidence=[], tests=[], test_count=1)
    result = score(alone, claims=(claim(evidence_ids=[], locations=[dict(path="payment.py", line=1)]),))
    assert result.factors.dependency == 0
    assert result.factors.testing_gap == 100  # the changed file has no mapped test


def test_evidence_and_population_are_required_for_d():
    base = graph()
    bare = base.candidates[1].model_copy(update=dict(evidence_ids=()))
    result = score(base.model_copy(update=dict(candidates=(bare,))))
    assert result.factors.dependency is None and "graph evidence" in reasons(result)
    small = score(graph(eligible=1))
    assert small.factors.dependency is None and "eligible" in reasons(small)
    deep = base.candidates[1].model_copy(update=dict(depth=8))
    cut = score(base.model_copy(update=dict(candidates=(deep,))))
    assert cut.factors.dependency is None and "cutoff" in reasons(cut)


def test_empty_diff_is_zero_and_must_be_consistent():
    empty = graph(changed=[], nodes=[], edges=[], evidence=[])
    result = score(empty, claims=(), changes=())
    assert (result.score, result.level) == (0, "low")
    assert "Empty diff" in result.warnings[0]
    with pytest.raises(ValueError):
        score(changes=())


def test_unindexed_changes():
    only_docs = graph(changed=[], nodes=[], edges=[], evidence=[])
    alone = score(only_docs, claims=(), changes=modified("README.md"))
    assert alone.factors.dependency == 0 and alone.score is None
    docs = score(changes=modified("payment.py", "README.md"))
    assert docs.factors.dependency == 37.5
    for path in ["billing.go", "tsconfig.json", "requirements.txt"]:
        result = score(changes=modified("payment.py", path))
        assert result.factors.dependency is None and path in reasons(result)


def test_missing_snapshot_is_unknown_not_zero():
    result = rc.calculate_risk(IDENTITY, CHANGES, None)
    assert set(result.factors.model_dump().values()) == {None}
    assert result.score is None and len(result.unknown_reasons) == 3


# --- Incomplete parsing ------------------------------------------------------


def broken(path="legacy/report.py", source="def (:\n  import os\n", kind="syntax"):
    return (c.ParseFailure(kind=kind, path=path, sources=[source]),)


def test_material_parse_failure_makes_d_unknown():
    result = score(
        graph(parse_complete=False),
        parse_failures=broken(source="from order import pay\ndef (:"),
    )
    assert result.factors.dependency is None and result.factors.testing_gap is None
    assert result.score is None and result.level == "unknown"
    assert "mentions 'order'" in reasons(result)
    assert result.factors.compatibility == 60  # positive evidence still stands


def test_unrelated_parse_failure_keeps_d_and_is_disclosed():
    result = score(graph(parse_complete=False), parse_failures=broken())
    assert result.factors.dependency == 37.5 and result.score == 36.0
    disclosed = [w for w in result.warnings if w.startswith("Unrelated")]
    assert "legacy/report.py" in disclosed[0] and "names none of" in disclosed[0]
    assert any("judged from their text" in x for x in result.limitations)


@pytest.mark.parametrize(
    "failure",
    [
        broken(path="order.py"),  # on an analyzed path
        broken(source="import PAYMENT"),
        broken(source="x = importlib.import_module(name)"),
        broken(source="requests.get('http://pay/x')"),
        broken(path="web/a.ts", source="const m = require(name)"),
        broken(path="web/a.ts", source="import('./' + name)"),
        (c.ParseFailure(kind="syntax", path="legacy/report.py"),),  # no source
        (c.ParseFailure(kind="skipped_files"),),
        (c.ParseFailure(kind="alias_config", path="tsconfig.json", sources=["{}"]),),
        (),  # parsing incomplete, nothing listed
    ],
)
def test_doubtful_relevance_counts_as_material(failure):
    result = score(graph(parse_complete=False), parse_failures=failure)
    assert result.factors.dependency is None and result.score is None


def test_one_material_failure_is_enough():
    both = broken() + broken(path="other.py", source="import payment")
    result = score(graph(parse_complete=False), parse_failures=both)
    assert result.factors.dependency is None
    assert any(w.startswith("Unrelated") for w in result.warnings)


def test_package_files_are_matched_by_folder():
    relevant = {"shop/__init__.py"}
    inside = broken(path="shop/a.py", source="from . import (")[0]
    outside = broken(path="tools/a.py", source="import os")[0]
    importer = broken(path="tools/b.py", source="import shop")[0]
    assert rc.assess_parse_failure(inside, relevant)[0]
    assert rc.assess_parse_failure(importer, relevant)[0]
    assert not rc.assess_parse_failure(outside, relevant)[0]


def test_legacy_warnings_are_parsed_conservatively():
    note = "File-level candidates only. Dynamic calls may be missing."
    report = dict(
        parse_complete=False,
        limitations=[
            "Unable to parse a.py",
            "Unresolved local import in web/b.ts: ./gone",
            "Some JS/TS files skipped (350 files, 250 KB per file).",
            "A warning added later",
            note,
            "Missing test evidence.",
        ],
    )
    found = rc.parse_failures_from_legacy(report, {"a.py": ["x = ("]})
    assert [f.kind for f in found] == [
        "syntax",
        "unresolved_import",
        "skipped_files",
        "unknown",
    ]
    assert found[0].sources == ("x = (",) and found[1].path == "web/b.ts"
    for notes in [[note], ["Unable to parse a.py"]]:
        lost = rc.parse_failures_from_legacy({**report, "limitations": notes})
        assert [f.kind for f in lost] == ["unknown"]
    assert rc.parse_failures_from_legacy({**report, "parse_complete": True}) == ()


# --- Compatibility -----------------------------------------------------------


@pytest.mark.parametrize(
    "kinds, expected",
    [
        (["INCOMPATIBLE"], 100),
        (["CONDITIONAL"], 60),
        (["COMPATIBLE"], 0),
        (["UNKNOWN"], None),
        ([], None),
        (["COMPATIBLE", "CONDITIONAL"], 60),
        (["CONDITIONAL", "INCOMPATIBLE", "UNKNOWN"], 100),
        (["CONDITIONAL", "UNKNOWN"], None),
    ],
)
def test_compatibility_classes(kinds, expected):
    result = score(claims=tuple(claim(c.CompatClass[k]) for k in kinds))
    assert result.factors.compatibility == expected


def test_demonstrated_compatibility_needs_complete_coverage():
    ok = claim(c.CompatClass.COMPATIBLE)
    two = graph(changed=["payment.py", "other.py"])
    changes = modified("payment.py", "other.py")
    assert score(two, (ok,), changes).factors.compatibility is None
    gap = score(graph(parse_complete=False), (ok,))
    assert gap.factors.compatibility is None
    partial = score(two, (claim(),), changes)
    assert partial.factors.compatibility == 60
    assert any("other.py" in w for w in partial.warnings)


def test_compatibility_claims_need_real_evidence():
    with pytest.raises(ValidationError):
        claim(evidence_ids=[])
    with pytest.raises(ValueError, match="E99"):
        score(claims=(claim(evidence_ids=["E99"]),))


def test_rules_are_configurable_but_versioned():
    custom = rc.RiskRules(version="team-2", conditional=75)
    result = score(rules=custom)
    assert result.factors.compatibility == 75 and result.rules_version == "team-2"
    for bad in [
        dict(conditional=75),
        dict(version="legacy-compat-90"),
        dict(version="x", dependency_weight=0.9),
        dict(version="x", medium_from=80),
    ]:
        with pytest.raises(ValidationError):
            rc.RiskRules(**bad)


def test_legacy_compatibility_policy():
    legacy = rc.LEGACY_COMPATIBILITY_90
    for kind in [c.CompatClass.CONDITIONAL, c.CompatClass.INCOMPATIBLE]:
        result = score(claims=(claim(kind),), rules=legacy)
        assert result.factors.compatibility == 90
    ok = score(claims=(claim(c.CompatClass.COMPATIBLE),), rules=legacy)
    assert ok.factors.compatibility is None
    gap = score(graph(parse_complete=False), parse_failures=broken(), rules=legacy)
    assert gap.factors.compatibility is None
    assert result.rules_version == "legacy-compat-90"


@pytest.mark.parametrize("d", [0, 12.5, 33.33, None])
@pytest.mark.parametrize("cc", [0, 60, 90, None])
@pytest.mark.parametrize("t", [0, 50, 100, None])
def test_formula_matches_existing_score(d, cc, t):
    old, new = agents.score(d, cc, t), rc.combine(d, cc, t)
    assert (old["score"], old["level"]) == (new.score, new.level)


# --- Testing gap -------------------------------------------------------------


def test_testing_gap_is_per_component():
    # other.py also changed and no test reaches it.
    two = graph(changed=["payment.py", "other.py"])
    result = score(two, changes=modified("payment.py", "other.py"))
    assert result.factors.testing_gap == 33.33
    assert any("No discovered test maps to: ['other.py']" in w for w in result.warnings)


def test_missing_test_information_is_unknown():
    none_found = score(graph(tests=[], test_count=0))
    assert none_found.factors.testing_gap is None
    assert "No tests were discovered" in reasons(none_found)
    unlinked = score(graph(tests=[], test_count=3))
    assert unlinked.factors.testing_gap == 100


def test_supplied_coverage():
    def coverage(complete=True, **files):
        return c.TestCoverage(
            complete=complete,
            components=[
                dict(component_id=k + ".py", test_files=v) for k, v in files.items()
            ],
        )

    everything = dict(payment=["t.py"], order=[], test_order=[])
    full = coverage(payment=["t.py"], order=[])
    assert score(coverage=full).factors.testing_gap == 50
    assert score(coverage=coverage(complete=False, **everything)).score is None
    partial = score(coverage=coverage(payment=["t.py"]))
    assert partial.factors.testing_gap is None and "order.py" in reasons(partial)


def test_removed_files_and_test_only_changes():
    deleted = (c.ChangedFile(status="D", old_path="payment.py", new_path=None),)
    result = score(changes=deleted)
    assert any("Removed paths" in w for w in result.warnings)
    only_test = graph(changed=["test_order.py"], nodes=[], edges=[], evidence=[])
    gap = score(only_test, claims=(), changes=modified("test_order.py"))
    assert gap.factors.testing_gap is None


# --- Determinism, override protection and real reports -----------------------


def test_repeatable_and_order_independent():
    base = graph()
    reordered = base.model_copy(
        update=dict(
            candidates=base.candidates[::-1],
            edges=base.edges[::-1],
            evidence=base.evidence[::-1],
        )
    )
    two = (claim(), claim(c.CompatClass.INCOMPATIBLE, evidence_ids=["E2"]))
    outputs = {
        score(g, a).model_dump_json() for g in (base, reordered) for a in (two, two[::-1])
    }
    assert len(outputs) == 1


def test_results_cannot_be_overridden():
    result = score()
    with pytest.raises(ValidationError):
        result.score = 0
    for field in ["score", "risk", "factors"]:
        with pytest.raises(ValidationError):
            c.RiskAssessment(**{"summary": "s", field: 1})


@pytest.mark.parametrize(
    "repository, expected",
    [("demostore", (60, "removed_fields")), ("servicechain", (100, "contracts"))],
)
def test_real_demo_reports(tmp_path, monkeypatch, repository, expected):
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")  # main loads .env
    from backend import main

    monkeypatch.setattr(main, "root", tmp_path)
    monkeypatch.setattr(main.diff_service, "workspace_root", tmp_path)
    main.demo.fixture(tmp_path)
    main.demo.chain(tmp_path)
    with Repo(tmp_path / repository) as repo:
        base = repo.head.commit.parents[0].hexsha
    request = main.Analysis(
        repository_id=repository, base_commit=base, target_commit="HEAD"
    )
    run = dict(id=repository, created=time.time(), **request.model_dump())
    main.worker(request, run)
    claims = rc.compatibility_from_legacy(run)
    args = (
        c.identity_from_legacy(run),
        c.changes_from_legacy(run),
        c.dependency_input_from_legacy(run),
        claims,
        rc.parse_failures_from_legacy(run),
    )
    result = rc.calculate_risk(*args)
    value, source = expected
    assert run[source] and result.factors.compatibility == value
    assert result.factors.dependency == run["risk"]["dependency"]
    legacy = rc.calculate_risk(*args, rules=rc.LEGACY_COMPATIBILITY_90)
    assert legacy.factors.compatibility == run["risk"]["compatibility"] == 90
    print(repository, result.factors.model_dump(), result.score, run["risk"])
