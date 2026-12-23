"""The public view of a workflow result.

The allowlist is the security boundary. Every field is copied by name from
validated, structured data, and every message is fixed wording chosen here.
Upstream free text (graph limitations, calculator reasons, error details), source
snippets, model prose, rejected material, call records and usage have no field to
go into.

Serve this object. Never serialize a ``WorkflowResult`` into a response.
"""

import re
from collections.abc import Sequence
from typing import Literal

from backend.ai import risk_calculator as rc
from backend.ai.contracts import (
    CommitSha,
    Contract,
    ImpactClass,
    ParseFailureKind,
    RiskLevel,
    Stage,
    Support,
    TestKind,
    WorkflowStatus,
)
from backend.ai.legacy_input import NOTICE_MESSAGES, Notice
from backend.ai.risk_agent import Origin
from backend.ai.workflow import WorkflowResult

SCHEMA_VERSION = "1"

_STAGE_MESSAGES = {
    Stage.INPUT: "The analysis inputs were incomplete or inconsistent.",
    Stage.CODE: "AI code analysis was unavailable.",
    Stage.DEPENDENCY: "AI dependency analysis was unavailable.",
    Stage.EVIDENCE: "Some results could not be verified and were left out.",
    Stage.RISK_CALCULATION: "The risk score could not be calculated.",
    Stage.RISK_ASSESSMENT: "AI assistance with recommendations was unavailable.",
    Stage.FINAL: "Part of the report failed its final check and was withheld.",
}
_STATIC = "Impacts come from static analysis; no code or tests were run."
_HEURISTIC = "The risk score is a priority heuristic, not a probability of failure."
_MISMATCH = (
    "Some evidence failed validation. Components may be missing from the findings "
    "while the score still counts them."
)
_UNVERIFIED = "Some evidence failed validation. Components may be missing."
_NO_TESTS = "No test result is known."
_WITHHELD = "{} AI suggestion(s) could not be verified and are not shown."
_UNCHECKED = "A removed-field record could not be verified and is not shown."
_NOTHING = "No impact was verified. This does not show the change is safe."


_NO_SEVERITY = "No approved rule assigns a severity to a single finding."
_CAVEAT = "Static reachability only; no runtime failure was shown."
_READ_UNSURE = (
    "The key is read on this line, but that the value comes from the provider, and "
    "that anything fails at runtime, were not verified."
)
_REMOVAL_UNSURE = (
    "The key is no longer returned. No consumer read of it was verified, so no "
    "break is claimed."
)
_UNRECHECKED = "Some calculation evidence is a file and line that was not re-checked."
# Why a factor is unknown: our own wording, matched on how each reason begins.
_PARSE_GAP = "A parsing gap could affect the changed or affected files."
_REASONS = (
    ("Dependency analysis unavailable", "No dependency analysis is available."),
    ("Changed files outside dependency analysis", "Some changed files are outside the dependency analysis."),
    ("Affected components without graph evidence", "Some affected components have no graph evidence."),
    ("Traversal cutoff reached", "The dependency traversal reached its depth limit."),
    ("More affected components than", "The affected and eligible component counts are inconsistent."),
    ("This policy requires complete parsing", "This scoring policy requires complete parsing."),
    ("No deterministic contract evidence", "There is no deterministic compatibility evidence."),
    ("Compatibility unknown for", "Compatibility is unknown for some components."),
    ("This policy has no score", "This scoring policy has no score for this compatibility result."),
    ("Compatibility is not demonstrated", "Compatibility is not demonstrated for every change."),
    ("No impacted component is eligible", "No impacted component is eligible for test mapping."),
    ("Test discovery is incomplete", "Test discovery is incomplete."),
    ("No tests were discovered", "No tests were discovered."),
    ("Test coverage information is incomplete", "Test coverage information is incomplete."),
    ("No coverage information for", "Coverage information is missing for some components."),
    ("Parsing was incomplete", _PARSE_GAP),
    *((f"{kind.value} in ", _PARSE_GAP) for kind in ParseFailureKind),
)
_UNCLASSIFIED = "The reason is not available in the public report."
# The Risk Assessment Agent questions that are passed on, reworded here.
_EXCLUDED = re.compile(r"(\d+) (?:rejected|unresolved) finding\(s\) are excluded\.")
_UNCONFIRMED_CLAIM = (
    "A supplied field-removal claim could not be confirmed and is left out."
)

Factor = Literal["dependency", "compatibility", "testing_gap"]


class PublicFactors(Contract):
    dependency: float | None
    compatibility: float | None
    testing_gap: float | None


class PublicUnknown(Contract):
    factor: Factor
    reason: str


