"""Internal contracts for the AI workflow.

These are not the public API schema. The ``*_from_legacy`` helpers map the
report dict and model outputs that exist today; they never call a model, score
risk or judge evidence.

Identifiers: components are repository-relative file paths (or endpoint names),
evidence IDs are ``E<n>`` as emitted by ``backend.graph`` and are only unique
within one analysis. Graph edges point provider -> consumer.
"""

from enum import StrEnum
from typing import Annotated, Any, TypeVar

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _repository_path(value: str) -> str:
    parts = value.split("/")
    if value.startswith("/") or "\\" in value or ".." in parts or ":" in parts[0]:
        raise ValueError("Path must be repository-relative")
    return value


Text = Annotated[str, Field(min_length=1)]
RepoPath = Annotated[str, Field(min_length=1), AfterValidator(_repository_path)]
CommitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
EvidenceId = Annotated[str, Field(pattern=r"^E[1-9][0-9]*$")]
# Strict: "50" and True are rejected. None means unknown, never zero.
Percent = Annotated[float, Field(strict=True, ge=0, le=100, allow_inf_nan=False)]
Count = Annotated[int, Field(strict=True, ge=0)]


class Support(StrEnum):
    SUPPORTED = "supported"
    CONDITIONAL = "conditional"
    UNRESOLVED = "unresolved"


class Compatibility(StrEnum):
    POSSIBLE = "possible"
    COMPATIBLE = "compatible"
    UNKNOWN = "unknown"


class ImpactClass(StrEnum):
    CHANGED = "changed"
    DIRECT = "direct"
    INDIRECT = "indirect"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    UNKNOWN = "unknown"


class WorkflowStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class Stage(StrEnum):
    INPUT = "validate_input"
    CODE = "code_analysis"
    DEPENDENCY = "dependency_analysis"
    EVIDENCE = "evidence_validation"
    RISK_CALCULATION = "risk_calculation"
    RISK_ASSESSMENT = "risk_assessment"
    FINAL = "final_validation"


class StageStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class ErrorKind(StrEnum):
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    AUTH = "auth"
    BAD_REQUEST = "bad_request"
    CONTEXT_TOO_LARGE = "context_too_large"
    INPUT_REJECTED = "input_rejected"
    MALFORMED_RESPONSE = "malformed_response"
    MISSING_EVIDENCE = "missing_evidence"
    BUDGET_EXHAUSTED = "budget_exhausted"
    INTERNAL = "internal"


# --- Identity and inputs -----------------------------------------------------


class AnalysisIdentity(Contract):
    analysis_id: Text
    repository_id: Text
    base_commit: CommitSha  # resolved hashes, not refs such as "main"
    target_commit: CommitSha


class ChangedFile(Contract):
    status: Text
    old_path: RepoPath | None
    new_path: RepoPath | None

    @model_validator(mode="after")
    def has_a_path(self):
        if not (self.old_path or self.new_path):
            raise ValueError("A change needs an old or new path")
        return self


class EvidenceRef(Contract):
    id: EvidenceId
    commit: CommitSha
    path: RepoPath
    start_line: Annotated[int, Field(strict=True, ge=1)]
    end_line: Annotated[int, Field(strict=True, ge=1)]
    kind: Text = "unknown"
    snippet: Annotated[str, Field(max_length=240)] = ""

    @model_validator(mode="after")
    def ordered_lines(self):
        if self.end_line < self.start_line:
            raise ValueError("end_line precedes start_line")
        return self


class ImpactCandidate(Contract):
    component_id: Text
    depth: Count
    path: tuple[Text, ...]
    evidence_ids: tuple[EvidenceId, ...]
    commit: CommitSha


class DependencyEdge(Contract):
    provider: Text
    consumer: Text
    kind: Text
    evidence_id: EvidenceId
    commit: CommitSha


class DependencyInput(Contract):
    """What the graph owner hands to the AI workflow."""

    changed: tuple[RepoPath, ...]
    candidates: tuple[ImpactCandidate, ...]
    edges: tuple[DependencyEdge, ...]
    evidence: tuple[EvidenceRef, ...]
    eligible: Count
    parse_complete: bool
    linked_tests: tuple[RepoPath, ...]
    test_count: Count
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def references_exist(self):
        ids = _unique_evidence_ids(self.evidence)
        cited = [e for c in self.candidates for e in c.evidence_ids]
        cited += [e.evidence_id for e in self.edges]
        _require_known(cited, ids)
        return self


# --- Agent outputs -----------------------------------------------------------


