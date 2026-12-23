"""Deterministic checks between model claims and trusted analysis data.

Nothing here executes analyzed code, calls a model or reads the filesystem.
Source text comes from an injected ``SnapshotReader`` and dependencies from an
injected ``GraphAdapter``. Text from sources and models is only ever data.

What can be checked mechanically: identifiers, commits, paths, lines, snippets,
graph hops and claims matched to test-execution records. What cannot: whether
prose is true. Prose is therefore never accepted or rendered.
"""

import ast
import re
import warnings
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any, Literal, Protocol

from pydantic import TypeAdapter, ValidationError

from backend.ai.contracts import (
    AnalysisIdentity,
    CodeFinding,
    CommitSha,
    Contract,
    DependencyFinding,
    DependencyInput,
    EvidenceRef,
    FieldRemovalClaim,
    FieldUseClaim,
    ImpactClass,
    RepoPath,
    RiskAssessment,
    Support,
    TestKind,
    Text,
    ValidationIssue,
)

VALIDATOR_VERSION = "ev1"
MAX_EVIDENCE = 2000
MAX_FINDINGS = 200
MAX_PATH_NODES = 32
MAX_EDGES = 20000
MAX_FILE_CHARS = 250_000
MAX_CLAIMS = 200
MAX_TEXT_CHARS = 4000
ALLOWED_EDGE_KINDS = frozenset({"import", "module import", "HTTP route candidate"})


class Verdict(StrEnum):
    SUPPORTED = "supported"
    CONDITIONAL = "conditional"
    UNRESOLVED = "unresolved"
    REJECTED = "rejected"


class Check(Contract):
    verdict: Verdict
    codes: tuple[Text, ...] = ()


# --- Injected interfaces -----------------------------------------------------


class SnapshotUnavailable(Exception):
    """The reader cannot tell what this commit contains."""


class SnapshotReader(Protocol):
    def read(self, commit: str, path: str) -> str | None:
        """Text of ``path`` at ``commit``; None if that commit has no such file."""


class GraphEdge(Contract):
    source: Text
    target: Text
    kind: Text
    evidence_id: Text
    commit: CommitSha


Direction = Literal["provider_to_consumer", "consumer_to_provider"]


class GraphAdapter(Protocol):
    """Assumed contract until the graph owner confirms an interface.

    ``direction`` says what ``source -> target`` means. It has no default.
    """

    direction: Direction

    def changed(self) -> frozenset[str]: ...
    def nodes(self) -> frozenset[str]: ...
    def candidate_path(self, component_id: str) -> tuple[str, tuple[str, ...]] | None:
        """(commit, changed-file-first path) reported for an affected component."""

    def edges(self) -> Sequence[GraphEdge]: ...


class DependencyInputGraph:
    """Adapter for today's report shape, whose edges are provider -> consumer."""

    direction: Direction = "provider_to_consumer"

    def __init__(self, dependencies: DependencyInput):
        self._data = dependencies

    def changed(self) -> frozenset[str]:
        return frozenset(self._data.changed)

    def nodes(self) -> frozenset[str]:
        found = set(self._data.changed)
        found.update(c.component_id for c in self._data.candidates)
        for edge in self._data.edges:
            found.update((edge.provider, edge.consumer))
        return frozenset(found)

    def candidate_path(self, component_id):
        for item in self._data.candidates:
            if item.component_id == component_id:
                return item.commit, item.path
        return None

    def edges(self):
        return [
            GraphEdge(
                source=e.provider,
                target=e.consumer,
                kind=e.kind,
                evidence_id=e.evidence_id,
                commit=e.commit,
            )
            for e in self._data.edges
        ]


# --- Source evidence ---------------------------------------------------------


class EvidenceCheck(Check):
    id: str
    side: Literal["base", "target"] | None = None


def _source(reader, commit: str, path: str) -> tuple[str | None, str | None]:
    """Return (text, problem). Reader errors never leak into results."""
    if reader is None:
        return None, "snapshot_unavailable"
    try:
        text = reader.read(commit, path)
    except Exception:  # an untrusted boundary: any failure means "unverified"
        return None, "snapshot_unavailable"
    if text is None:
        return None, "file_not_found"
    if not isinstance(text, str) or len(text) > MAX_FILE_CHARS:
        return None, "source_unreadable_or_too_large"
    return text, None


