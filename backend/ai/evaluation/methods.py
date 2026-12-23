"""The compared methods. Each returns a ``MethodOutput`` and nothing publishable.

A and C need a single-LLM agent from Member 1A; until then it is scripted.
Consent, budget and provider rules are the production gateway's, unchanged.
The ablation lives only here: production validation has no off switch.
"""

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from backend.ai import risk_agent as ra
from backend.ai import workflow as wf
from backend.ai.consent import ConsentSource, authorized, utc_now
from backend.ai.contracts import (
    CodeAnalysisResult,
    Contract,
    DependencyAnalysisResult,
    DependencyInput,
    RepoPath,
    Stage,
    StageStatus,
)
from backend.ai.evidence_validator import SnapshotReader


class MethodId(StrEnum):
    LLM_DIFF = "A_single_llm_diff"
    GRAPH_ONLY = "B_static_graph"
    LLM_DIFF_GRAPH = "C_single_llm_diff_graph"
    MULTI_AGENT = "D_multi_agent_validated"
    NO_VALIDATOR = "D_ablation_no_validator"


@dataclass(frozen=True)
class ScenarioInputs:
    request: wf.WorkflowRequest
    reader: SnapshotReader | None


class ModelUse(Contract):
    stage: str | None  # None for a single LLM, which has no stages
    provider: str
    model_id: str
    model_id_reported: str | None
    prompt_version: str | None
    fallback: bool
    latency_ms: int
    error: str | None
    input_tokens_estimated: int | None
    input_tokens_reported: int | None
    output_tokens_reported: int | None


class MethodOutput(Contract):
    status: str  # completed, partial or failed
    predicted: tuple[str, ...] | None  # None: no prediction was produced
    errors: tuple[str, ...] = ()
    risk_reported: bool = False  # False: the method has no risk score
    score: float | None = None
    rules_version: str | None = None
    workflow_version: str | None = None  # None: the workflow was not run
    claims_checked: int | None = None
    claims_rejected: int | None = None
    calls: tuple[ModelUse, ...] | None = None  # None: not measured


@dataclass(frozen=True)
class Method:
    method_id: MethodId
    run: Callable[[ScenarioInputs], MethodOutput]
    mock: bool  # scripted model replies: plumbing only, not model quality
    prompt_version: str | None = None


# --- Single-LLM interface, to be implemented by Member 1A ----------------------


class SingleLLMContext(Contract):
    diff: str
    graph: DependencyInput | None  # None for method A


class SingleLLMResult(Contract):
    impacted_components: tuple[RepoPath, ...]


SingleLLMAgent = Callable[[SingleLLMContext, ra.ModelCall], SingleLLMResult]


@dataclass(frozen=True)
class AI:
    """What an AI method needs. The consent source is the caller's, never ours."""

    providers: Sequence[wf.Provider]
    consent: ConsentSource
    budget: wf.Budget = wf.Budget()
    now: Callable = utc_now
    clock: Callable[[], float] = time.monotonic


def _gateway(ai: AI, identity) -> wf.ModelGateway:
    return wf.ModelGateway(
        ai.providers,
        ai.budget,
        ai.clock,
        permit=lambda name: authorized(ai.consent, identity, name, ai.now),
    )


def _uses(records, staged=True) -> tuple[ModelUse, ...]:
    return tuple(
        ModelUse(
            stage=r.stage.value if staged else None,
            provider=r.provider,
            model_id=r.model_id,
            model_id_reported=r.model_id_reported,
            prompt_version=r.prompt_version,
            fallback=r.fallback,
            latency_ms=r.latency_ms,
            error=r.error.value if r.error else None,
            input_tokens_estimated=r.input_tokens_estimated,
            input_tokens_reported=r.input_tokens_reported,
            output_tokens_reported=r.output_tokens_reported,
        )
        for r in records
    )


def _outside_changes(names, request) -> tuple[str, ...]:
    changed = {p for c in request.changes for p in (c.old_path, c.new_path) if p}
    return tuple(sorted(set(names) - changed))


def single_llm(method_id, agent, ai: AI, *, mock, prompt_version=None) -> Method:
    if method_id not in (MethodId.LLM_DIFF, MethodId.LLM_DIFF_GRAPH):
        raise ValueError("A single LLM implements only methods A and C")

    def run(inputs: ScenarioInputs) -> MethodOutput:
        request = inputs.request
        gateway = _gateway(ai, request.identity)
        with_graph = method_id == MethodId.LLM_DIFF_GRAPH
        if with_graph and request.dependencies is None:
            return MethodOutput(
                status="failed", predicted=None, errors=("no_graph",), calls=()
            )
        context = SingleLLMContext(
            diff=request.diff, graph=request.dependencies if with_graph else None
        )
        try:
            reply = agent(context, gateway.for_stage(Stage.CODE))
            reply = SingleLLMResult.model_validate(reply)
        except ra.ModelError as error:
            problem = error.kind.value
        except Exception:
            problem = "invalid_reply"
        else:
            if any(r.error is None for r in gateway.records):
                return MethodOutput(
                    status="completed",
                    predicted=_outside_changes(reply.impacted_components, request),
                    calls=_uses(gateway.records, staged=False),
                )
            problem = "no_model_request"
        return MethodOutput(
            status="failed",
            predicted=None,
            errors=(problem,),
            calls=_uses(gateway.records, staged=False),
        )

    return Method(method_id, run, mock, prompt_version)