class CodeFinding(Contract):
    component_id: Text
    description: Text
    support: Support = Support.UNRESOLVED
    evidence_ids: tuple[EvidenceId, ...] = ()

    @model_validator(mode="after")
    def claims_need_evidence(self):
        return _need_evidence(self)


# Names from source that may be published, so they are bounded to a plain shape.
FunctionName = Annotated[str, Field(pattern=r"^[A-Za-z_]\w{0,63}$")]
FieldName = Annotated[str, Field(pattern=r"^[\w.\-]{1,64}$")]
MAX_AGENT_CLAIMS = 10


class FieldRemovalClaim(Contract):
    """``function`` no longer returns ``field``. A claim until the source says so."""

    provider_path: RepoPath
    function: FunctionName
    field: FieldName
    removal_evidence_id: EvidenceId  # base-commit line that still has the key


class FieldUseClaim(FieldRemovalClaim):
    """A direct dependent still reads the removed key on the given target line."""

    consumer_path: RepoPath
    consumer_line: Annotated[int, Field(strict=True, ge=1)]


class CodeAnalysisResult(Contract):
    summary: Text
    compatibility: Compatibility
    findings: tuple[CodeFinding, ...] = ()
    # Provisional: proposed by Member 1B, not yet approved by Member 1A.
    removed_fields: tuple[FieldRemovalClaim, ...] = Field(
        default=(), max_length=MAX_AGENT_CLAIMS
    )


class DependencyFinding(Contract):
    component_id: Text
    reason: Text
    support: Support = Support.UNRESOLVED  # unvalidated model claims stay unresolved
    impact: ImpactClass | None = None
    evidence_ids: tuple[EvidenceId, ...] = ()
    path: tuple[Text, ...] = ()  # claimed impact path, changed file first

    @model_validator(mode="after")
    def claims_need_evidence(self):
        return _need_evidence(self)


class DependencyAnalysisResult(Contract):
    findings: tuple[DependencyFinding, ...] = ()
    # Provisional: proposed by Member 1B, not yet approved by Member 1A.
    field_uses: tuple[FieldUseClaim, ...] = Field(
        default=(), max_length=MAX_AGENT_CLAIMS
    )


class ValidationIssue(Contract):
    field: Text
    message: Text
    decision: Support | None  # downgraded to; None means the claim was rejected
    evidence_ids: tuple[str, ...] = ()  # str: may record malformed or forged IDs


class TestKind(StrEnum):
    EXISTING = "existing_discovered"
    PROPOSED = "proposed"


class RecommendedTest(Contract):
    kind: TestKind
    name: Text
    test_file: RepoPath | None = None

    @model_validator(mode="after")
    def existing_tests_name_a_file(self):
        if self.kind == TestKind.EXISTING and not self.test_file:
            raise ValueError("An existing test needs its discovered test_file")
        return self


class FindingCaveat(Contract):
    component_id: Text
    caveat: Text


class RiskAssessment(Contract):
    """Risk Assessment Agent output. It has no score field by design."""

    summary: Text
    caveats: tuple[FindingCaveat, ...] = ()
    preventive_actions: tuple[Text, ...] = ()
    recommended_tests: tuple[RecommendedTest, ...] = ()
    unresolved_questions: tuple[Text, ...] = ()


# --- Risk inputs -------------------------------------------------------------


class ParseFailureKind(StrEnum):
    SYNTAX = "syntax"
    PARTIAL = "partial_parse"
    UNRESOLVED_IMPORT = "unresolved_import"
    UNRESOLVED_ROUTE = "unresolved_route"
    ALIAS_CONFIG = "alias_config"
    SKIPPED_FILES = "skipped_files"
    UNKNOWN = "unknown"


class ParseFailure(Contract):
    """A gap in discovery. ``sources`` holds every analyzed version of the file."""

    kind: ParseFailureKind
    path: Text | None = None  # None: the gap is not limited to one known file
    sources: tuple[str, ...] = ()


class CompatClass(StrEnum):
    INCOMPATIBLE = "confirmed_static_incompatibility"
    CONDITIONAL = "conditional_incompatibility"
    COMPATIBLE = "demonstrated_compatible"
    UNKNOWN = "unknown"


class SourceLocation(Contract):
    """An observed file and line that has no evidence-registry ID."""

    path: RepoPath
    line: Annotated[int, Field(strict=True, ge=1)]