def _check_one(identity, raw, reader) -> EvidenceCheck:
    data = raw.model_dump() if isinstance(raw, EvidenceRef) else dict(raw)
    label = str(data.get("id", ""))[:40]

    def done(verdict, code=None, side=None):
        return EvidenceCheck(
            id=label, verdict=verdict, codes=(code,) if code else (), side=side
        )

    try:  # revalidate even model instances: model_copy skips validation
        item = EvidenceRef.model_validate(data)
    except ValidationError as exc:
        fields = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})
        return done(Verdict.REJECTED, "invalid_" + "_".join(fields or ["reference"]))
    if "\0" in item.path:
        return done(Verdict.REJECTED, "invalid_path")
    sides = {identity.base_commit: "base", identity.target_commit: "target"}
    side = sides.get(item.commit)
    if side is None:
        return done(Verdict.REJECTED, "unauthorized_commit")
    text, problem = _source(reader, item.commit, item.path)
    if problem == "file_not_found":
        return done(Verdict.REJECTED, problem, side)
    if problem:
        return done(Verdict.UNRESOLVED, problem, side)
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if item.end_line > len(lines):
        return done(Verdict.REJECTED, "line_out_of_range", side)
    if not item.snippet:
        return done(Verdict.SUPPORTED, "snippet_not_supplied", side)
    cited = "\n".join(x.rstrip("\r") for x in lines[item.start_line - 1 : item.end_line])
    if item.snippet.replace("\r", "") != cited[: len(item.snippet.replace("\r", ""))]:
        return done(Verdict.REJECTED, "snippet_mismatch", side)
    if len(item.snippet) < min(len(cited), 240) - 1:
        return done(Verdict.REJECTED, "snippet_mismatch", side)
    return done(Verdict.SUPPORTED, side=side)


def validate_evidence(
    identity: AnalysisIdentity,
    evidence: Sequence[EvidenceRef | Mapping[str, Any]],
    reader: SnapshotReader | None,
) -> dict[str, EvidenceCheck]:
    """Check each reference. A duplicated ID is rejected altogether."""
    checks: dict[str, EvidenceCheck] = {}
    for raw in evidence[:MAX_EVIDENCE]:
        check = _check_one(identity, raw, reader)
        if check.id in checks:
            check = EvidenceCheck(
                id=check.id, verdict=Verdict.REJECTED, codes=("duplicate_id",)
            )
        checks[check.id] = check
    return checks


# --- Dependency paths --------------------------------------------------------


def check_path(
    graph: GraphAdapter, path: Sequence[str], commit: str
) -> tuple[Check, tuple[str, ...]]:
    """Check a changed-file-first impact path. Returns hop evidence IDs too.

    Passing means reachable in the static graph, never a demonstrated failure.
    """

    def bad(code, verdict=Verdict.REJECTED):
        return Check(verdict=verdict, codes=(code,)), ()

    if graph.direction not in ("provider_to_consumer", "consumer_to_provider"):
        return bad("unknown_graph_direction", Verdict.UNRESOLVED)
    edges = graph.edges()
    if len(edges) > MAX_EDGES or len(path) > MAX_PATH_NODES:
        return bad("limit_exceeded", Verdict.UNRESOLVED)
    if not path:
        return bad("missing_path", Verdict.UNRESOLVED)
    if len(set(path)) != len(path):
        return bad("cyclic_path")
    if set(path) - graph.nodes():
        return bad("unknown_node")
    if path[0] not in graph.changed():
        return bad("path_does_not_start_at_a_change")
    links: dict[tuple[str, str], list[GraphEdge]] = {}
    for edge in edges:
        if edge.commit != commit:
            continue
        if graph.direction == "provider_to_consumer":
            key = (edge.source, edge.target)
        else:
            key = (edge.target, edge.source)
        links.setdefault(key, []).append(edge)
    cited = []
    for provider, consumer in zip(path, path[1:]):
        hop = links.get((provider, consumer), [])
        allowed = sorted(
            (e for e in hop if e.kind in ALLOWED_EDGE_KINDS),
            key=lambda e: e.evidence_id,
        )
        if not allowed:
            if (consumer, provider) in links:
                return bad("direction_mismatch")
            return bad("edge_kind_not_allowed" if hop else "missing_edge")
        cited.append(allowed[0].evidence_id)
    verdict = Verdict.CONDITIONAL if len(path) > 1 else Verdict.SUPPORTED
    return Check(verdict=verdict), tuple(cited)