def graph_only() -> Method:
    """B: every candidate the graph proposes, as is."""

    def run(inputs: ScenarioInputs) -> MethodOutput:
        data = inputs.request.dependencies
        if data is None:
            return MethodOutput(
                status="failed", predicted=None, errors=("no_graph",), calls=()
            )
        names = [c.component_id for c in data.candidates]
        return MethodOutput(
            status="completed",
            predicted=_outside_changes(names, inputs.request),
            calls=(),
        )

    return Method(MethodId.GRAPH_ONLY, run, mock=False)


def multi_agent(
    code_agent, dependency_agent, ai: AI, *, mock, prompt_version=None
) -> Method:
    """D: the production workflow, unchanged."""

    def run(inputs: ScenarioInputs) -> MethodOutput:
        returned = {}

        def keep(name, agent):
            def call(context, model):
                returned[name] = agent(context, model)
                return returned[name]

            return call

        result = wf.run_workflow(
            inputs.request,
            reader=inputs.reader,
            code_agent=keep("code", code_agent),
            dependency_agent=keep("dependencies", dependency_agent),
            providers=ai.providers,
            ai_enabled=True,
            consent=ai.consent,
            now=ai.now,
            budget=ai.budget,
            clock=ai.clock,
        )
        report = result.report
        calls = _uses(result.calls)
        errors = tuple(sorted({e.kind.value for e in report.errors}))
        status = report.status.value
        data = inputs.request.dependencies
        if not calls and data and data.candidates:
            # A static run would otherwise be counted as the multi-agent method.
            status, errors = "failed", (*errors, "ai_not_used")

        checked = 0
        for execution in report.executions:
            if execution.status != StageStatus.SUCCEEDED:
                continue
            if execution.stage == Stage.CODE and "code" in returned:
                out = returned["code"]
                checked += len(out.findings) + len(set(out.removed_fields))
            if (
                execution.stage == Stage.DEPENDENCY
                and "dependencies" in returned
            ):
                out = returned["dependencies"]
                checked += len(out.findings) + len(set(out.field_uses))
        rejected = len(result.rejected_claims) + sum(
            r.source.endswith("_agent") for r in result.rejected_field_claims
        )
        failed = status == "failed"
        names = [f.component_id for f in report.findings]
        return MethodOutput(
            status=status,
            predicted=None if failed else _outside_changes(names, inputs.request),
            errors=errors,
            risk_reported=report.risk is not None,
            score=report.risk.score if report.risk else None,
            rules_version=report.risk.rules_version if report.risk else None,
            workflow_version=result.workflow_version,
            claims_checked=checked,
            claims_rejected=rejected,
            calls=calls,
        )

    return Method(MethodId.MULTI_AGENT, run, mock, prompt_version)


def without_validator(
    code_agent, dependency_agent, ai: AI, *, mock, prompt_version=None
) -> Method:
    """Ablation: graph candidates and agent claims accepted unchecked.

    Experiment only. It builds no report, so nothing here can be published.
    It makes two requests, not D's three: the risk agent adds no components.
    """

    def run(inputs: ScenarioInputs) -> MethodOutput:
        request = inputs.request
        gateway = _gateway(ai, request.identity)
        context, _ = wf._context(request)
        data = request.dependencies
        names = [c.component_id for c in data.candidates] if data else []
        errors = []
        for agent, stage, expected in (
            (code_agent, Stage.CODE, CodeAnalysisResult),
            (dependency_agent, Stage.DEPENDENCY, DependencyAnalysisResult),
        ):
            try:
                out = agent(context, gateway.for_stage(stage))
                if not isinstance(out, expected):
                    raise TypeError("unexpected output")
                names += [f.component_id for f in out.findings]
                names += [u.consumer_path for u in getattr(out, "field_uses", ())]
            except ra.ModelError as error:
                errors.append(error.kind.value)
            except Exception:
                errors.append("invalid_reply")
        if not gateway.records:
            errors.append("ai_not_used")
        status = "completed"
        if errors:
            status = "failed" if len(errors) > 1 else "partial"
        return MethodOutput(
            status=status,
            predicted=(
                None if status == "failed" else _outside_changes(names, request)
            ),
            errors=tuple(sorted(set(errors))),
            calls=_uses(gateway.records),
        )

    return Method(MethodId.NO_VALIDATOR, run, mock, prompt_version)