class CompatibilityAssessment(Contract):
    """A deterministic finding. Model opinions must not be turned into these."""

    component_id: Text
    classification: CompatClass
    basis: Text
    evidence_ids: tuple[EvidenceId, ...] = ()
    locations: tuple[SourceLocation, ...] = ()

    @model_validator(mode="after")
    def claims_need_a_source(self):
        if self.classification != CompatClass.UNKNOWN and not (
            self.evidence_ids or self.locations
        ):
            raise ValueError("A compatibility claim needs evidence or a location")
        return self


class ComponentTests(Contract):
    component_id: Text
    test_files: tuple[RepoPath, ...]  # empty: assessed and no test maps to it


class TestCoverage(Contract):
    """Mapping from discovery or coverage tooling, never from model output."""

    complete: bool
    components: tuple[ComponentTests, ...] = ()


# --- Deterministic risk ------------------------------------------------------


class RiskFactors(Contract):
    # Required but nullable: a forgotten factor is an error, not "unknown".
    dependency: Percent | None
    compatibility: Percent | None
    testing_gap: Percent | None


class RiskContributions(Contract):
    dependency: Percent | None = None
    compatibility: Percent | None = None
    testing_gap: Percent | None = None


class RiskResult(Contract):
    """Shape of a score. The formula and thresholds belong to the calculator."""

    factors: RiskFactors
    score: Percent | None
    level: RiskLevel
    contributions: RiskContributions = RiskContributions()
    unknown_reasons: tuple[Text, ...] = ()
    rules_version: Text
    evidence_ids: tuple[EvidenceId, ...] = ()
    evidence_locations: tuple[SourceLocation, ...] = ()
    limitations: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @model_validator(mode="after")
    def unknowns_propagate(self):
        factors = self.factors.model_dump()
        unknown = None in factors.values()
        if unknown != (self.score is None):
            raise ValueError("score must be None exactly when a factor is unknown")
        if unknown != (self.level == RiskLevel.UNKNOWN):
            raise ValueError("level must be unknown exactly when a factor is unknown")
        for name, part in self.contributions.model_dump().items():
            if factors[name] is None and part is not None:
                raise ValueError(f"Unknown factor {name} cannot contribute")
        return self


# --- Execution, errors and report --------------------------------------------


class AgentExecution(Contract):
    """One stage run. None means not reported, which differs from zero."""

    stage: Stage
    status: StageStatus
    provider: Text | None = None
    model_id: Text | None = None
    request_attempts: Count | None = None
    fallback_used: bool = False
    input_tokens_estimated: Count | None = None
    input_tokens_reported: Count | None = None
    output_tokens_reported: Count | None = None
    latency_ms: Count | None = None
    rate_limit_reason: Text | None = None


class ApiUsage(Contract):
    request_attempts: Count | None
    input_tokens_reported: Count | None
    output_tokens_reported: Count | None

    @classmethod
    def total(cls, executions: tuple[AgentExecution, ...]) -> "ApiUsage":
        """Sum calls that were made; any unreported value makes that total None."""
        called = [e for e in executions if e.request_attempts != 0]
        totals = {}
        for name in cls.model_fields:
            values = [getattr(e, name) for e in called]
            totals[name] = None if None in values else sum(values)
        return cls(**totals)


class WorkflowError(Contract):
    kind: ErrorKind
    stage: Stage
    message: Annotated[str, Field(min_length=1, max_length=500)]  # no prompts or keys
    retryable: bool = False


class AnalysisReport(Contract):
    identity: AnalysisIdentity
    status: WorkflowStatus
    evidence: tuple[EvidenceRef, ...] = ()
    code: CodeAnalysisResult | None = None
    findings: tuple[DependencyFinding, ...] = ()
    validation_issues: tuple[ValidationIssue, ...] = ()
    risk: RiskResult | None = None
    assessment: RiskAssessment | None = None
    executions: tuple[AgentExecution, ...] = ()
    errors: tuple[WorkflowError, ...] = ()
    limitations: tuple[str, ...] = ()

    @model_validator(mode="after")
    def references_resolve(self):
        ids = _unique_evidence_ids(self.evidence)
        commits = {self.identity.base_commit, self.identity.target_commit}
        if any(e.commit not in commits for e in self.evidence):
            raise ValueError("Evidence comes from a commit outside this analysis")
        cited = [e for f in self.findings for e in f.evidence_ids]
        if self.code:
            cited += [e for f in self.code.findings for e in f.evidence_ids]
        _require_known(cited, ids)
        if self.assessment:
            known = {f.component_id for f in self.findings}
            if any(c.component_id not in known for c in self.assessment.caveats):
                raise ValueError("Caveat names a component with no finding")
        return self

    @model_validator(mode="after")
    def status_is_honest(self):
        failed = any(e.status == StageStatus.FAILED for e in self.executions)
        if self.status == WorkflowStatus.COMPLETED and (self.errors or failed):
            raise ValueError("A completed report cannot carry errors or failed stages")
        if self.status == WorkflowStatus.FAILED and not self.errors:
            raise ValueError("A failed report needs an error")
        if self.status == WorkflowStatus.PARTIAL and not (
            self.errors or self.limitations
        ):
            raise ValueError("A partial report needs an error or limitation")
        return self


