"""Deterministic risk score: R = 0.40*D + 0.35*C + 0.25*T.

The score is a heuristic for prioritising review, not a failure probability.
Everything here is a pure function of its arguments: no I/O and no model calls.
None means unknown and is never replaced by zero.
"""

import re
from pathlib import PurePosixPath
from typing import Any

from pydantic import model_validator

from backend.ai.contracts import (
    AnalysisIdentity,
    ChangedFile,
    CompatClass,
    CompatibilityAssessment,
    Contract,
    DependencyInput,
    ParseFailure,
    ParseFailureKind,
    Percent,
    RiskContributions,
    RiskFactors,
    RiskLevel,
    RiskResult,
    SourceLocation,
    TestCoverage,
    Text,
)


class RiskRules(Contract):
    version: Text = "v1"
    dependency_weight: float = 0.40
    compatibility_weight: float = 0.35
    testing_weight: float = 0.25
    direct_weight: float = 1.0
    indirect_weight: float = 0.5
    incompatible: Percent = 100
    conditional: Percent = 60
    compatible: Percent | None = 0
    complete_parse_for_compatibility: bool = False
    medium_from: Percent = 40
    high_from: Percent = 70
    traversal_cutoff: int = 8  # backend.graph stops walking at this depth

    @model_validator(mode="after")
    def changed_values_need_a_new_version(self):
        total = self.dependency_weight + self.compatibility_weight
        if abs(total + self.testing_weight - 1) > 1e-9:
            raise ValueError("Factor weights must sum to 1")
        if not self.medium_from < self.high_from:
            raise ValueError("medium_from must be below high_from")
        values = self.model_dump(exclude={"version"})
        for name, fields in _RESERVED.items():
            if self.version == name and any(
                values[k] != fields.get(k, type(self).model_fields[k].default)
                for k in values
            ):
                raise ValueError(f"Changed values cannot keep the version {name!r}")
        return self


_LEGACY = dict(
    incompatible=90,
    conditional=90,
    compatible=None,
    complete_parse_for_compatibility=True,
)
_RESERVED = {"v1": {}, "legacy-compat-90": _LEGACY}

V1 = RiskRules()
# Reproduces the compatibility factor of backend.agents (90 or unknown).
# D and T still follow the rules below.
LEGACY_COMPATIBILITY_90 = RiskRules(version="legacy-compat-90", **_LEGACY)


def combine(
    d: float | None, c: float | None, t: float | None, rules: RiskRules = V1
) -> RiskResult:
    """Weighted score of three known-or-unknown factors."""
    factors = RiskFactors(dependency=d, compatibility=c, testing_gap=t)
    weights = dict(
        dependency=rules.dependency_weight,
        compatibility=rules.compatibility_weight,
        testing_gap=rules.testing_weight,
    )
    values = factors.model_dump()
    score, level = None, RiskLevel.UNKNOWN
    if None not in values.values():
        # Same expression and rounding as backend.agents.score.
        score = round(sum(weights[k] * values[k] for k in weights), 2)
        level = (
            RiskLevel.HIGH
            if score >= rules.high_from
            else RiskLevel.MEDIUM if score >= rules.medium_from else RiskLevel.LOW
        )
    return RiskResult(
        factors=factors,
        score=score,
        level=level,
        contributions=RiskContributions(
            **{
                k: None if v is None else round(weights[k] * v, 4)
                for k, v in values.items()
            }
        ),
        unknown_reasons=[f"{k}: not provided" for k, v in values.items() if v is None],
        rules_version=rules.version,
    )


# --- Parse-failure materiality -----------------------------------------------

_DOCUMENTATION = (".md", ".rst", ".png", ".jpg", ".jpeg", ".gif")
_SCRIPT_OPAQUE = r"""\b(require|import)\s*\(\s*[^'"\s)]|\b(require|import)\s*\(\s*['"][^'"]*['"]\s*\+"""
_OPAQUE = r"https?://|\bfetch\s*\(|\baxios\b|\bimportlib\b|__import__|\beval\s*\(|\bexec\s*\("
_LIMITED_TO_ONE_FILE = (
    ParseFailureKind.SYNTAX,
    ParseFailureKind.PARTIAL,
    ParseFailureKind.UNRESOLVED_IMPORT,
    ParseFailureKind.UNRESOLVED_ROUTE,
)


