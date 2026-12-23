"""Build a workflow request from a record produced by the existing worker.

The existing converters do the mapping. This module decides what may be used:
absent or unreadable data becomes "unknown" with a notice, never an empty or
invented value. It reads nothing but the record and the injected reader.

No field-use claims are created: finding the consumer line that reads a removed
field is discovery work that no supplied record performs.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from backend.ai import risk_calculator as rc
from backend.ai.contracts import (
    Contract,
    ParseFailure,
    FieldRemovalClaim,
    ParseFailureKind,
    changes_from_legacy,
    dependency_input_from_legacy,
    identity_from_legacy,
)
from backend.ai.evidence_validator import SnapshotReader
from backend.ai.workflow import WorkflowRequest

# What a record that is wrong in shape or value can raise while being converted.
_BAD_DATA = (KeyError, TypeError, ValueError, AttributeError, IndexError)


class Refusal(StrEnum):
    NOT_FINISHED = "not_finished"
    ANALYSIS_FAILED = "analysis_failed"
    MALFORMED = "malformed_record"


class Notice(StrEnum):
    OVERSIZED = "oversized_repository"
    GRAPH_UNAVAILABLE = "graph_unavailable"
    COMPATIBILITY_UNAVAILABLE = "compatibility_unavailable"
    DISCOVERY_INCOMPLETE = "discovery_incomplete"
    SOURCE_UNAVAILABLE = "source_unavailable"
    LINKED_EXCLUDED = "linked_repositories_excluded"
    DIFF_TRUNCATED = "diff_truncated"
    AI_DISABLED = "ai_disabled"
    AI_NOT_AUTHORIZED = "ai_not_authorized"
    AI_ALREADY_USED = "ai_already_used"
    REMOVAL_UNREADABLE = "removal_record_unreadable"


# Fixed wording that is safe to show to a user.
REFUSAL_MESSAGES = {
    Refusal.NOT_FINISHED: "The analysis has not finished.",
    Refusal.ANALYSIS_FAILED: "The analysis failed, so there is nothing to review.",
    Refusal.MALFORMED: "The stored analysis could not be read.",
}
NOTICE_MESSAGES = {
    Notice.OVERSIZED: "The repository is over the analysis limit; impact is unknown.",
    Notice.GRAPH_UNAVAILABLE: "No usable dependency graph; impact is unknown.",
    Notice.COMPATIBILITY_UNAVAILABLE: "Compatibility could not be assessed.",
    Notice.DISCOVERY_INCOMPLETE: "Some source files could not be fully parsed.",
    Notice.SOURCE_UNAVAILABLE: "Source snapshots could not be read for verification.",
    Notice.LINKED_EXCLUDED: "Linked repositories are not included in this review.",
    Notice.DIFF_TRUNCATED: "The diff was truncated.",
    Notice.AI_DISABLED: "AI assistance is disabled; this is static analysis only.",
    Notice.AI_NOT_AUTHORIZED: "AI assistance was not authorized for all of this review.",
    Notice.AI_ALREADY_USED: (
        "The existing analysis already used an AI model, so none was used again."
    ),
    Notice.REMOVAL_UNREADABLE: "A removed-field record could not be read.",
}


class LegacyInput(Contract):
    """Exactly one of ``request`` and ``refusal`` is set."""

    request: WorkflowRequest | None = None
    refusal: Refusal | None = None
    notices: tuple[Notice, ...] = ()


def request_from_record(
    record: Mapping[str, Any], reader: SnapshotReader | None = None
) -> LegacyInput:
    """Call after the worker has set a final ``status`` on the record."""
    if not isinstance(record, Mapping):
        return LegacyInput(refusal=Refusal.MALFORMED)
    status = record.get("status")
    if status in ("pending", "running"):
        return LegacyInput(refusal=Refusal.NOT_FINISHED)
    if status == "failed":
        return LegacyInput(refusal=Refusal.ANALYSIS_FAILED)
    if status not in ("completed", "partial"):
        return LegacyInput(refusal=Refusal.MALFORMED)
    try:
        identity = identity_from_legacy(record)
        changes = changes_from_legacy(record)
        diff = record["diff"]
        if not isinstance(diff, str):
            raise TypeError("diff")
    except _BAD_DATA:
        return LegacyInput(refusal=Refusal.MALFORMED)

    notices = []
    dependencies, compatibility, failures = None, (), ()
    if record.get("diff_only"):
        notices.append(Notice.OVERSIZED)
    else:
        try:
            dependencies = dependency_input_from_legacy(record)
        except _BAD_DATA:
            notices.append(Notice.GRAPH_UNAVAILABLE)
    if dependencies:
        try:
            compatibility = rc.compatibility_from_legacy(record)
        except _BAD_DATA:
            notices.append(Notice.COMPATIBILITY_UNAVAILABLE)
        if changes and not _readable(reader, identity, dependencies.changed):
            notices.append(Notice.SOURCE_UNAVAILABLE)
        if not dependencies.parse_complete:
            notices.append(Notice.DISCOVERY_INCOMPLETE)
            failures = _parse_failures(record, reader, identity)
    removals = []
    if dependencies:
        items = record.get("removed_fields")
        for item in items if isinstance(items, list) else ():
            try:
                removals.append(
                    FieldRemovalClaim(
                        provider_path=item["file"],
                        function=item["function"],
                        field=item["field"],
                        removal_evidence_id=item["ref"],
                    )
                )
            except _BAD_DATA:
                notices.append(Notice.REMOVAL_UNREADABLE)
    if record.get("linked"):
        notices.append(Notice.LINKED_EXCLUDED)
    if isinstance(record.get("limitations"), list):
        if "Diff truncated." in record["limitations"]:
            notices.append(Notice.DIFF_TRUNCATED)

    try:
        request = WorkflowRequest(
            identity=identity,
            changes=changes,
            diff=diff,
            dependencies=dependencies,
            compatibility=compatibility,
            parse_failures=failures,
            field_removals=tuple(removals),
        )
    except _BAD_DATA:
        return LegacyInput(refusal=Refusal.MALFORMED)
    return LegacyInput(request=request, notices=tuple(dict.fromkeys(notices)))


def _versions(reader, identity, path) -> tuple[str, ...] | None:
    """Every analyzed version of a file; None if any could not be read."""
    if reader is None:
        return None
    try:
        texts = [
            reader.read(commit, path)
            for commit in (identity.base_commit, identity.target_commit)
        ]
    except Exception:
        return None
    return tuple(t for t in texts if t is not None) or None


def _readable(reader, identity, changed) -> bool:
    if reader is None:
        return False
    return all(_versions(reader, identity, path) is not None for path in changed)


def _parse_failures(record, reader, identity) -> tuple[ParseFailure, ...]:
    """Without every version of a file, the calculator treats its gap as material."""
    try:
        failures = rc.parse_failures_from_legacy(record)
        sources = {
            f.path: texts
            for f in failures
            if f.path and (texts := _versions(reader, identity, f.path))
        }
        return rc.parse_failures_from_legacy(record, sources)
    except _BAD_DATA:
        return (ParseFailure(kind=ParseFailureKind.UNKNOWN),)