class PublicRisk(Contract):
    score: float | None  # None is unknown, never zero
    level: RiskLevel
    rules_version: str
    factors: PublicFactors
    unknown_factors: tuple[Factor, ...]
    # Added without a version change; all optional for older consumers.
    contributions: PublicFactors | None = None  # weight times factor
    weights: PublicFactors | None = None
    formula: str | None = None
    basis: tuple[str, ...] = ()  # how each known factor is defined
    unknown_reasons: tuple[PublicUnknown, ...] = ()
    evidence_ids: tuple[str, ...] = ()  # cited by the calculator and verified


class PublicFinding(Contract):
    component_id: str
    impact: ImpactClass
    support: Support
    path: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    reason: str | None = None
    severity: RiskLevel = RiskLevel.UNKNOWN
    severity_reason: str | None = _NO_SEVERITY
    observation: Literal["changed_in_diff", "predicted_not_observed"] | None = None


class PublicMechanism(Contract):
    """Why a consumer might be affected. Never a confirmed or observed failure."""

    kind: Literal["field_read", "field_removal"]
    status: Literal["conditional", "removal_only"]
    changed_path: str  # the file whose function stopped returning the field
    function: str
    field: str
    consumer_path: str | None
    consumer_line: int | None
    line_source: str | None
    evidence_ids: tuple[str, ...]
    observed_at_runtime: Literal[False] = False
    uncertainty: str


class PublicCaveat(Contract):
    component_id: str
    text: str


class PublicEvidence(Contract):
    """A pointer to a line. It never carries the line's text."""

    evidence_id: str | None
    path: str
    line: int
    commit_side: Literal["base", "target"]
    provenance: str


class PublicRecommendation(Contract):
    text: str
    origin: Origin


class PublicTest(Contract):
    kind: TestKind
    name: str
    test_file: str | None
    origin: Origin


class PublicReport(Contract):
    schema_version: str = SCHEMA_VERSION
    analysis_id: str
    repository_id: str
    base_commit: CommitSha
    target_commit: CommitSha
    status: WorkflowStatus
    summary: str | None
    risk: PublicRisk | None
    findings: tuple[PublicFinding, ...]
    impacts: tuple[str, ...]
    recommendations: tuple[PublicRecommendation, ...]
    tests: tuple[PublicTest, ...]
    observed_test_results: tuple[str, ...]
    evidence: tuple[PublicEvidence, ...]
    limitations: tuple[str, ...]
    messages: tuple[str, ...]  # why the report is partial or failed
    mechanisms: tuple[PublicMechanism, ...] = ()
    caveats: tuple[PublicCaveat, ...] = ()
    open_questions: tuple[str, ...] = ()


def _unknowns(risk) -> list[PublicUnknown]:
    found = []
    for line in risk.unknown_reasons:
        factor, _, why = line.partition(": ")
        if factor not in PublicFactors.model_fields:
            continue
        said = next((s for start, s in _REASONS if why.startswith(start)), _UNCLASSIFIED)
        found.append(PublicUnknown(factor=factor, reason=said))
    return list(dict.fromkeys(found))


def _explanation(risk) -> dict:
    """Weights and definitions are stated only for the rules that are known."""
    found = dict(
        contributions=PublicFactors(**risk.contributions.model_dump()),
        unknown_reasons=_unknowns(risk),
        evidence_ids=risk.evidence_ids,
    )
    rules = rc.V1
    if risk.rules_version != rules.version:
        return found
    weights = PublicFactors(
        dependency=rules.dependency_weight,
        compatibility=rules.compatibility_weight,
        testing_gap=rules.testing_weight,
    )
    definitions = dict(
        dependency=(
            "Dependency: share of eligible components affected; a direct dependent "
            f"counts {rules.direct_weight:g}, an indirect one {rules.indirect_weight:g}."
        ),
        compatibility=(
            f"Compatibility: {rules.incompatible:g} for a confirmed static "
            f"incompatibility, {rules.conditional:g} for a conditional one, "
            f"{rules.compatible:g} when compatibility is demonstrated."
        ),
        testing_gap=(
            "Testing gap: share of impacted components with no discovered test "
            "mapped to them. A mapped test is not proof of coverage."
        ),
    )
    return dict(
        found,
        weights=weights,
        formula=(
            f"R = {rules.dependency_weight:.2f}*D + {rules.compatibility_weight:.2f}*C"
            f" + {rules.testing_weight:.2f}*T"
        ),
        basis=[
            text
            for name, text in definitions.items()
            if getattr(risk.factors, name) is not None
        ],
    )


def _finding_reason(finding) -> str:
    """Written from the checked path, not copied from upstream text."""
    if finding.impact == ImpactClass.CHANGED:
        return f"{finding.component_id} was changed."
    chain = " -> ".join(finding.path)
    return f"Possible impact through the static dependency path {chain}."