def assess_parse_failure(
    failure: ParseFailure, relevant: set[str]
) -> tuple[bool, str]:
    """Return (material, why) for the changed and affected files in ``relevant``.

    A file is unrelated only when its text could not refer to any relevant file.
    This is lexical evidence, not proof; anything uncertain counts as material.
    """
    label = f"{failure.kind.value} in {failure.path or 'unspecified files'}"
    if failure.kind not in _LIMITED_TO_ONE_FILE or not failure.path:
        return True, f"{label}: affected files cannot be bounded"
    if failure.path in relevant:
        return True, f"{label}: the file is on an analyzed dependency path"
    if not relevant:
        return False, f"{label}: no indexed file changed"
    if not failure.sources:
        return True, f"{label}: source unavailable, relevance cannot be ruled out"
    names = set()
    for item in relevant:
        path = PurePosixPath(item)
        name = path.name.split(".")[0]
        if name in ("__init__", "index"):
            folder = path.parent.as_posix()
            if folder == "." or failure.path.startswith(folder + "/"):
                return True, f"{label}: may import the package {item} relatively"
            name = path.parent.name
        names.add(name)
    script = not failure.path.endswith(".py")
    for source in failure.sources:
        if re.search(_OPAQUE, source) or (
            script and re.search(_SCRIPT_OPAQUE, source)
        ):
            return True, f"{label}: has HTTP or dynamic loading that cannot be traced"
        for name in sorted(names):
            if re.search(rf"(?i)(?<!\w){re.escape(name)}(?!\w)", source):
                return True, f"{label}: mentions {name!r}"
    return False, (
        f"{label}: its text names none of {sorted(names)} and has no HTTP or "
        "dynamic loading"
    )


def _discovery_gaps(
    dependencies: DependencyInput,
    failures: tuple[ParseFailure, ...],
    relevant: set[str],
) -> tuple[list[str], list[str]]:
    material, unrelated = [], []
    if not dependencies.parse_complete and not failures:
        material.append("Parsing was incomplete and the affected files are unknown")
    for failure in failures:
        is_material, why = assess_parse_failure(failure, relevant)
        (material if is_material else unrelated).append(why)
    return sorted(material), sorted(unrelated)


# --- Factors -----------------------------------------------------------------


def _affected(dependencies: DependencyInput) -> dict[str, Any]:
    """Unchanged components once each, at their shortest depth."""
    found = {}
    for item in sorted(dependencies.candidates, key=lambda c: (c.depth, c.commit)):
        if item.depth and item.component_id not in dependencies.changed:
            found.setdefault(item.component_id, item)
    return found


def _dependency(
    dependencies: DependencyInput, gaps: list[str], unindexed: list[str], rules: RiskRules
) -> tuple[float | None, list[str], list[str]]:
    """Return (D, unknown reasons, evidence IDs)."""
    affected = _affected(dependencies)
    reasons = list(gaps)
    if unindexed:
        reasons.append(f"Changed files outside dependency analysis: {unindexed}")
    missing = sorted(k for k, v in affected.items() if not v.evidence_ids)
    if missing:
        reasons.append(f"Affected components without graph evidence: {missing}")
    if any(c.depth >= rules.traversal_cutoff for c in dependencies.candidates):
        reasons.append("Traversal cutoff reached; deeper dependents may be omitted")
    if len(affected) > dependencies.eligible:
        reasons.append("More affected components than the eligible population")
    if reasons:
        return None, reasons, []
    weighted = sum(
        rules.direct_weight if c.depth == 1 else rules.indirect_weight
        for c in affected.values()
    )
    value = round(100 * min(1, weighted / max(1, dependencies.eligible)), 2)
    cited = [e for c in affected.values() for e in c.evidence_ids]
    return value, [], cited


def _compatibility(
    assessments: tuple[CompatibilityAssessment, ...],
    dependencies: DependencyInput,
    gaps: list[str],
    unindexed: list[str],
    rules: RiskRules,
) -> tuple[float | None, list[str], list[CompatibilityAssessment], list[str]]:
    """Return (C, unknown reasons, deciding assessments, warnings)."""
    if rules.complete_parse_for_compatibility and not dependencies.parse_complete:
        return None, ["This policy requires complete parsing"], [], []
    if not assessments:
        reason = "No deterministic contract evidence; no warning is not compatibility"
        return None, [reason], [], []
    by_class = {
        k: [a for a in assessments if a.classification == k] for k in CompatClass
    }
    incompatible = by_class[CompatClass.INCOMPATIBLE]
    conditional = by_class[CompatClass.CONDITIONAL]
    uncovered = sorted(
        set(dependencies.changed)
        - {
            a.component_id
            for a in assessments
            if a.classification != CompatClass.UNKNOWN
        }
    )
    warnings = (
        [f"No compatibility evidence for: {uncovered}"] if uncovered else []
    )
    if incompatible:  # the highest class, so nothing unknown can raise it
        return rules.incompatible, [], incompatible, warnings
    if by_class[CompatClass.UNKNOWN]:
        names = sorted(a.component_id for a in by_class[CompatClass.UNKNOWN])
        return None, [f"Compatibility unknown for: {names}"], [], warnings
    if conditional:
        return rules.conditional, [], conditional, warnings
    if rules.compatible is None:
        return None, ["This policy has no score for compatibility"], [], warnings
    if uncovered or unindexed or gaps:
        reason = "Compatibility is not demonstrated for every change"
        return None, [reason], [], warnings
    return rules.compatible, [], by_class[CompatClass.COMPATIBLE], warnings


