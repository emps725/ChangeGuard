"""Run methods over a manifest, summarise, and write JSON and CSV."""

import csv
import json
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path

from backend.ai import workflow as wf
from backend.ai.consent import utc_now
from backend.ai.contracts import Contract
from backend.ai.evaluation import metrics as m
from backend.ai.evaluation.manifest import Manifest, Scenario, Split
from backend.ai.evaluation.methods import (
    Method,
    MethodId,
    MethodOutput,
    ModelUse,
    ScenarioInputs,
)

HARNESS_VERSION = "1"

Loader = Callable[[Scenario], ScenarioInputs]  # Members 3/4 supply snapshots


class Record(Contract):
    """One method on one scenario."""

    harness_version: str
    run_id: str
    run_timestamp: datetime
    code_version: str | None
    manifest_id: str
    manifest_version: str
    manifest_fingerprint: str
    split: Split
    synthetic: bool
    mock_model: bool
    method_id: MethodId
    prompt_version: str | None  # of the method's agents, as declared
    rules_version: str | None  # None: the method has no risk score
    workflow_version: str | None
    analysis_id: str | None  # None: the scenario could not be loaded
    scenario_id: str
    repository_id: str
    base_commit: str
    target_commit: str
    category: str
    ground_truth: tuple[str, ...] | None
    predicted: tuple[str, ...] | None
    unsupported: tuple[str, ...] | None  # None: could not be judged
    counts: m.Counts | None
    precision: float | None
    recall: float | None
    f1: float | None
    status: str
    errors: tuple[str, ...]
    risk_reported: bool
    score: float | None
    claims_checked: int | None
    claims_rejected: int | None
    latency_ms: float | None
    calls: tuple[ModelUse, ...] | None


class Summary(Contract):
    method_id: MethodId
    mock_model: bool
    synthetic: bool
    split: Split
    runs: int
    scored_runs: int  # had ground truth and a prediction
    runs_without_ground_truth: int
    runs_without_prediction: int
    tp: int | None
    fp: int | None
    fn: int | None
    micro_precision: float | None
    micro_recall: float | None
    micro_f1: float | None
    macro_precision: float | None
    macro_recall: float | None
    macro_f1: float | None
    macro_precision_runs: int
    macro_recall_runs: int
    recall_counting_failures_as_missed: float | None
    predictions: int
    unsupported_finding_rate: float | None
    rejected_claim_rate: float | None
    partial_rate: float | None
    failed_rate: float | None
    unknown_risk_rate: float | None
    median_latency_ms: float | None
    p95_latency_ms: float | None
    model_requests: int | None
    fallback_requests: int | None
    input_tokens_estimated: int | None
    input_tokens_reported: int | None
    output_tokens_reported: int | None


def _verified_components(inputs: ScenarioInputs) -> set[str] | None:
    """The same referee for every method: the static, validated dependency view."""
    if inputs.reader is None or inputs.request.dependencies is None:
        return None
    result = wf.run_workflow(inputs.request, reader=inputs.reader)
    if result.report.status.value == "failed":
        return None
    return {f.component_id for f in result.report.findings}


def _matches(scenario: Scenario, inputs: ScenarioInputs) -> bool:
    identity = inputs.request.identity
    changed = {
        p for c in inputs.request.changes for p in (c.old_path, c.new_path) if p
    }
    return (
        identity.repository_id,
        identity.base_commit,
        identity.target_commit,
    ) == (
        scenario.repository_id,
        scenario.base_commit,
        scenario.target_commit,
    ) and set(scenario.changed_components) <= changed


def evaluate(
    manifest: Manifest,
    methods: Sequence[Method],
    load: Loader,
    *,
    split: Split,
    run_id: str,
    allow_held_out: bool = False,
    code_version: str | None = None,
    now: Callable[[], datetime] = utc_now,
    clock: Callable[[], float] = time.perf_counter,
) -> list[Record]:
    if manifest.split != split:
        raise ValueError("The manifest is not from the requested split")
    if split == Split.HELD_OUT and not allow_held_out:
        raise ValueError("Held-out data needs allow_held_out=True")
    if len({x.method_id for x in methods}) != len(methods):
        raise ValueError("Each method may appear once")
    started, fingerprint = now(), manifest.fingerprint()
    records = []
    for scenario in sorted(manifest.scenarios, key=lambda s: s.scenario_id):
        try:
            inputs, problem = load(scenario), None
            if not _matches(scenario, inputs):
                inputs, problem = None, "input_mismatch"
        except Exception:
            inputs, problem = None, "input_unavailable"
        verified = _verified_components(inputs) if inputs else None
        for method in methods:
            latency = None
            if inputs is None:
                out = MethodOutput(status="failed", predicted=None, errors=(problem,))
            else:
                before = clock()
                try:
                    out = method.run(inputs)
                except Exception:
                    out = MethodOutput(
                        status="failed", predicted=None, errors=("method_exception",)
                    )
                latency = round((clock() - before) * 1000, 3)
            truth = scenario.impacted_components
            said = out.predicted
            counts = None
            if truth is not None and said is not None:
                counts = m.confusion(said, truth)
            unsupported = None
            if said is not None and verified is not None:
                unsupported = tuple(sorted(set(said) - verified))
            records.append(
                Record(
                    harness_version=HARNESS_VERSION,
                    run_id=run_id,
                    run_timestamp=started,
                    code_version=code_version,
                    manifest_id=manifest.manifest_id,
                    manifest_version=manifest.version,
                    manifest_fingerprint=fingerprint,
                    split=manifest.split,
                    synthetic=manifest.synthetic,
                    mock_model=method.mock,
                    method_id=method.method_id,
                    prompt_version=method.prompt_version,
                    rules_version=out.rules_version,
                    workflow_version=out.workflow_version,
                    analysis_id=inputs.request.identity.analysis_id if inputs else None,
                    scenario_id=scenario.scenario_id,
                    repository_id=scenario.repository_id,
                    base_commit=scenario.base_commit,
                    target_commit=scenario.target_commit,
                    category=scenario.category,
                    ground_truth=None if truth is None else tuple(sorted(truth)),
                    predicted=said,
                    unsupported=unsupported,
                    counts=counts,
                    precision=m.precision(counts) if counts else None,
                    recall=m.recall(counts) if counts else None,
                    f1=m.f1(counts) if counts else None,
                    status=out.status,
                    errors=out.errors,
                    risk_reported=out.risk_reported,
                    score=out.score,
                    claims_checked=out.claims_checked,
                    claims_rejected=out.claims_rejected,
                    latency_ms=latency,
                    calls=out.calls,
                )
            )
    return sorted(records, key=lambda r: (r.method_id, r.scenario_id))


