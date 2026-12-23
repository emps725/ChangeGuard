"""Shared LangGraph state. Not yet wired into the workflow in backend.agents."""

from operator import add
from typing import Annotated, TypedDict

from backend.ai.contracts import (
    AgentExecution,
    AnalysisIdentity,
    AnalysisReport,
    ChangedFile,
    CodeAnalysisResult,
    DependencyAnalysisResult,
    DependencyFinding,
    DependencyInput,
    RiskAssessment,
    RiskResult,
    ValidationIssue,
    WorkflowError,
    WorkflowStatus,
)


class WorkflowState(TypedDict, total=False):
    # Inputs
    identity: AnalysisIdentity
    changes: tuple[ChangedFile, ...]
    diff: str
    dependency_input: DependencyInput
    # Stage outputs; each key has one writer
    status: WorkflowStatus
    code: CodeAnalysisResult
    dependencies: DependencyAnalysisResult
    validated_findings: tuple[DependencyFinding, ...]
    validation_issues: tuple[ValidationIssue, ...]
    risk: RiskResult
    assessment: RiskAssessment
    report: AnalysisReport
    # Appended to by any node: return only the new items, as a tuple
    executions: Annotated[tuple[AgentExecution, ...], add]
    errors: Annotated[tuple[WorkflowError, ...], add]
    limitations: Annotated[tuple[str, ...], add]


def initial_state(
    identity: AnalysisIdentity,
    changes: tuple[ChangedFile, ...],
    diff: str,
    dependency_input: DependencyInput,
) -> WorkflowState:
    return WorkflowState(
        identity=identity,
        changes=changes,
        diff=diff,
        dependency_input=dependency_input,
        status=WorkflowStatus.PENDING,
        executions=(),
        errors=(),
        limitations=(),
    )