def coverage_from_graph(
    dependencies: DependencyInput, components: set[str], target_commit: str
) -> TestCoverage:
    """Map tests to components through target-commit import edges."""
    consumers: dict[str, set[str]] = {}
    for edge in dependencies.edges:
        if edge.commit == target_commit and edge.kind.endswith("import"):
            consumers.setdefault(edge.provider, set()).add(edge.consumer)
    mapped = []
    for component in sorted(components):
        seen, queue = {component}, [component]
        while queue:
            for nxt in consumers.get(queue.pop(), set()) - seen:
                seen.add(nxt)
                queue.append(nxt)
        mapped.append(
            dict(
                component_id=component,
                test_files=sorted(seen & set(dependencies.linked_tests)),
            )
        )
    return TestCoverage(complete=True, components=mapped)


def _testing_gap(
    changes: tuple[ChangedFile, ...],
    dependencies: DependencyInput,
    coverage: TestCoverage | None,
    gaps: list[str],
    target_commit: str,
) -> tuple[float | None, list[str], list[str]]:
    """Return (T, unknown reasons, warnings)."""
    gone = {c.old_path for c in changes if c.status in ("D", "R")}
    impacted = (set(dependencies.changed) | set(_affected(dependencies))) - set(
        dependencies.linked_tests
    )
    warnings = (
        [f"Removed paths left out of the testing gap: {sorted(impacted & gone)}"]
        if impacted & gone
        else []
    )
    impacted -= gone
    if not impacted:
        return None, ["No impacted component is eligible for test mapping"], warnings
    if coverage is None:
        if gaps:
            return None, ["Test discovery is incomplete: " + "; ".join(gaps)], warnings
        if not dependencies.test_count:
            return None, ["No tests were discovered to map"], warnings
        coverage = coverage_from_graph(dependencies, impacted, target_commit)
    if not coverage.complete:
        return None, ["Test coverage information is incomplete"], warnings
    mapped = {c.component_id: c.test_files for c in coverage.components}
    unassessed = sorted(impacted - set(mapped))
    if unassessed:
        return None, [f"No coverage information for: {unassessed}"], warnings
    uncovered = sorted(k for k in impacted if not mapped[k])
    if uncovered:
        warnings.append(f"No discovered test maps to: {uncovered}")
    return round(100 * len(uncovered) / len(impacted), 2), [], warnings


# --- Entry point -------------------------------------------------------------


def calculate_risk(
    identity: AnalysisIdentity,
    changes: tuple[ChangedFile, ...],
    dependencies: DependencyInput | None,
    compatibility: tuple[CompatibilityAssessment, ...] = (),
    parse_failures: tuple[ParseFailure, ...] = (),
    coverage: TestCoverage | None = None,
    rules: RiskRules = V1,
) -> RiskResult:
    """Score one analysis. ``dependencies=None`` means no snapshot was analyzed."""
    if not changes:
        if dependencies and (dependencies.changed or dependencies.candidates):
            raise ValueError("An empty diff cannot have changed or affected files")
        return _finish(
            combine(0, 0, 0, rules), warnings=["Empty diff: nothing changed"]
        )
    if dependencies is None:
        reason = "Dependency analysis unavailable"
        return _finish(
            combine(None, None, None, rules),
            reasons={k: [reason] for k in RiskFactors.model_fields},
        )

    evidence = {e.id for e in dependencies.evidence}
    unknown_ids = sorted(
        {e for a in compatibility for e in a.evidence_ids} - evidence
    )
    if unknown_ids:
        raise ValueError(f"Unknown evidence IDs: {unknown_ids}")

    indexed = set(dependencies.changed)
    unindexed = sorted(
        path
        for c in changes
        for path in {c.old_path, c.new_path} - {None}
        if path not in indexed and not path.lower().endswith(_DOCUMENTATION)
    )
    relevant = indexed | set(_affected(dependencies))
    gaps, unrelated = _discovery_gaps(dependencies, parse_failures, relevant)

    d, d_reasons, cited = _dependency(dependencies, gaps, unindexed, rules)
    c, c_reasons, deciding, c_warnings = _compatibility(
        compatibility, dependencies, gaps, unindexed, rules
    )
    t, t_reasons, t_warnings = _testing_gap(
        changes, dependencies, coverage, gaps, identity.target_commit
    )

    cited += [e for a in deciding for e in a.evidence_ids]
    locations = {(p.path, p.line) for a in deciding for p in a.locations}
    warnings = c_warnings + t_warnings
    warnings += [f"Material discovery gap, {g}" for g in gaps]
    warnings += [f"Unrelated discovery gap, {u}" for u in unrelated]
    if locations:
        warnings.append("Some evidence is a file and line without a registry ID")
    limitations = list(dependencies.limitations) + [
        "Heuristic priority score, not a probability of failure",
        "Static evidence only; no code or tests were run",
        "A mapped test does not show that it covers the change",
    ]
    if unrelated:
        limitations.append(
            "Unrelated files were judged from their text; path aliases can hide a link"
        )
    return _finish(
        combine(d, c, t, rules),
        reasons=dict(dependency=d_reasons, compatibility=c_reasons, testing_gap=t_reasons),
        evidence_ids=sorted(set(cited), key=lambda e: int(e[1:])),
        locations=[SourceLocation(path=p, line=n) for p, n in sorted(locations)],
        limitations=limitations,
        warnings=warnings,
    )