# --- Structured findings -----------------------------------------------------


class FindingResult(Check):
    index: int
    original: DependencyFinding  # kept for debugging; never publish its prose
    accepted: DependencyFinding | None = None
    runtime_verified: Literal[False] = False


class FindingsReport(Contract):
    results: tuple[FindingResult, ...]
    evidence: tuple[EvidenceCheck, ...]
    dropped: int = 0
    validator_version: str = VALIDATOR_VERSION
    graph_direction: str
    snapshot_available: bool

    @property
    def accepted(self) -> tuple[DependencyFinding, ...]:
        return tuple(r.accepted for r in self.results if r.accepted)

    @property
    def issues(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            ValidationIssue(
                field=f"findings.{r.index}",
                message=", ".join(r.codes),
                decision=(
                    None if r.verdict == Verdict.REJECTED else Support(r.verdict.value)
                ),
                evidence_ids=r.original.evidence_ids,
            )
            for r in self.results
            if r.codes
        )


_REPOSITORY_PATH = TypeAdapter(RepoPath)


def _exists(identity, reader, component: str) -> tuple[Verdict, str]:
    """Separate an invented file from a real one that the graph does not link."""
    try:
        path = _REPOSITORY_PATH.validate_python(component)
    except ValidationError:
        return Verdict.REJECTED, "invalid_path"
    problems = {
        _source(reader, commit, path)[1]
        for commit in (identity.base_commit, identity.target_commit)
    }
    if problems == {"file_not_found"}:
        return Verdict.REJECTED, "unknown_component"
    return Verdict.UNRESOLVED, "component_not_in_graph"


def _finding(identity, index, finding, graph, checks, refs, reader) -> FindingResult:
    def result(verdict, *codes, accepted=None):
        return FindingResult(
            index=index,
            original=finding,
            verdict=verdict,
            codes=codes,
            accepted=accepted,
        )

    component = finding.component_id
    if component not in graph.nodes():
        return result(*_exists(identity, reader, component))
    cited = finding.evidence_ids
    if any(e not in checks for e in cited):
        return result(Verdict.REJECTED, "unknown_evidence_id")
    broken = sorted(
        {c for e in cited if checks[e].verdict == Verdict.REJECTED for c in checks[e].codes}
    )
    if broken:
        return result(Verdict.REJECTED, "rejected_evidence", *broken)

    changed = component in graph.changed()
    reported = graph.candidate_path(component)
    if changed:
        commit, path = None, (component,)
        if finding.path and finding.path != path:
            return result(Verdict.REJECTED, "fabricated_path")
    elif reported is None:
        return result(Verdict.UNRESOLVED, "no_dependency_path")
    else:
        commit, path = reported[0], finding.path or reported[1]
        if path[-1] != component:
            return result(Verdict.REJECTED, "path_does_not_end_at_component")

    impact = (
        ImpactClass.CHANGED
        if changed
        else ImpactClass.DIRECT if len(path) == 2 else ImpactClass.INDIRECT
    )
    if finding.impact and finding.impact != impact:
        return result(Verdict.REJECTED, "impact_mismatch")

    check, hops = check_path(graph, path, commit)
    if check.verdict in (Verdict.REJECTED, Verdict.UNRESOLVED):
        # A broken path the model supplied is its error; otherwise the data's.
        verdict = check.verdict if finding.path else Verdict.UNRESOLVED
        return result(verdict, *check.codes)

    if not cited:
        return result(Verdict.UNRESOLVED, "no_evidence")
    if any(e not in checks for e in hops):
        return result(Verdict.UNRESOLVED, "path_evidence_missing")
    if set(hops) - set(cited):
        return result(Verdict.UNRESOLVED, "path_evidence_not_cited")
    if any(checks[e].verdict != Verdict.SUPPORTED for e in (*cited, *hops)):
        return result(Verdict.UNRESOLVED, "evidence_unverified")

    if changed:
        relevant = tuple(e for e in cited if refs[e].path == component)
        if not relevant:
            return result(Verdict.UNRESOLVED, "evidence_not_about_component")
        versions = [
            _source(reader, c, component)
            for c in (identity.base_commit, identity.target_commit)
        ]
        if versions[0] == versions[1]:
            return result(Verdict.UNRESOLVED, "change_not_confirmed_by_snapshot")
    else:
        # A hop must cite a line of its consumer at the same commit as the path.
        for hop, consumer in zip(hops, path[1:]):
            if (refs[hop].path, refs[hop].commit) != (consumer, commit):
                return result(Verdict.UNRESOLVED, "evidence_does_not_match_edge")
        relevant = hops

    verdict = Verdict.SUPPORTED if changed else Verdict.CONDITIONAL
    codes = [] if changed else ["runtime_behaviour_not_verified"]
    if finding.support == Support.SUPPORTED and verdict != Verdict.SUPPORTED:
        codes.append("claimed_support_downgraded")
    accepted = DependencyFinding(
        component_id=component,
        impact=impact,
        support=Support(verdict.value),
        evidence_ids=relevant,
        path=path,
        reason=_reason(path),  # the model's wording is not carried over
    )
    return result(verdict, *codes, accepted=accepted)


