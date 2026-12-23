"""LangGraph orchestration of one analysis. Not wired into the application.

    validate_input -> code_analysis -> dependency_analysis -> evidence_validation
    -> risk_calculation -> risk_assessment -> final_validation

Agents and providers are injected. An agent is ``agent(context, model)`` and may
reach a model only through ``model``, the same ``ModelCall`` the Risk Assessment
Agent uses; that handle enforces the analysis budget. Static findings come from
the graph and pass the same validator as agent claims, so they survive when no
model is available.
"""

import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import Field

from backend.ai import risk_agent as ra
from backend.ai import risk_calculator as rc
from backend.ai.consent import ConsentSource, authorized, utc_now
from backend.ai.contracts import (
    AgentExecution,
    AnalysisIdentity,
    AnalysisReport,
    ApiUsage,
    ChangedFile,
    CodeAnalysisResult,
    CodeFinding,
    CompatibilityAssessment,
    Contract,
    DependencyAnalysisResult,
    DependencyFinding,
    DependencyInput,
    ErrorKind,
    EvidenceRef,
    FieldRemovalClaim,
    FieldUseClaim,
    ParseFailure,
    Stage,
    StageStatus,
    TestCoverage,
    TestKind,
    ValidationIssue,
    WorkflowError,
    WorkflowStatus,
)
from backend.ai.evidence_validator import (
    DependencyInputGraph,
    FindingsReport,
    SnapshotReader,
    TestExecutionRecord,
    Verdict,
    validate_code_findings,
    validate_evidence,
    validate_findings,
)
from backend.ai.state import WorkflowState, initial_state

MAX_DIFF_CHARS = 6_000
MAX_CONTEXT_CANDIDATES = 40
MAX_CONTEXT_EVIDENCE = 40
MAX_FIELD_CLAIMS = 50  # per source; each one reads and parses source files
CHARS_PER_TOKEN = 3  # estimate; errs high for code and English
# Another provider may be tried only after these.
FALLBACK_KINDS = {ErrorKind.RATE_LIMITED, ErrorKind.PROVIDER_UNAVAILABLE}
# After one of these, nothing more is sent for the rest of this analysis.
HALT_KINDS = {ErrorKind.AUTH, ErrorKind.TIMEOUT, ErrorKind.INTERNAL}
AI_DISABLED = "AI assistance is disabled."
NOT_AUTHORIZED = "AI assistance was not authorized; nothing further was sent."
UNCONFIRMED = "Consent could not be confirmed; nothing further was sent"
STOPPED = "Model requests stopped for this analysis after an earlier provider failure"
# The unpatched generator, used to re-derive what may be published.
_CANONICAL = ra.assess_risk
_CHOICE_NOTE = re.compile(
    r"(actions|tests)\.\d+: "
    r"(component has no validated finding|no verified field use supports it)"
)
_OUTPUT_NOTE = "The provider reported more output tokens than requested."
# Same screen as the legacy pipeline in backend.agents.
_SENSITIVE = re.compile(
    r"(?i)(private key|api[_-]?key|password|secret|bearer\s|access_token)"
)
# Change it when stages, their order or their checks change.
WORKFLOW_VERSION = "1"
# One model request at a time in this process, across analyses.
_MODEL_SLOT = threading.BoundedSemaphore(1)


# --- Budget and providers ----------------------------------------------------


class Budget(Contract):
    """Per-analysis limits. Values can be lowered, never raised."""

    max_calls: Annotated[int, Field(ge=0, le=3)] = 3
    max_input_tokens: Annotated[int, Field(ge=0, le=12_000)] = 12_000
    max_output_tokens: Annotated[int, Field(ge=0, le=3_000)] = 3_000
    max_input_per_call: Annotated[int, Field(ge=1, le=4_000)] = 4_000
    max_output_per_call: Annotated[int, Field(ge=1, le=1_000)] = 1_000
    min_output_per_call: Annotated[int, Field(ge=1, le=1_000)] = 100


@dataclass(frozen=True)
class Provider:
    """A configured adapter. ``call`` owns authentication and the request timeout."""

    name: str
    model_id: str
    call: ra.ModelCall
    sdk_retries: int = 0  # the adapter's declaration; cannot be verified here

    def __post_init__(self):
        if self.sdk_retries != 0:
            raise ValueError(f"{self.name}: SDK automatic retries must be disabled")


def configured_providers(
    env: Mapping[str, str], adapters: Mapping[str, Callable[[str], ra.ModelCall]]
) -> tuple[Provider, ...]:
    """Primary then fallback, from non-secret settings. Keys stay in the adapters."""
    names = (
        env.get("AI_PRIMARY_PROVIDER") or "gemini",
        env.get("AI_FALLBACK_PROVIDER") or "groq",
    )
    found = []
    for name in dict.fromkeys(names):
        model_id = env.get(f"{name.upper()}_MODEL")
        if model_id and name in adapters:
            found.append(Provider(name, model_id, adapters[name](model_id)))
    return tuple(found)