def _unique_evidence_ids(evidence) -> set[str]:
    ids = {e.id for e in evidence}
    if len(ids) != len(evidence):
        raise ValueError("Duplicate evidence ID")
    return ids


def _require_known(cited, known: set[str]) -> None:
    missing = sorted(set(cited) - known)
    if missing:
        raise ValueError(f"Unknown evidence IDs: {missing}")


def _need_evidence(finding):
    if finding.support != Support.UNRESOLVED and not finding.evidence_ids:
        raise ValueError("A supported or conditional finding needs evidence")
    return finding


# --- Model output and legacy adapters ----------------------------------------

Model = TypeVar("Model", bound=BaseModel)


def parse_model_response(
    raw: str, schema: type[Model], stage: Stage
) -> tuple[Model | None, WorkflowError | None]:
    """Validate raw model text. The error never echoes the response."""
    try:
        return schema.model_validate_json(raw), None
    except ValidationError as exc:
        where = sorted({".".join(map(str, e["loc"])) or "<root>" for e in exc.errors()})
        message = f"{schema.__name__} response invalid at {', '.join(where)}"
        return None, WorkflowError(
            kind=ErrorKind.MALFORMED_RESPONSE, stage=stage, message=message[:500]
        )


def identity_from_legacy(report: dict[str, Any]) -> AnalysisIdentity:
    return AnalysisIdentity(
        analysis_id=report["id"],
        repository_id=report["repository_id"],
        base_commit=report["base_commit"],
        target_commit=report["target_commit"],
    )


def changes_from_legacy(report: dict[str, Any]) -> tuple[ChangedFile, ...]:
    """Use ``files`` (NUL-parsed by the worker), not the ``changed_files`` lines."""
    return tuple(ChangedFile.model_validate(f) for f in report["files"])


def dependency_input_from_legacy(report: dict[str, Any]) -> DependencyInput:
    """Missing keys raise KeyError so that absent data is never read as empty."""
    return DependencyInput(
        changed=report["changed"],
        candidates=[
            dict(
                component_id=n["id"],
                depth=n["depth"],
                path=n["path"],
                evidence_ids=n["refs"],
                commit=n["commit"],
            )
            for n in report["nodes"]
        ],
        edges=[
            dict(
                provider=e["source"],
                consumer=e["target"],
                kind=e["kind"],
                evidence_id=e["eid"],
                commit=e["commit"],
            )
            for e in report["edges"]
        ],
        evidence=[
            dict(
                id=e["id"],
                commit=e["commit"],
                path=e["path"],
                start_line=e["line"],
                end_line=e["line"],
                snippet=e["snippet"],
            )
            for e in report["evidence"]
        ],
        eligible=report["eligible"],
        parse_complete=report["parse_complete"],
        linked_tests=report["tests"],
        test_count=report["test_count"],
        limitations=report["limitations"],
    )


def risk_from_legacy(risk: dict[str, Any]) -> RiskResult:
    factors = {name: risk[name] for name in RiskFactors.model_fields}
    return RiskResult(
        factors=factors,
        score=risk["score"],
        level=risk["level"],
        unknown_reasons=[
            f"{name}: reason not recorded by the legacy report"
            for name, value in factors.items()
            if value is None
        ],
        rules_version="legacy-unversioned",
    )


def dependency_findings_from_legacy(
    findings: list[dict[str, Any]], candidates: tuple[ImpactCandidate, ...]
) -> DependencyAnalysisResult:
    """Accept raw ``Findings`` output or the report's already-filtered findings."""
    depth = {c.component_id: c.depth for c in candidates}
    classes = {0: ImpactClass.CHANGED, 1: ImpactClass.DIRECT}
    return DependencyAnalysisResult(
        findings=[
            DependencyFinding(
                component_id=f["file"],
                reason=f["reason"],
                evidence_ids=f["refs"],
                support=f.get("support", Support.UNRESOLVED),
                impact=(
                    classes.get(depth[f["file"]], ImpactClass.INDIRECT)
                    if f["file"] in depth
                    else None
                ),
            )
            for f in findings
        ]
    )