def summarise(records: Sequence[Record]) -> list[Summary]:
    """One summary per method. Records from different data are never pooled."""
    if len({(r.manifest_fingerprint, r.split, r.synthetic) for r in records}) > 1:
        raise ValueError("Records from different manifests cannot be combined")
    keys = [(r.method_id, r.scenario_id) for r in records]
    if len(keys) != len(set(keys)):
        raise ValueError("A scenario appears twice for one method")
    found = []
    for method_id in sorted({r.method_id for r in records}):
        rows = [r for r in records if r.method_id == method_id]
        scored = [r for r in rows if r.counts is not None]
        pooled = None
        if scored:
            pooled = m.Counts(
                tp=sum(r.counts.tp for r in scored),
                fp=sum(r.counts.fp for r in scored),
                fn=sum(r.counts.fn for r in scored),
            )
        # A run with truth but no prediction found none of it.
        lost = sum(
            len(r.ground_truth)
            for r in rows
            if r.ground_truth is not None and r.predicted is None
        )
        labelled = any(r.ground_truth is not None for r in rows)
        hit = pooled.tp if pooled else 0
        wanted = (pooled.tp + pooled.fn if pooled else 0) + lost
        judged = [r for r in rows if r.unsupported is not None]
        claims = [r for r in rows if r.claims_checked is not None]
        with_risk = [r for r in rows if r.risk_reported]
        latency = [r.latency_ms for r in rows if r.latency_ms is not None]
        measured = all(r.calls is not None for r in rows)
        calls = [c for r in rows if r.calls is not None for c in r.calls]

        def tokens(name):
            return m.total([getattr(c, name) for c in calls]) if measured else None

        found.append(
            Summary(
                method_id=method_id,
                mock_model=any(r.mock_model for r in rows),
                synthetic=rows[0].synthetic,
                split=rows[0].split,
                runs=len(rows),
                scored_runs=len(scored),
                runs_without_ground_truth=sum(r.ground_truth is None for r in rows),
                runs_without_prediction=sum(r.predicted is None for r in rows),
                tp=pooled.tp if pooled else None,
                fp=pooled.fp if pooled else None,
                fn=pooled.fn if pooled else None,
                micro_precision=m.precision(pooled) if pooled else None,
                micro_recall=m.recall(pooled) if pooled else None,
                micro_f1=m.f1(pooled) if pooled else None,
                macro_precision=m.mean(r.precision for r in scored),
                macro_recall=m.mean(r.recall for r in scored),
                macro_f1=m.mean(r.f1 for r in scored),
                macro_precision_runs=sum(r.precision is not None for r in scored),
                macro_recall_runs=sum(r.recall is not None for r in scored),
                recall_counting_failures_as_missed=(
                    m.ratio(hit, wanted) if labelled else None
                ),
                predictions=sum(len(r.predicted or ()) for r in rows),
                unsupported_finding_rate=m.ratio(
                    sum(len(r.unsupported) for r in judged),
                    sum(len(r.predicted) for r in judged),
                ),
                rejected_claim_rate=m.ratio(
                    sum(r.claims_rejected for r in claims),
                    sum(r.claims_checked for r in claims),
                ),
                partial_rate=m.ratio(sum(r.status == "partial" for r in rows), len(rows)),
                failed_rate=m.ratio(sum(r.status == "failed" for r in rows), len(rows)),
                unknown_risk_rate=m.ratio(
                    sum(r.score is None for r in with_risk), len(with_risk)
                ),
                median_latency_ms=m.median(latency),
                p95_latency_ms=m.p95(latency),
                model_requests=len(calls) if measured else None,
                fallback_requests=(
                    sum(c.fallback for c in calls) if measured else None
                ),
                input_tokens_estimated=tokens("input_tokens_estimated"),
                input_tokens_reported=tokens("input_tokens_reported"),
                output_tokens_reported=tokens("output_tokens_reported"),
            )
        )
    return found


def _cell(value):
    """Empty means not measured. Lists become JSON; text cannot start a formula."""
    if value is None:
        return ""
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True)
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_results(folder, records: Sequence[Record]) -> None:
    """``results.json`` (everything), ``records.csv`` and ``summary.csv``."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    tables = {"records": records, "summary": summarise(records)}
    data = {
        name: [row.model_dump(mode="json") for row in rows]
        for name, rows in tables.items()
    }
    (folder / "results.json").write_text(
        json.dumps(data, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    for name, model in (("records", Record), ("summary", Summary)):
        path = folder / f"{name}.csv"
        with open(path, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle, list(model.model_fields), lineterminator="\n"
            )
            writer.writeheader()
            for row in data[name]:
                writer.writerow({k: _cell(v) for k, v in row.items()})