def _reason(path: Sequence[str]) -> str:
    if len(path) == 1:
        return f"{path[0]} was changed."
    chain = " -> ".join(path)
    return f"Possible impact: static dependency path {chain}. Not observed at runtime."


def validate_findings(
    identity: AnalysisIdentity,
    findings: Sequence[DependencyFinding],
    evidence: Sequence[EvidenceRef | Mapping[str, Any]],
    graph: GraphAdapter,
    reader: SnapshotReader | None,
) -> FindingsReport:
    checks = validate_evidence(identity, evidence, reader)
    refs = {}
    for raw in evidence[:MAX_EVIDENCE]:
        try:
            item = EvidenceRef.model_validate(dict(raw))
        except ValidationError:
            continue
        refs[item.id] = item
    results = [
        _finding(identity, i, f, graph, checks, refs, reader)
        for i, f in enumerate(findings[:MAX_FINDINGS])
    ]
    return FindingsReport(
        results=results,
        evidence=list(checks.values()),
        dropped=max(0, len(findings) - MAX_FINDINGS),
        graph_direction=graph.direction,
        snapshot_available=reader is not None,
    )


def validate_code_findings(
    identity: AnalysisIdentity,
    findings: Sequence[CodeFinding],
    evidence: Sequence[EvidenceRef | Mapping[str, Any]],
    graph: GraphAdapter,
    reader: SnapshotReader | None,
) -> FindingsReport:
    """Code findings may only be about changed files; the description is dropped."""
    claims = [
        DependencyFinding(
            component_id=f.component_id,
            reason=f.description,
            support=f.support,
            evidence_ids=f.evidence_ids,
            impact=ImpactClass.CHANGED,
        )
        for f in findings
    ]
    return validate_findings(identity, claims, evidence, graph, reader)


# --- Removed field and its consumer ------------------------------------------


class FieldUseCheck(Check):
    """Three separate facts. None means it could not be determined."""

    removed_from_provider: bool | None
    consumer_reads_key: bool | None
    dependency_path: bool | None
    value_flow_verified: Literal[False] = False  # that the key read is the provider's
    runtime_failure_verified: Literal[False] = False


def _parse(text: str | None) -> ast.Module | None:
    """Parse only; nothing is compiled or executed."""
    if text is None:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _returned_keys(tree, function: str) -> set[str] | None:
    """Keys of the function's dict-literal returns; None if not all are literal."""
    found = [
        n
        for n in ast.walk(tree)
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == function
    ]
    if len(found) != 1:
        return None
    keys: set[str] = set()
    returns = [n for n in ast.walk(found[0]) if isinstance(n, ast.Return)]
    for node in returns:
        if not isinstance(node.value, ast.Dict):
            return None
        for key in node.value.keys:
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                return None
            keys.add(key.value)
    return keys if returns else None


def _reads_key(tree, line: int, field: str) -> bool:
    for node in ast.walk(tree):
        if getattr(node, "lineno", None) != line:
            continue
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            key = node.slice
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
        ):
            key = node.args[0]
        else:
            continue
        if isinstance(key, ast.Constant) and key.value == field:
            return True
    return False


