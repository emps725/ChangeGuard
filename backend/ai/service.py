"""The one call a backend needs for a static review of a finished analysis.

AI is off unless the caller passes a consent source, providers and both agents,
and the existing analysis did not already use a model. Even then each request is
made only if the consent source authorizes it at that moment. The function never
raises an ``Exception``, never changes the record, and returns only the
allowlisted public report with a fixed reason.

It does not time out, retry, schedule or store anything. The request budget is
per call, so the caller must review each analysis once.
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any, Literal

from backend.ai.consent import ConsentSource
from backend.ai.contracts import Contract, WorkflowStatus
from backend.ai.evidence_validator import SnapshotReader
from backend.ai.legacy_input import REFUSAL_MESSAGES, Notice, request_from_record
from backend.ai.report_view import PublicReport, public_report
from backend.ai.workflow import (
    NOT_AUTHORIZED,
    CodeAgent,
    DependencyAgent,
    Provider,
    run_workflow,
)


class Reason(StrEnum):
    """Why a review is not ``completed``."""

    NOT_FINISHED = "not_finished"
    ANALYSIS_FAILED = "analysis_failed"
    MALFORMED_RECORD = "malformed_record"
    INCOMPLETE = "incomplete"
    REVIEW_FAILED = "review_failed"
    INTERNAL_ERROR = "internal_error"


_MESSAGES = {
    Reason.INCOMPLETE: "The review is incomplete; see its limitations.",
    Reason.REVIEW_FAILED: "The analysis inputs could not be reviewed.",
    Reason.INTERNAL_ERROR: "The review could not be produced.",
}

# Missing information that must show in the status, not only in the limitations.
_INCOMPLETE = frozenset(Notice) - {
    Notice.AI_DISABLED,
    Notice.AI_NOT_AUTHORIZED,
    Notice.AI_ALREADY_USED,
    Notice.REMOVAL_UNREADABLE,  # only the extra explanation is missing
}


class ReviewResult(Contract):
    status: Literal["completed", "partial", "failed"]
    report: PublicReport | None = None
    reason: Reason | None = None  # None only when completed
    message: str | None = None  # fixed wording, safe to show


def review_record(
    record: Mapping[str, Any],
    reader: SnapshotReader | None = None,
    *,
    consent: ConsentSource | None = None,
    providers: Sequence[Provider] = (),
    code_agent: CodeAgent | None = None,
    dependency_agent: DependencyAgent | None = None,
) -> ReviewResult:
    """Call once the worker has given ``record`` its final status.

    ``reader`` must be bound to the record's repository and commit pair and stay
    open until this returns. Without it no finding can be verified.
    """
    try:
        ai = dict(
            consent=consent,
            providers=tuple(providers),
            code_agent=code_agent,
            dependency_agent=dependency_agent,
        )
        return _review(record, reader, ai)
    except Exception:  # details may hold source text or secrets: keep none
        return _failed(Reason.INTERNAL_ERROR)


def _failed(reason: Reason, message: str | None = None) -> ReviewResult:
    return ReviewResult(
        status="failed", reason=reason, message=message or _MESSAGES[reason]
    )


def _review(record, reader, ai) -> ReviewResult:
    converted = request_from_record(record, reader)
    if converted.refusal:
        refusal = converted.refusal
        return _failed(Reason(refusal.value), REFUSAL_MESSAGES[refusal])
    wanted = all(ai.values())
    # The legacy step calls a model unless its provider is "static".
    legacy_used_ai = record.get("provider", "static") != "static" or bool(
        record.get("agents")
    )
    if wanted and not legacy_used_ai:
        result = run_workflow(
            converted.request, reader=reader, ai_enabled=True, **ai
        )
        refused = NOT_AUTHORIZED in result.report.limitations
        own = (Notice.AI_NOT_AUTHORIZED,) if refused else ()
    else:
        result = run_workflow(converted.request, reader=reader)
        own = (Notice.AI_ALREADY_USED if wanted else Notice.AI_DISABLED,)
    notices = (*own, *converted.notices)
    report = public_report(result, notices)

    if report.status == WorkflowStatus.FAILED:
        return ReviewResult(
            status="failed",
            report=report,
            reason=Reason.REVIEW_FAILED,
            message=_MESSAGES[Reason.REVIEW_FAILED],
        )
    incomplete = (
        report.status == WorkflowStatus.PARTIAL
        or record.get("status") == "partial"
        or not _INCOMPLETE.isdisjoint(converted.notices)
    )
    if not incomplete:
        return ReviewResult(status="completed", report=report)
    return ReviewResult(
        status="partial",
        report=report.model_copy(update=dict(status=WorkflowStatus.PARTIAL)),
        reason=Reason.INCOMPLETE,
        message=_MESSAGES[Reason.INCOMPLETE],
    )