def _safe_questions(asked) -> list[str]:
    said, excluded = [], 0
    for question in asked:
        if match := _EXCLUDED.fullmatch(question):
            excluded += int(match[1])
        elif question == _UNCONFIRMED_CLAIM:
            said.append(question)
    if excluded:
        said.append(f"{excluded} finding(s) could not be verified and are excluded.")
    return said


def public_report(
    result: WorkflowResult, notices: Sequence[Notice] = ()
) -> PublicReport:
    report = result.report
    identity, risk, assessment = report.identity, report.risk, report.assessment

    public_risk = None
    if risk:
        factors = risk.factors.model_dump()
        public_risk = PublicRisk(
            score=risk.score,
            level=risk.level,
            rules_version=risk.rules_version,
            factors=PublicFactors(**factors),
            unknown_factors=[k for k, v in factors.items() if v is None],
            **_explanation(risk),
        )

    limitations = [_STATIC, _HEURISTIC]
    limitations += [NOTICE_MESSAGES[n] for n in notices]
    if result.rejected_evidence:
        scored = risk is not None and risk.score is not None
        limitations.append(_MISMATCH if scored else _UNVERIFIED)
    by_agent = [
        r for r in result.rejected_field_claims if r.source.endswith("_agent")
    ]
    withheld = len(result.rejected_claims) + len(by_agent)
    if withheld:  # a count only; the claims themselves have nowhere to go
        limitations.append(_WITHHELD.format(withheld))
    if len(by_agent) < len(result.rejected_field_claims):
        limitations.append(_UNCHECKED)
    if not result.observed_test_results:
        limitations.append(_NO_TESTS)
    if not report.findings and report.status != WorkflowStatus.FAILED:
        limitations.append(_NOTHING)

    recommendations, tests = (), ()
    if assessment:
        recommendations = [
            PublicRecommendation(text=text, origin=origin)
            for text, origin in zip(
                assessment.preventive_actions, result.action_origins, strict=True
            )
        ]
        tests = [
            PublicTest(
                kind=t.kind, name=t.name, test_file=t.test_file, origin=origin
            )
            for t, origin in zip(
                assessment.recommended_tests, result.test_origins, strict=True
            )
        ]

    published = {f.component_id for f in report.findings}
    mechanisms = [
        PublicMechanism(
            kind=m.kind,
            status="conditional" if m.kind == "field_read" else "removal_only",
            changed_path=m.provider_path,
            function=m.function,
            field=m.field,
            consumer_path=m.consumer_path,
            consumer_line=m.consumer_line,
            line_source=m.line_source,
            evidence_ids=(m.evidence_id,),
            uncertainty=_READ_UNSURE if m.kind == "field_read" else _REMOVAL_UNSURE,
        )
        for m in result.mechanisms
    ]
    caveats, questions = [], []
    if assessment:
        caveats = [
            PublicCaveat(component_id=item.component_id, text=item.caveat)
            for item in assessment.caveats
            if item.caveat == _CAVEAT and item.component_id in published
        ]
        questions = _safe_questions(assessment.unresolved_questions)
    if public_risk:
        questions += [
            f"Unknown {u.factor.replace('_', ' ')}: {u.reason}"
            for u in public_risk.unknown_reasons
        ]
        if risk.evidence_locations:
            questions.append(_UNRECHECKED)

    return PublicReport(
        analysis_id=identity.analysis_id,
        repository_id=identity.repository_id,
        base_commit=identity.base_commit,
        target_commit=identity.target_commit,
        status=report.status,
        summary=assessment.summary if assessment else None,
        risk=public_risk,
        findings=[
            PublicFinding(
                component_id=f.component_id,
                impact=f.impact,
                support=f.support,
                path=f.path,
                evidence_ids=f.evidence_ids,
                reason=_finding_reason(f),
                observation=(
                    "changed_in_diff"
                    if f.impact == ImpactClass.CHANGED
                    else "predicted_not_observed"
                ),
            )
            for f in report.findings
        ],
        impacts=result.impacts,
        recommendations=recommendations,
        tests=tests,
        observed_test_results=result.observed_test_results,
        evidence=[
            PublicEvidence(
                evidence_id=n.evidence_id,
                path=n.path,
                line=n.line,
                commit_side=n.commit_side,
                provenance=n.provenance,
            )
            for n in result.evidence_notes
        ],
        limitations=list(dict.fromkeys(limitations)),
        messages=list(dict.fromkeys(_STAGE_MESSAGES[e.stage] for e in report.errors)),
        mechanisms=mechanisms,
        caveats=caveats,
        open_questions=list(dict.fromkeys(questions)),
    )