def _removal(identity, claim, evidence, graph, reader) -> tuple[bool | None, list[str]]:
    """Is the key returned by the base function and no longer by the target one?"""
    cited = [
        e
        for e in evidence
        if str(e.get("id") if isinstance(e, Mapping) else e.id)
        == claim.removal_evidence_id
    ]
    check = validate_evidence(identity, cited, reader).get(claim.removal_evidence_id)
    if check is None or check.verdict == Verdict.REJECTED:
        return False, ["removal_evidence_invalid"]
    if check.verdict != Verdict.SUPPORTED:
        return None, []
    ref = EvidenceRef.model_validate(dict(cited[0]))
    if (check.side, ref.path) != ("base", claim.provider_path):
        return False, ["removal_evidence_not_from_base_provider"]
    if claim.provider_path not in graph.changed():
        return False, ["provider_not_changed"]
    old, _ = _source(reader, identity.base_commit, claim.provider_path)
    new, _ = _source(reader, identity.target_commit, claim.provider_path)
    trees = _parse(old), _parse(new)
    if None in trees:
        return None, []
    before, after = (_returned_keys(t, claim.function) for t in trees)
    if before is None or after is None:
        return None, []
    line = old.split("\n")[ref.start_line - 1]
    in_function = any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name == claim.function
        and n.lineno <= ref.start_line <= (n.end_lineno or n.lineno)
        for n in ast.walk(trees[0])
    )
    return claim.field in before - after and claim.field in line and in_function, []


def check_field_removal(
    identity: AnalysisIdentity,
    claim: FieldRemovalClaim,
    evidence: Sequence[EvidenceRef | Mapping[str, Any]],
    graph: GraphAdapter,
    reader: SnapshotReader | None,
) -> Check:
    """Python only. It says nothing about who reads the key."""
    removed, codes = _removal(identity, claim, evidence, graph, reader)
    if removed is None:
        return Check(verdict=Verdict.UNRESOLVED, codes=(*codes, "removal_undetermined"))
    if not removed:
        return Check(verdict=Verdict.REJECTED, codes=(*codes, "removal_not_shown"))
    return Check(verdict=Verdict.SUPPORTED)


def check_field_use(
    identity: AnalysisIdentity,
    claim: FieldUseClaim,
    evidence: Sequence[EvidenceRef | Mapping[str, Any]],
    graph: GraphAdapter,
    reader: SnapshotReader | None,
) -> FieldUseCheck:
    """Python only, and direct dependents only.

    Finding the read does not show that the value read is the provider's.
    """
    removed, codes = _removal(identity, claim, evidence, graph, reader)
    reads = linked = None
    indirect = False

    source, problem = _source(reader, identity.target_commit, claim.consumer_path)
    if problem == "file_not_found":
        reads = False
        codes.append("consumer_file_not_found")
    elif (tree := _parse(source)) is not None:
        reads = _reads_key(tree, claim.consumer_line, claim.field)

    if claim.provider_path in graph.changed():
        reported = graph.candidate_path(claim.consumer_path)
        linked = False
        if reported and reported[1][:1] == (claim.provider_path,):
            if len(reported[1]) != 2:
                indirect = True
                codes.append("consumer_not_direct_dependent")
            else:
                check, _ = check_path(graph, reported[1], reported[0])
                linked = check.verdict == Verdict.CONDITIONAL

    for value, name in [
        (removed, "removal"),
        (reads, "consumer_read"),
        (linked, "dependency_path"),
    ]:
        if value is None:
            codes.append(f"{name}_undetermined")
        elif value is False:
            codes.append(f"{name}_not_shown")
    if removed is False or reads is False or indirect:
        verdict = Verdict.REJECTED
    elif removed and reads and linked:
        verdict = Verdict.CONDITIONAL
    else:
        verdict = Verdict.UNRESOLVED
    return FieldUseCheck(
        verdict=verdict,
        codes=codes,
        removed_from_provider=removed,
        consumer_reads_key=reads,
        dependency_path=linked,
    )


# --- Model prose and test claims ---------------------------------------------


class TestOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"


class TestExecutionRecord(Contract):
    """Produced by a trusted test runner. The application has none today."""

    test_file: RepoPath
    commit: CommitSha
    outcome: TestOutcome


class Claim(Contract):
    """One statement from a model, with its checkable parts declared."""

    text: Text
    component_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()
    test: TestExecutionRecord | None = None  # an asserted outcome, not trusted


class ClaimCheck(Check):
    field: str
    original: str  # untrusted; for debugging only


# Secondary signals on prose. A miss proves nothing: prose is never published.
_FILE_TOKEN = re.compile(r"[\w./-]+\.(?:py|tsx?|jsx?|mjs|cjs)\b")
_EVIDENCE_TOKEN = re.compile(r"\bE\d+\b")
_OUTCOME = re.compile(r"(?i)\b(pass(ed|es|ing)?|fail(ed|s|ing|ure)?|green)\b")
_TESTISH = re.compile(r"(?i)\btests?\b|test_|\.spec\.")