class CallRecord(Contract):
    """One attempted request. Reported counts are measured; the rest is estimated."""

    stage: Stage
    provider: str
    model_id: str  # as configured
    model_id_reported: str | None = None  # as the adapter says it was served
    prompt_version: str | None = None  # known only for our own prompt
    error: ErrorKind | None
    fallback: bool
    input_tokens_estimated: int
    input_tokens_reported: int | None = None
    output_tokens_requested: int
    output_tokens_reported: int | None = None
    latency_ms: int


class ModelGateway:
    """The only route to a provider. One instance per analysis; no retries."""

    def __init__(
        self,
        providers: Sequence[Provider],
        budget: Budget,
        clock: Callable[[], float] = time.monotonic,
        permit: Callable[[str], bool | None] = lambda provider: False,
    ):
        self.providers = tuple(providers)[:2]
        self.budget = budget
        self.clock = clock
        self.records: list[CallRecord] = []
        self.refusals: dict[Stage, ErrorKind] = {}
        self._lock = threading.Lock()
        self._input_used = 0
        self._output_requested = 0
        self._down: set[str] = set()
        self._preferred: str | None = None
        self._halted: ErrorKind | None = None  # one gateway per analysis
        self._permit = permit
        self._denied: tuple[bool | None] | None = None  # sticky once refused
        self.denials: dict[Stage, bool | None] = {}  # False: no; None: unknown

    @property
    def stopped(self) -> bool:
        return self._halted is not None

    def for_stage(self, stage: Stage) -> ra.ModelCall:
        """A handle good for one request, plus its permitted fallback."""
        used = []

        def model(prompt: str, max_output_tokens: int) -> ra.ModelReply:
            with self._lock:
                if used:
                    self._refuse(stage, ErrorKind.BUDGET_EXHAUSTED)
                used.append(True)
                return self._request(stage, prompt, max_output_tokens)

        return model

    def _refuse(self, stage, kind):
        self.refusals[stage] = kind
        raise ra.ModelError(kind)

    def _request(self, stage, prompt, max_output_tokens):
        budget = self.budget
        if self._halted:
            self._refuse(stage, self._halted)
        if self._denied:
            self.denials[stage] = self._denied[0]
            raise ra.ModelError(ErrorKind.INTERNAL)
        if _SENSITIVE.search(prompt):
            self._refuse(stage, ErrorKind.INPUT_REJECTED)
        estimate = -(-len(prompt) // CHARS_PER_TOKEN)
        if estimate > budget.max_input_per_call:
            self._refuse(stage, ErrorKind.CONTEXT_TOO_LARGE)
        order = sorted(
            (p for p in self.providers if p.name not in self._down),
            key=lambda p: p.name != self._preferred,
        )
        if not order:
            self._refuse(stage, ErrorKind.PROVIDER_UNAVAILABLE)
        failed = None
        for provider in order:
            grant = min(
                max_output_tokens,
                budget.max_output_per_call,
                budget.max_output_tokens - self._output_requested,
            )
            if (
                len(self.records) >= budget.max_calls
                or self._input_used + estimate > budget.max_input_tokens
                or grant < min(budget.min_output_per_call, max_output_tokens)
            ):
                if failed is None:
                    self._refuse(stage, ErrorKind.BUDGET_EXHAUSTED)
                self.refusals[stage] = ErrorKind.BUDGET_EXHAUSTED
                break
            # Consent is read while holding the slot, so a wait for another
            # analysis cannot leave the answer stale.
            with _MODEL_SLOT:
                verdict = self._permit(provider.name)
                if verdict is True:
                    # Counted before dispatch and never refunded.
                    self._input_used += estimate
                    self._output_requested += grant
                    reply, error, latency = self._dispatch(provider, prompt, grant)
            if verdict is not True:
                self._denied = (verdict,)
                self.denials[stage] = verdict
                if failed is None:
                    raise ra.ModelError(ErrorKind.INTERNAL)
                break
            failed = error
            fallback = provider is not self.providers[0]
            reported = reply.input_tokens if reply else None
            self._input_used += max(0, (reported or 0) - estimate)
            self.records.append(
                CallRecord(
                    stage=stage,
                    provider=provider.name,
                    model_id=provider.model_id,
                    model_id_reported=reply.model_id if reply else None,
                    prompt_version=(
                        ra.PROMPT_VERSION if stage == Stage.RISK_ASSESSMENT else None
                    ),
                    error=failed,
                    fallback=fallback,
                    input_tokens_estimated=estimate,
                    input_tokens_reported=reported,
                    output_tokens_requested=grant,
                    output_tokens_reported=reply.output_tokens if reply else None,
                    latency_ms=latency,
                )
            )
            if reply:
                self._preferred = provider.name
                return reply.model_copy(
                    update=dict(provider=provider.name, model_id=provider.model_id)
                )
            if failed in HALT_KINDS:
                self._halted = failed
            if failed not in FALLBACK_KINDS:
                break
            self._down.add(provider.name)  # not probed again in this analysis
        raise ra.ModelError(failed)

    def _dispatch(self, provider, prompt, grant):
        reply, error = None, None
        started = self.clock()
        try:
            reply = provider.call(prompt, grant)
            if not isinstance(reply, ra.ModelReply):
                reply, error = None, ErrorKind.MALFORMED_RESPONSE
        except ra.ModelError as exc:
            error = exc.kind
        except TimeoutError:
            error = ErrorKind.TIMEOUT
        except Exception:  # unknown, so never a reason to try another provider
            error = ErrorKind.INTERNAL
        latency = max(0, round((self.clock() - started) * 1000))
        return reply, error, latency

    def execution(self, stage: Stage, status: StageStatus) -> AgentExecution:
        calls = [r for r in self.records if r.stage == stage]

        def total(name):
            values = [getattr(r, name) for r in calls]
            return None if not values or None in values else sum(values)

        return AgentExecution(
            stage=stage,
            status=status,
            provider=calls[-1].provider if calls else None,
            model_id=calls[-1].model_id if calls else None,
            request_attempts=len(calls),
            fallback_used=any(r.fallback for r in calls),
            input_tokens_estimated=total("input_tokens_estimated"),
            input_tokens_reported=total("input_tokens_reported"),
            output_tokens_reported=total("output_tokens_reported"),
            latency_ms=total("latency_ms"),
            rate_limit_reason=(
                "provider reported a rate limit"
                if any(r.error == ErrorKind.RATE_LIMITED for r in calls)
                else None
            ),
        )


# --- Inputs, outputs and agent context ---------------------------------------


class LineSource(StrEnum):
    """Who supplied a consumer line. A fixed set, because it is published."""

    GRAPH_ANALYSIS = "graph analysis"
    REPOSITORY_SCAN = "repository scan"
    MANUAL_REVIEW = "manual review"
    AI_AGENT = "AI agent"


class SuppliedFieldUse(Contract):
    claim: FieldUseClaim
    line_source: LineSource


class WorkflowRequest(Contract):
    identity: AnalysisIdentity
    changes: tuple[ChangedFile, ...]
    diff: str
    dependencies: DependencyInput | None
    compatibility: tuple[CompatibilityAssessment, ...] = ()
    parse_failures: tuple[ParseFailure, ...] = ()
    coverage: TestCoverage | None = None
    field_claims: tuple[SuppliedFieldUse, ...] = ()
    field_removals: tuple[FieldRemovalClaim, ...] = ()  # from the stored record
    test_records: tuple[TestExecutionRecord, ...] = ()


class AgentContext(Contract):
    """Bounded, read-only input. Repository content in it is untrusted data."""

    identity: AnalysisIdentity
    changes: tuple[ChangedFile, ...]
    diff: str
    dependencies: DependencyInput
    code_findings: tuple[DependencyFinding, ...] = ()  # validated only


CodeAgent = Callable[[AgentContext, ra.ModelCall], CodeAnalysisResult]
DependencyAgent = Callable[[AgentContext, ra.ModelCall], DependencyAnalysisResult]


class RejectedEvidence(Contract):
    """Kept for audit. Never publish the reference's text."""

    reference: EvidenceRef
    verdict: Verdict
    codes: tuple[str, ...]


class RejectedClaim(Contract):
    """An agent claim that failed validation, as the agent made it.

    Audit only: it holds unverified model text and must never be published.
    """

    source: str  # "code_agent" or "dependency_agent"
    index: int  # position in that agent's findings
    claim: CodeFinding | DependencyFinding
    verdict: Verdict
    codes: tuple[str, ...]


class RejectedFieldClaim(Contract):
    """A field claim that failed verification. Audit only, never publish."""

    source: str  # "record", "supplied", "code_agent" or "dependency_agent"
    claim: FieldUseClaim | FieldRemovalClaim
    verdict: Verdict
    codes: tuple[str, ...]


class WorkflowResult(Contract):
    report: AnalysisReport
    workflow_version: str = WORKFLOW_VERSION
    duration_ms: int | None = None  # the whole run, not only model requests
    impacts: tuple[str, ...]  # publishable, built from validated data
    evidence_notes: tuple[ra.EvidenceNote, ...]
    observed_test_results: tuple[str, ...]
    rejected_choices: tuple[str, ...]
    calls: tuple[CallRecord, ...]
    usage: ApiUsage
    rejected_evidence: tuple[RejectedEvidence, ...] = ()
    rejected_claims: tuple[RejectedClaim, ...] = ()  # audit only, never publish
    rejected_field_claims: tuple[RejectedFieldClaim, ...] = ()  # audit only
    mechanisms: tuple[ra.Mechanism, ...] = ()  # source-checked, publishable
    action_origins: tuple[ra.Origin, ...] = ()  # aligned with the assessment
    test_origins: tuple[ra.Origin, ...] = ()


class _State(WorkflowState, total=False):
    context: AgentContext
    code_report: FindingsReport
    dependency_report: FindingsReport
    agent_result: ra.RiskAgentResult
    field_uses: tuple[ra.VerifiedFieldUse, ...]
    field_removals: tuple[ra.VerifiedFieldRemoval, ...]
    rejected_field_claims: tuple[RejectedFieldClaim, ...]
    impacts: tuple[str, ...]
    notes: tuple[ra.EvidenceNote, ...]
    mechanisms: tuple[ra.Mechanism, ...]
    observed: tuple[str, ...]
    published_evidence: tuple[EvidenceRef, ...]
    rejected_evidence: tuple[RejectedEvidence, ...]
    rejected_claims: tuple[RejectedClaim, ...]


def _context(request: WorkflowRequest) -> tuple[AgentContext, list[str]]:
    """Deterministic truncation; nearest candidates and their evidence are kept."""
    data, notes = request.dependencies, []
    kept, cited = [], []
    for item in sorted(data.candidates, key=lambda c: (c.depth, c.component_id)):
        wanted = dict.fromkeys([*cited, *item.evidence_ids])
        if len(kept) == MAX_CONTEXT_CANDIDATES or len(wanted) > MAX_CONTEXT_EVIDENCE:
            break
        kept.append(item)
        cited = list(wanted)
    evidence = [e for e in data.evidence if e.id in cited]
    spare = MAX_CONTEXT_EVIDENCE - len(evidence)
    others = [e for e in data.evidence if e.id not in cited and e.path in data.changed]
    evidence += others[:spare]
    ids = {e.id for e in evidence}
    trimmed = data.model_copy(
        update=dict(
            candidates=tuple(kept),
            edges=tuple(e for e in data.edges if e.evidence_id in ids),
            evidence=tuple(evidence),
        )
    )
    if len(kept) < len(data.candidates):
        notes.append(
            f"Agent context truncated: {len(data.candidates) - len(kept)} candidates omitted."
        )
    if len(request.diff) > MAX_DIFF_CHARS:
        notes.append("Agent context truncated: the diff was cut.")
    context = AgentContext(
        identity=request.identity,
        changes=request.changes,
        diff=request.diff[:MAX_DIFF_CHARS],
        dependencies=trimmed,
    )
    return context, notes


# --- Workflow ----------------------------------------------------------------


def run_workflow(
    request: WorkflowRequest,
    *,
    reader: SnapshotReader | None,
    code_agent: CodeAgent | None = None,
    dependency_agent: DependencyAgent | None = None,
    providers: Sequence[Provider] = (),
    ai_enabled: bool = False,
    consent: ConsentSource | None = None,
    now: Callable[[], datetime] = utc_now,
    budget: Budget = Budget(),
    clock: Callable[[], float] = time.monotonic,
) -> WorkflowResult:
    """A request is made only if ``ai_enabled`` is set and ``consent`` authorizes
    that analysis and provider at that moment. Both are off by default.

    Without them this is a deliberate static run, not a failure: no agent runs
    and the AI stages record no error. A grant withdrawn part-way is not an error
    either; an unreadable one is. AI on without a working provider is partial.
    """
    if not ai_enabled and providers:
        raise ValueError("AI is disabled, so no provider may be supplied")
    ai_enabled = ai_enabled and consent is not None
    if ai_enabled and not (code_agent and dependency_agent):
        raise ValueError("AI is enabled, so both analysis agents are required")
    started = clock()
    identity, data = request.identity, request.dependencies
    gateway = ModelGateway(
        providers if ai_enabled else (),  # disabled: nothing is even reachable
        budget,
        clock,
        lambda name: authorized(consent, identity, name, now),
    )
    graph = DependencyInputGraph(data) if data else None

    def error(kind, stage, message):
        return WorkflowError(kind=kind, stage=stage, message=message)

    def done(stage, outcome=StageStatus.SUCCEEDED, **update):
        # ``update`` may carry the workflow ``status``; ``outcome`` is the stage's.
        return {"executions": (gateway.execution(stage, outcome),), **update}

    def validate_input(state):
        commits = {identity.base_commit, identity.target_commit}
        items = [*data.evidence, *data.candidates, *data.edges] if data else []
        if any(i.commit not in commits for i in items):
            problem = error(
                ErrorKind.MISSING_EVIDENCE,
                Stage.INPUT,
                "Dependency data belongs to a commit outside this analysis",
            )
            return done(
                Stage.INPUT,
                StageStatus.FAILED,
                status=WorkflowStatus.FAILED,
                errors=(problem,),
            )
        known = {e.id for e in data.evidence} if data else set()
        cited = {e for a in request.compatibility for e in a.evidence_ids}
        if data and cited - known:
            missing = ", ".join(sorted(cited - known, key=lambda e: int(e[1:])))
            problem = error(
                ErrorKind.MISSING_EVIDENCE,
                Stage.INPUT,
                f"Compatibility findings cite unknown evidence: {missing}"[:500],
            )
            return done(
                Stage.INPUT,
                StageStatus.FAILED,
                status=WorkflowStatus.FAILED,
                errors=(problem,),
            )
        update = dict(status=WorkflowStatus.RUNNING)
        if not request.changes:
            update["limitations"] = ("Empty diff: no model was called.",)
        elif data is None:
            update["errors"] = (
                error(
                    ErrorKind.MISSING_EVIDENCE,
                    Stage.INPUT,
                    "Dependency analysis input is unavailable",
                ),
            )
        elif not data.changed:
            update["limitations"] = (
                "No indexed source change; AI analysis was skipped. "
                "This does not show the change is safe.",
            )
        else:
            update["context"], notes = _context(request)
            update["limitations"] = tuple(notes)
        if not ai_enabled:
            update["limitations"] = (*update.get("limitations", ()), AI_DISABLED)
        return done(Stage.INPUT, **update)

    def run_agent(state, stage, agent, expected, key, label):
        if "context" not in state or not ai_enabled:
            return done(stage, StageStatus.SKIPPED)
        context = state["context"]
        if stage == Stage.DEPENDENCY and "code" in state:
            try:
                accepted = _validated_code(state["code"].findings).accepted
            except Exception:  # evidence_validation reports the failure
                accepted = ()
            context = context.model_copy(update=dict(code_findings=accepted))
        problem = output = None
        try:
            output = agent(context, gateway.for_stage(stage))
        except ra.ModelError as exc:
            problem = exc.kind
        except ValueError:  # includes pydantic validation of a model response
            problem = ErrorKind.MALFORMED_RESPONSE
        except Exception:
            problem = ErrorKind.INTERNAL
        calls = [r for r in gateway.records if r.stage == stage]
        failed_calls = calls and all(r.error for r in calls)
        refused = gateway.refusals.get(stage)
        if not problem and (failed_calls or (refused and not calls)):
            problem = refused or calls[-1].error  # output without a reply is dropped
        if not problem and not isinstance(output, expected):
            problem = ErrorKind.MALFORMED_RESPONSE
        if stage in gateway.denials and not calls:  # any output is dropped
            if gateway.denials[stage] is False:
                return done(stage, StageStatus.SKIPPED, limitations=(NOT_AUTHORIZED,))
            message = f"{UNCONFIRMED}; {label} was not sent"
            return done(
                stage,
                StageStatus.FAILED,
                errors=(error(ErrorKind.INTERNAL, stage, message),),
                limitations=(message + ".",),
            )
        if problem:
            if not calls:  # otherwise report what the sent request did
                problem = gateway.refusals.get(stage, problem)
            message = f"{label} produced no usable result"
            note = (
                f"{label} unavailable ({problem.value}); "
                "only static findings are shown for this stage."
            )
            if not calls and gateway.stopped:
                message = f"{STOPPED}; {label} was not sent"
                note = f"{message}. Only static findings are shown for this stage."
            return done(
                stage,
                StageStatus.FAILED,
                errors=(error(problem, stage, message),),
                limitations=(note, *_withheld(stage)),
            )
        return done(stage, limitations=_withheld(stage), **{key: output})

    def _withheld(stage):
        """Note a fallback that consent did not allow after a sent request."""
        return (NOT_AUTHORIZED,) if stage in gateway.denials else ()

    def code_analysis(state):
        return run_agent(
            state, Stage.CODE, code_agent, CodeAnalysisResult, "code",
            "Code Analysis Agent",
        )

    def dependency_analysis(state):
        return run_agent(
            state, Stage.DEPENDENCY, dependency_agent, DependencyAnalysisResult,
            "dependencies", "Dependency Analysis Agent",
        )

    def _validated_code(claims):
        return validate_code_findings(identity, claims, data.evidence, graph, reader)

    def _field_claims(state):
        """Check every field claim against the source. Claims never affect scoring."""
        code = state["code"].removed_fields if "code" in state else ()
        agent = state["dependencies"].field_uses if "dependencies" in state else ()
        supplied = [(f.claim, f.line_source) for f in request.field_claims]
        uses, removals, refused, seen = [], [], [], set()

        def refuse(source, claim, check):
            refused.append(
                RejectedFieldClaim(
                    source=source,
                    claim=claim,
                    verdict=check.verdict,
                    codes=check.codes,
                )
            )

        proposed = [("supplied", claim, line) for claim, line in supplied]
        proposed += [
            ("dependency_agent", claim, LineSource.AI_AGENT)
            for claim in agent
        ]
        for source, claim, line in proposed[: 2 * MAX_FIELD_CLAIMS]:
            if claim in seen:  # repeating a claim is not more evidence
                continue
            seen.add(claim)
            checked = ra.verify_field_use(
                identity, claim, data.evidence, graph, reader, line.value
            )
            uses.append(checked)
            if checked.result.verdict != Verdict.CONDITIONAL:
                refuse(source, claim, checked.result)
        for source, claims in (
            ("record", request.field_removals[:MAX_FIELD_CLAIMS]),
            ("code_agent", code),
        ):
            for claim in claims:
                if claim in seen:
                    continue
                seen.add(claim)
                checked = ra.verify_field_removal(
                    identity, claim, data.evidence, graph, reader
                )
                removals.append(checked)
                if checked.result.verdict != Verdict.SUPPORTED:
                    refuse(source, claim, checked.result)
        return tuple(uses), tuple(removals), tuple(refused)

    def evidence_validation(state):
        if data is None or not request.changes:
            return done(Stage.EVIDENCE, StageStatus.SKIPPED)
        agent_code = state["code"].findings if "code" in state else ()
        agent = state["dependencies"].findings if "dependencies" in state else ()
        try:
            checks = validate_evidence(identity, data.evidence, reader)
            published = tuple(
                e
                for e in data.evidence
                if e.id in checks and checks[e.id].verdict == Verdict.SUPPORTED
            )
            supported = {e.id for e in published}
            rejected = []
            for item in data.evidence:
                if item.id not in supported:
                    check = checks.get(item.id)
                    rejected.append(
                        RejectedEvidence(
                            reference=item,
                            verdict=check.verdict if check else Verdict.UNRESOLVED,
                            codes=check.codes if check else ("not_checked",),
                        )
                    )
            # A changed file is shown by its references that passed, if any did.
            static_code = []
            for path in data.changed:
                ids = [e.id for e in data.evidence if e.path == path]
                static_code.append(
                    CodeFinding(
                        component_id=path,
                        description="static",
                        evidence_ids=[i for i in ids if i in supported] or ids,
                    )
                )
            static = [
                DependencyFinding(
                    component_id=c.component_id,
                    reason="static",
                    evidence_ids=c.evidence_ids,
                )
                for c in data.candidates
                if c.depth
            ]
            # Only static findings are published. Agent claims are validated on
            # their own and can neither add to nor replace them.
            code = _validated_code(static_code)
            found = validate_findings(identity, static, data.evidence, graph, reader)
            agent_reports = (
                ("code_agent", _validated_code(agent_code)),
                (
                    "dependency_agent",
                    validate_findings(identity, agent, data.evidence, graph, reader),
                ),
            )
            uses, removals, refused = _field_claims(state)
        except Exception:
            problem = error(
                ErrorKind.INTERNAL, Stage.EVIDENCE, "Evidence validation failed"
            )
            return done(Stage.EVIDENCE, StageStatus.FAILED, errors=(problem,))
        issues = [
            issue.model_copy(
                update=dict(field=f"{name}.{issue.field.rsplit('.', 1)[1]}")
            )
            for name, report in agent_reports
            for issue in report.issues
        ]
        rejected_claims = []
        for (name, report), claims in zip(agent_reports, (agent_code, agent)):
            results = {r.index: r for r in report.results}
            for index, claim in enumerate(claims):
                result = results.get(index)  # absent: beyond the validator's limit
                if result is None or result.accepted is None:
                    rejected_claims.append(
                        RejectedClaim(
                            source=name,
                            index=index,
                            claim=claim,
                            verdict=result.verdict if result else Verdict.UNRESOLVED,
                            codes=result.codes if result else ("not_checked",),
                        )
                    )
        accepted = {f.component_id: f for f in (*code.accepted, *found.accepted)}
        excluded = len({*data.changed, *(f.component_id for f in static)}) - len(
            accepted
        )
        update = dict(
            code_report=code,
            dependency_report=found,
            field_uses=uses,
            field_removals=removals,
            rejected_field_claims=refused,
            validation_issues=tuple(issues),
            validated_findings=tuple(accepted.values()),
            published_evidence=published,
            rejected_evidence=tuple(rejected),
            rejected_claims=tuple(rejected_claims),
        )
        if rejected_claims:
            update["limitations"] = (
                f"{len(rejected_claims)} agent claim(s) failed validation "
                "and are excluded.",
            )
        problems = []
        if rejected:
            problems.append(f"{len(rejected)} evidence reference(s) failed validation")
        if excluded > 0:
            problems.append(f"{excluded} component(s) could not be verified")
        outcome = StageStatus.SUCCEEDED
        if problems:
            outcome = StageStatus.FAILED
            update["errors"] = (
                error(
                    ErrorKind.MISSING_EVIDENCE, Stage.EVIDENCE, "; ".join(problems)
                ),
            )
        return done(Stage.EVIDENCE, outcome, **update)

    def _score(state):
        """The calculator's result, citing only evidence that passed validation."""
        risk = rc.calculate_risk(
            identity,
            request.changes,
            data,
            request.compatibility,
            request.parse_failures,
            request.coverage,
        )
        if "published_evidence" not in state:
            return risk
        supported = {e.id for e in state["published_evidence"]}
        cited = {e for a in request.compatibility for e in a.evidence_ids}
        if cited - supported:
            raise ValueError("Compatibility findings rest on rejected evidence")
        kept = tuple(e for e in risk.evidence_ids if e in supported)
        update = dict(evidence_ids=kept)
        if state["rejected_evidence"]:
            update["warnings"] = (
                *risk.warnings,
                "Risk factors use the static graph, including data whose "
                "evidence failed validation",
            )
        return risk.model_copy(update=update)

    def risk_calculation(state):
        try:
            risk = _score(state)
        except ValueError:
            problem = error(
                ErrorKind.MISSING_EVIDENCE,
                Stage.RISK_CALCULATION,
                "Risk inputs are inconsistent or rest on rejected evidence",
            )
            return done(
                Stage.RISK_CALCULATION,
                StageStatus.FAILED,
                status=WorkflowStatus.FAILED,
                errors=(problem,),
            )
        return done(Stage.RISK_CALCULATION, risk=risk)

    def _assess(function, state, risk, model):
        return function(
            identity,
            risk,
            state["code_report"],
            state["dependency_report"],
            state["published_evidence"],
            state["field_uses"],
            state.get("limitations", ()),
            data.linked_tests,
            request.test_records,
            model=model,
            clock=clock,
            removals=state.get("field_removals", ()),
        )

    def risk_assessment(state):
        stage = Stage.RISK_ASSESSMENT
        if state["status"] == WorkflowStatus.FAILED or "code_report" not in state:
            return done(stage, StageStatus.SKIPPED)
        model = gateway.for_stage(stage) if gateway.providers else None
        try:
            result = _assess(ra.assess_risk, state, state["risk"], model)
        except Exception:
            problem = error(ErrorKind.INTERNAL, stage, "Risk assessment failed")
            return done(stage, StageStatus.FAILED, errors=(problem,))
        problem = result.error if ai_enabled else None
        sent = any(r.stage == stage for r in gateway.records)
        denial = gateway.denials.get(stage, True)
        if denial is not True and not sent:
            problem = None
            if denial is None:
                problem = error(
                    ErrorKind.INTERNAL, stage, f"{UNCONFIRMED}; rule-based text is shown"
                )
        elif problem and stage in gateway.refusals and not sent:
            message = "The model request was not sent"
            if gateway.stopped:
                message = f"{STOPPED}; rule-based text is shown"
            problem = error(gateway.refusals[stage], stage, message)
        elif problem and not gateway.providers:
            problem = error(
                ErrorKind.PROVIDER_UNAVAILABLE,
                stage,
                "No AI provider is configured; rule-based text is shown",
            )
        outcome = StageStatus.FAILED if problem else result.execution.status
        if not ai_enabled or (denial is False and not sent):
            outcome = StageStatus.SUCCEEDED  # the rule-based assessment is complete
        update = dict(
            agent_result=result,
            assessment=result.assessment,
            impacts=result.impacts,
            notes=result.evidence,
            mechanisms=result.mechanisms,
            observed=result.observed_test_results,
        )
        if problem:
            update["errors"] = (problem,)
        if denial is not True:
            update["limitations"] = (NOT_AUTHORIZED,) if denial is False else ()
        return done(stage, outcome, **update)

    def _verify(state, findings):
        """Re-derive what may be published; anything else is a violation.

        Returns (violations, verified risk, limitations to publish).
        """
        published = state["published_evidence"]
        broken = set()
        again = validate_findings(identity, findings, published, graph, reader)

        def shape(items):
            return [(f.component_id, f.path, f.evidence_ids, f.reason) for f in items]

        if shape(again.accepted) != shape(findings):
            broken.add("findings")
        risk = _score(state)
        if state.get("risk") != risk:
            broken.add("risk")
        result, assessment = state.get("agent_result"), state.get("assessment")
        if result is None or assessment is None:
            return broken | {"assessment"}, risk, ()
        # Read the source again: stored verdicts are not taken on trust.
        uses_now = tuple(
            ra.verify_field_use(
                identity, u.claim, data.evidence, graph, reader, u.line_source
            )
            for u in state["field_uses"]
        )
        removals_now = tuple(
            ra.verify_field_removal(identity, r.claim, data.evidence, graph, reader)
            for r in state.get("field_removals", ())
        )
        if (uses_now, removals_now) != (
            state["field_uses"],
            state.get("field_removals", ()),
        ):
            return broken | {"field_claims"}, risk, ()
        base = _assess(_CANONICAL, state, risk, None)
        expected = base.assessment
        if result.risk != risk:
            broken.add("risk")
        for name in ("summary", "caveats", "unresolved_questions"):
            if getattr(assessment, name) != getattr(expected, name):
                broken.add(name)
        if state.get("impacts") != base.impacts:
            broken.add("impacts")
        if state.get("mechanisms", ()) != base.mechanisms:
            broken.add("mechanisms")
        if state.get("notes") != base.evidence:
            broken.add("evidence_notes")
        if state.get("observed") != base.observed_test_results:
            broken.add("test_results")
        if not all(_CHOICE_NOTE.fullmatch(c) for c in result.rejected_choices):
            broken.add("rejected_choices")

        # Model choices may vary only these two lists, and only within this set.
        origins = [("Rule-based suggestion", "Rule-proposed", ra.Origin.RULE_BASED)]
        if any(
            r.stage == Stage.RISK_ASSESSMENT and not r.error for r in gateway.records
        ):
            origins.append(
                ("AI-selected suggestion", "AI-proposed", ra.Origin.MODEL_ASSISTED)
            )
        by_name = {f.component_id: f for f in findings}
        registry = {e.id: e for e in published}
        uses, _ = ra._accepted_uses(identity, state["field_uses"], by_name, registry)
        existing = [t for t in expected.recommended_tests if t.kind == TestKind.EXISTING]
        actions, tests = set(), [(t, ra.Origin.DISCOVERED) for t in existing]
        for action_origin, test_origin, origin in origins:
            for name, finding in by_name.items():
                mine = [u for u in uses if u.claim.consumer_path == name]
                for action in ra.Action:
                    for use in mine if action in ra._NEEDS_FIELD else [None]:
                        text = ra._action_text(action, finding, use, action_origin)
                        actions.add((text, origin))
                tests += [
                    (ra._proposed_test(kind, finding, test_origin), origin)
                    for kind in ra.TestType
                ]
        tests += [(ra._field_test(u), ra.Origin.RULE_BASED) for u in uses]
        # Each suggestion must be allowed together with its recorded origin.
        said = list(zip(assessment.preventive_actions, result.action_origins))
        if len(result.action_origins) != len(assessment.preventive_actions) or not all(
            pair in actions for pair in said
        ):
            broken.add("preventive_actions")
        proposed = list(zip(assessment.recommended_tests, result.test_origins))
        if (
            len(result.test_origins) != len(assessment.recommended_tests)
            or not all(pair in tests for pair in proposed)
            or existing
            != [t for t in assessment.recommended_tests if t.kind == TestKind.EXISTING]
        ):
            broken.add("recommended_tests")

        allowed = set(base.limitations)
        if any(
            (r.output_tokens_reported or 0) > ra.MAX_OUTPUT_TOKENS
            for r in gateway.records
            if r.stage == Stage.RISK_ASSESSMENT
        ):
            allowed.add(_OUTPUT_NOTE)
        if not set(result.limitations) <= allowed:
            broken.add("limitations")
        return broken, risk, result.limitations

    def final_validation(state):
        failed = state["status"] == WorkflowStatus.FAILED
        findings = () if failed else state.get("validated_findings", ())
        assessment = None if failed else state.get("assessment")
        impacts = () if failed else state.get("impacts", ())
        notes = () if failed else state.get("notes", ())
        observed = () if failed else state.get("observed", ())
        mechanisms = () if failed else state.get("mechanisms", ())
        evidence = () if failed else state.get("published_evidence", ())
        risk, extra, errors = state.get("risk"), (), []
        if not failed and "published_evidence" in state:
            try:
                broken, risk, extra = _verify(state, findings)
            except Exception:
                broken, risk, extra = {"verification"}, None, ()
            if broken:
                assessment, impacts, notes, observed, extra = None, (), (), (), ()
                mechanisms = ()
                if "findings" in broken:
                    findings = ()
                errors.append(
                    error(
                        ErrorKind.INTERNAL,
                        Stage.FINAL,
                        f"Final validation withheld: {', '.join(sorted(broken))}",
                    )
                )
        all_errors = (*state.get("errors", ()), *errors)
        execution = gateway.execution(
            Stage.FINAL, StageStatus.FAILED if errors else StageStatus.SUCCEEDED
        )
        executions = (*state.get("executions", ()), execution)
        if failed:
            status = WorkflowStatus.FAILED
        elif all_errors or any(e.status == StageStatus.FAILED for e in executions):
            status = WorkflowStatus.PARTIAL
        else:
            status = WorkflowStatus.COMPLETED
        report = AnalysisReport(
            identity=identity,
            status=status,
            evidence=evidence,
            findings=findings,
            validation_issues=state.get("validation_issues", ()),
            risk=risk,
            assessment=assessment,
            executions=executions,
            errors=all_errors,
            limitations=tuple(dict.fromkeys((*state.get("limitations", ()), *extra))),
        )
        return {
            "executions": (execution,),
            "errors": tuple(errors),
            "status": status,
            "report": report,
            "impacts": impacts,
            "notes": notes,
            "observed": observed,
            "mechanisms": mechanisms,
        }

    steps = [
        (Stage.INPUT, validate_input),
        (Stage.CODE, code_analysis),
        (Stage.DEPENDENCY, dependency_analysis),
        (Stage.EVIDENCE, evidence_validation),
        (Stage.RISK_CALCULATION, risk_calculation),
        (Stage.RISK_ASSESSMENT, risk_assessment),
        (Stage.FINAL, final_validation),
    ]
    builder = StateGraph(_State)
    for stage, node in steps:
        builder.add_node(stage.value, node)
    builder.add_edge(START, Stage.INPUT.value)
    builder.add_conditional_edges(
        Stage.INPUT.value,
        lambda s: (
            Stage.FINAL.value
            if s["status"] == WorkflowStatus.FAILED
            else Stage.CODE.value
        ),
        [Stage.CODE.value, Stage.FINAL.value],
    )
    for (first, _), (second, _) in zip(steps[1:], steps[2:]):
        builder.add_edge(first.value, second.value)
    builder.add_edge(Stage.FINAL.value, END)
    start = initial_state(identity, request.changes, request.diff, data)
    # Hosted tracing would send state off the machine, whatever .env says.
    with tracing_context(enabled=False):
        state = builder.compile().invoke(start)

    result = state.get("agent_result")
    report = state["report"]
    published = report.assessment is not None
    return WorkflowResult(
        report=report,
        duration_ms=max(0, round((clock() - started) * 1000)),
        impacts=state.get("impacts", ()),
        evidence_notes=state.get("notes", ()),
        observed_test_results=state.get("observed", ()),
        rejected_choices=result.rejected_choices if result and published else (),
        calls=gateway.records,
        usage=ApiUsage.total(report.executions),
        rejected_evidence=state.get("rejected_evidence", ()),
        rejected_claims=state.get("rejected_claims", ()),
        rejected_field_claims=state.get("rejected_field_claims", ()),
        mechanisms=state.get("mechanisms", ()),
        action_origins=result.action_origins if result and published else (),
        test_origins=result.test_origins if result and published else (),
    )