def _finish(
    result: RiskResult,
    reasons: dict[str, list[str]] | None = None,
    evidence_ids=(),
    locations=(),
    limitations=(),
    warnings=(),
) -> RiskResult:
    data = result.model_dump()
    if reasons is not None:
        data["unknown_reasons"] = [
            f"{factor}: {why}" for factor, items in reasons.items() for why in items
        ]
    data.update(
        evidence_ids=evidence_ids,
        evidence_locations=locations,
        limitations=limitations,
        warnings=warnings,
    )
    return RiskResult.model_validate(data)


# --- Adapters for today's report ---------------------------------------------

_END_OF_WARNINGS = "File-level candidates only."
_WARNINGS = (
    (r"Unable to parse (?P<path>.+)", ParseFailureKind.SYNTAX),
    (r"Partial JavaScript/TypeScript parse in (?P<path>.+)", ParseFailureKind.PARTIAL),
    (r"Unresolved local import in (?P<path>.+?): .*", ParseFailureKind.UNRESOLVED_IMPORT),
    (r"Unresolved HTTP route in (?P<path>.+)", ParseFailureKind.UNRESOLVED_ROUTE),
    (r"Cannot read path aliases in (?P<path>.+)", ParseFailureKind.ALIAS_CONFIG),
    (r"Some JS/TS files skipped.*", ParseFailureKind.SKIPPED_FILES),
)


def parse_failures_from_legacy(
    report: dict[str, Any], sources: dict[str, list[str]] | None = None
) -> tuple[ParseFailure, ...]:
    """Read the graph warnings, which precede its fixed note in ``limitations``.

    ``sources`` maps a path to its text at every analyzed commit that has it.
    """
    if report["parse_complete"]:
        return ()
    notes = report["limitations"]
    end = next(
        (i for i, n in enumerate(notes) if n.startswith(_END_OF_WARNINGS)), None
    )
    if not end:
        return (ParseFailure(kind=ParseFailureKind.UNKNOWN),)
    failures = []
    for note in notes[:end]:
        kind, path = ParseFailureKind.UNKNOWN, None
        for pattern, candidate in _WARNINGS:
            match = re.fullmatch(pattern, note)
            if match:
                kind, path = candidate, match.groupdict().get("path")
                break
        failures.append(
            ParseFailure(kind=kind, path=path, sources=(sources or {}).get(path, ()))
        )
    return tuple(failures)


def compatibility_from_legacy(
    report: dict[str, Any],
) -> tuple[CompatibilityAssessment, ...]:
    """Classify detected warnings. Confirmed means a caller still uses what left."""
    found = []
    for item in report["contracts"]:
        lost = {
            issue.removeprefix("Response field missing: ")
            for issue in item["issues"]
            if issue.startswith("Response field missing: ")
        }
        removed = "Route removed" in item["issues"]
        callers = [
            chain["hops"][0]
            for chain in report["cascades"]
            if chain["path"][0] == item["endpoint"]
            and (removed or lost & set(chain["hops"][0]["reads"]))
        ]
        places = [(item["file"], item["line"])]
        places += [(h["file"], h["line"]) for h in callers]
        found.append(
            CompatibilityAssessment(
                component_id=item["file"],
                classification=(
                    CompatClass.INCOMPATIBLE if callers else CompatClass.CONDITIONAL
                ),
                basis=f"{item['endpoint']}: {'; '.join(item['issues'])}",
                locations=[dict(path=p, line=n) for p, n in sorted(set(places))],
            )
        )
    for item in report["removed_fields"]:
        found.append(
            CompatibilityAssessment(
                component_id=item["file"],
                classification=CompatClass.CONDITIONAL,
                basis=f"{item['function']} no longer returns {item['field']!r}",
                evidence_ids=[item["ref"]],
            )
        )
    return tuple(found)