def validate_claim(
    identity: AnalysisIdentity,
    claim: Claim,
    field: str,
    components: frozenset[str],
    evidence_ids: frozenset[str],
    records: Sequence[TestExecutionRecord] = (),
) -> ClaimCheck:
    """``components`` and ``evidence_ids`` are what the accepted findings allow."""
    text = claim.text[:MAX_TEXT_CHARS]
    codes = []
    if set(claim.component_ids) - components:
        codes.append("unaccepted_component")
    if set(claim.evidence_ids) - evidence_ids:
        codes.append("unaccepted_evidence_id")
    if set(_EVIDENCE_TOKEN.findall(text)) - evidence_ids:
        codes.append("unknown_evidence_id_in_text")
    known = components | {c.rsplit("/", 1)[-1] for c in components}
    if set(_FILE_TOKEN.findall(text)) - known:
        codes.append("unknown_file_in_text")
    commits = {identity.base_commit, identity.target_commit}
    if claim.test:
        if claim.test.commit not in commits:
            codes.append("test_claim_wrong_commit")
        if claim.test not in records:
            codes.append("no_test_execution_record")
    elif _TESTISH.search(text) and _OUTCOME.search(text):
        codes.append("undeclared_test_outcome")
    if codes:
        verdict = Verdict.REJECTED
    elif claim.test:
        # Only the declared outcome is established, never the wording around it.
        verdict, codes = Verdict.SUPPORTED, ["declared_test_outcome_matches_record"]
    else:
        verdict, codes = Verdict.UNRESOLVED, ["prose_cannot_be_verified"]
    return ClaimCheck(field=field, original=text, verdict=verdict, codes=codes)


def validate_narrative(
    identity: AnalysisIdentity,
    assessment: RiskAssessment,
    accepted: Sequence[DependencyFinding],
    linked_tests: Sequence[str] = (),
    records: Sequence[TestExecutionRecord] = (),
) -> tuple[ClaimCheck, ...]:
    """Check every free-text field of a model assessment."""
    components = frozenset(n for f in accepted for n in (f.component_id, *f.path))
    components |= frozenset(linked_tests)
    cited = frozenset(e for f in accepted for e in f.evidence_ids)
    items: list[tuple[str, str, tuple[str, ...]]] = [("summary", assessment.summary, ())]
    items += [
        (f"caveats.{i}", c.caveat, (c.component_id,))
        for i, c in enumerate(assessment.caveats)
    ]
    for name in ("preventive_actions", "unresolved_questions"):
        items += [(f"{name}.{i}", t, ()) for i, t in enumerate(getattr(assessment, name))]
    results = [
        validate_claim(
            identity,
            Claim(text=text, component_ids=ids),
            field,
            components,
            cited,
            records,
        )
        for field, text, ids in items[:MAX_CLAIMS]
    ]
    for i, test in enumerate(assessment.recommended_tests[:MAX_CLAIMS]):
        field = f"recommended_tests.{i}"
        check = validate_claim(
            identity, Claim(text=test.name), field, components, cited, records
        )
        if test.kind == TestKind.EXISTING:
            found = test.test_file in linked_tests
            check = check.model_copy(
                update=dict(
                    verdict=Verdict.UNRESOLVED if found else Verdict.REJECTED,
                    codes=(
                        ("test_exists_relevance_unverified",)
                        if found
                        else ("test_not_discovered",)
                    ),
                )
            )
        results.append(check)
    return tuple(results)


def render_grounded(
    report: FindingsReport,
    linked_tests: Sequence[str] = (),
    records: Sequence[TestExecutionRecord] = (),
) -> dict[str, tuple[str, ...]]:
    """Publishable text built only from validated data; no model wording."""
    accepted = report.accepted
    affected = [f for f in accepted if f.impact != ImpactClass.CHANGED]
    return dict(
        findings=tuple(f"[{f.support.value}] {_reason(f.path)}" for f in accepted),
        recommendations=tuple(
            f"Check {f.component_id} against the change in {f.path[0]}."
            for f in affected
        ),
        existing_tests=tuple(
            f"Discovered test (not run by ChangeGuard): {t}"
            for t in sorted(linked_tests)
        ),
        observed_test_results=tuple(
            f"{r.test_file} {r.outcome.value} at {r.commit[:12]}" for r in records
        ),
    )
