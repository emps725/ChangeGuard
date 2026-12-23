# ChangeGuard — Member 1B: AI Orchestration, Risk Assessment and Validation

This document describes what Member 1B built, how to integrate it, and what it does not do.

> **Status in one paragraph.** The Member 1B library in [`backend/ai/`](backend/ai/) is implemented and tested offline with fake models, fake agents and fake consent. **It is not wired into the running application.** No real Gemini or Groq request has ever been made with it. An evaluation framework exists, but **no comparative experiment has been run**. The application as a whole is not complete, and no research claim has been tested.

## Contents

1. [Overview](#1-overview)
2. [Ownership boundaries](#2-ownership-boundaries)
3. [Implemented modules](#3-implemented-modules)
4. [Workflow architecture](#4-workflow-architecture)
5. [Risk calculation](#5-risk-calculation)
6. [Evidence validation](#6-evidence-validation)
7. [AI, model budgets and consent](#7-ai-model-budgets-and-consent)
8. [Backend integration](#8-backend-integration)
9. [Frontend report contract](#9-frontend-report-contract)
10. [Testing](#10-testing)
11. [Integration dependencies](#11-integration-dependencies)
12. [Explicit exclusions](#12-explicit-exclusions)
13. [Known limitations](#13-known-limitations)
14. [Research contribution](#14-research-contribution)
15. [Integration checklist](#15-integration-checklist)

## 1. Overview

ChangeGuard compares two Git snapshots of a repository and explains how a change might propagate from a provider to its consumers, without running the submitted code. See [README.md](README.md) for the existing application.

Member 1B's part takes the analysis the application already produces and adds:

- a fixed multi-stage workflow (LangGraph);
- mechanical checks that drop findings the source and graph do not support;
- a deterministic risk score;
- recommendations, with or without a model;
- source-checked, conditional explanations of removed return fields;
- an explanation of the score and what stays uncertain;
- an offline evaluation framework;
- strict limits on model requests, and consent enforcement;
- an allowlisted report that is safe to show to a user.

It is a **parallel review path**. The existing pipeline in `backend/agents.py` and `backend/main.py` is unchanged and still produces what the application shows today.

## 2. Ownership boundaries

| Member | Owns | Relationship to Member 1B |
|---|---|---|
| **1A** | Gemini and Groq adapters, Code Analysis Agent, Dependency Analysis Agent, prompts and models | 1B calls them through injected interfaces. **Not delivered to 1B yet.** |
| **1B** | Orchestration, shared state, evidence validation, risk scoring, Risk Assessment Agent, budgets, failure handling, consent enforcement, public report | This document |
| **2** | Parsing, dependency extraction, knowledge graph, traversal, cascades, impact ranking | 1B consumes a `DependencyInput` built from today's record. Knowledge-graph integration is **blocked**. |
| **3** | API, Git ingestion, source reader, storage, history, consent capture, flags | 1B needs a reader, a call site and a consent source |
| **4** | UI, visualization, presentation | 1B supplies a report schema and samples |

## 3. Implemented modules

All in `backend/ai/`. Models are Pydantic v2, frozen, with unknown fields rejected.

| File | Responsibility | Main public names |
|---|---|---|
| [`contracts.py`](backend/ai/contracts.py) | Internal data types and converters from today's record | `AnalysisIdentity`, `DependencyInput`, `EvidenceRef`, `DependencyFinding`, `RiskResult`, `AnalysisReport`, `ErrorKind`, `*_from_legacy` |
| [`state.py`](backend/ai/state.py) | Shared LangGraph state | `WorkflowState`, `initial_state` |
| [`evidence_validator.py`](backend/ai/evidence_validator.py) | Checks claims against source and graph | `SnapshotReader`, `SnapshotUnavailable`, `GraphAdapter`, `validate_evidence`, `validate_findings`, `validate_code_findings`, `check_field_use` |
| [`risk_calculator.py`](backend/ai/risk_calculator.py) | Deterministic score | `calculate_risk`, `combine`, `RiskRules`, `V1`, `LEGACY_COMPATIBILITY_90` |
| [`risk_agent.py`](backend/ai/risk_agent.py) | Recommendations and report wording | `assess_risk`, `ModelCall`, `ModelReply`, `ModelError`, `Origin` |
| [`workflow.py`](backend/ai/workflow.py) | Orchestration, model gateway, budgets, final check | `run_workflow`, `WorkflowRequest`, `WorkflowResult`, `Provider`, `Budget`, `configured_providers` |
| [`consent.py`](backend/ai/consent.py) | Per-request authorization | `ConsentGrant`, `ConsentSource`, `authorized` |
| [`legacy_input.py`](backend/ai/legacy_input.py) | Turns a worker record into a request | `request_from_record`, `Notice`, `Refusal` |
| [`report_view.py`](backend/ai/report_view.py) | Public report projection | `public_report`, `PublicReport` |
| [`service.py`](backend/ai/service.py) | **The backend entry point** | `review_record`, `ReviewResult`, `Reason` |
| [`evaluation/`](backend/ai/evaluation/) | Offline experiments; not imported by the review path | `Manifest`, `Method`, `evaluate`, `summarise`, `write_results` |

These interfaces are **Member 1B's proposals**. They are implemented and tested, but the other members have not confirmed them.

## 4. Workflow architecture

```mermaid
flowchart TD
    R[Worker record] --> L[legacy_input]
    L --> A[validate_input]
    A -->|inconsistent input| G
    A --> B[code_analysis<br/>Member 1A agent]
    B --> C[dependency_analysis<br/>Member 1A agent]
    C --> D[evidence_validation]
    D --> E[risk_calculation]
    E --> F[risk_assessment<br/>Risk Assessment Agent]
    F --> G[final_validation]
    G --> P[report_view.public_report]
```

The stages run in this order, one after another. Without AI the two agent stages are skipped.

**Shared state.** `WorkflowState` holds the identity, changes, diff and dependency input, one key per stage output, and three append-only lists (`executions`, `errors`, `limitations`). LangSmith tracing is switched off around the run so state is not sent to a hosted service.

**Agents.** An agent is `agent(context, model)`. `context` is a bounded, read-only `AgentContext` (diff cut at 6,000 characters, at most 40 candidates and 40 evidence references). `model` is the only route to a provider. The dependency agent also receives the code agent's findings that passed validation.

### Raw, validated and published claims

| Stage | What it is | Where it goes |
|---|---|---|
| **Raw** | Whatever an agent or the stored record asserts | Never shown |
| **Validated** | Checked by Python against source and graph. A failure is kept for audit. | `WorkflowResult`, which is internal |
| **Published** | Fixed wording built from validated data | `PublicReport` |

**Published findings (which components are listed) come from the static graph only.** Agent graph findings are validated (failures go to `rejected_claims`) but are not merged in. What a verified claim can add is an explanation of a listed component.

### Field claims

| Claim | Proposed by | Must show | Published as |
|---|---|---|---|
| `FieldRemovalClaim` | Code agent, or the record's `removed_fields` | The named function returned the key before and no longer does, citing a base-commit line inside it | "No longer returns ...; no break is claimed" |
| `FieldUseClaim` | Dependency agent, or a supplied claim | The removal, a **direct** graph dependent, and a read of the key on the stated line | "Possible break", plus actions and a proposed test |

A verified use is only **conditional**: a matching key name and a graph edge do not prove that the value read came from the provider, or that anything fails at runtime. Unreadable source publishes nothing. Rejected claims go to `rejected_field_claims`; the report shows a count or a fixed sentence. Record-derived removals are checked with AI off too.

The agent fields `CodeAnalysisResult.removed_fields` and `DependencyAnalysisResult.field_uses` (at most 10 each) are **Member 1B's proposal; Member 1A has not approved them** and no real agent has produced them.

**Risk Assessment Agent.** All published text is generated in code from validated data. A model may only pick from fixed follow-up actions and test types for validated components. Its prose is checked and kept aside, never published. It receives the score as context and its response schema has no score field. With no model, rule-based suggestions are produced.

**Final validation.** The last stage re-reads the source for every field claim and re-derives the score, wording, mechanisms and allowed suggestions from validated data. Anything that differs is withheld and the report becomes `partial`. This detects changes made after generation; it cannot detect a mistake in the generator or wrong upstream data.

| Workflow status | Meaning |
|---|---|
| `completed` | No stage failed. The score may still be unknown. |
| `partial` | Something failed or could not be verified; see `limitations` and `messages`. |
| `failed` | Inputs were inconsistent or the score rested on rejected evidence. |

## 5. Risk calculation

```
R = 0.40 * D + 0.35 * C + 0.25 * T        (each factor 0–100)
```

Scoring policy version **`v1`**. The score is a heuristic for ordering review work, **not** a probability of failure, and it is not calibrated.

| Factor | Definition under `v1` |
|---|---|
| **D** dependency | `100 * min(1, (1.0 * direct + 0.5 * indirect) / eligible)` over affected, unchanged components |
| **C** compatibility | 100 confirmed static incompatibility; 60 conditional incompatibility; 0 demonstrated compatible. The highest class wins. |
| **T** testing gap | Share of impacted components with no discovered test mapped to them |

| Level | Score |
|---|---|
| `high` | 70 or more |
| `medium` | 40 to below 70 |
| `low` | below 40 |
| `unknown` | any factor unknown |

**Unknown handling.** An unknown factor is `null`, never zero, and then `score` is `null`. Factors become unknown when, for example:

- the dependency analysis is unavailable;
- a parse gap could affect the changed or affected files, or changed source files are outside the analysis;
- an affected component has no graph evidence, or traversal reached its depth limit of 8;
- there is no deterministic compatibility evidence (no warning is not proof of compatibility);
- no test was discovered to map, or coverage information is incomplete.

An **empty diff** is the one special case: all factors are 0 and the level is `low`.

`compatibility_from_legacy` confirms an incompatibility only when an HTTP cascade shows a caller still using what was removed. A removed Python return key is classed as conditional (60).

A second rule set, `LEGACY_COMPATIBILITY_90` (version `legacy-compat-90`), reproduces the existing app's compatibility value of 90. The workflow uses `v1` only. See [B-007](#b-007-open).

## 6. Evidence validation

Nothing here runs analyzed code or calls a model. Source text comes only from the injected `SnapshotReader`.

**Source evidence.** A reference must belong to the base or target commit, name an existing file, lie within its line range and match its snippet.

**Dependency evidence.** An impact path must start at a changed file, use only existing nodes and allowed edge kinds (`import`, `module import`, `HTTP route candidate`), point **provider → consumer**, contain no cycle, and have each hop backed by a line in that hop's consumer.

| Verdict | Meaning | Published? |
|---|---|---|
| `supported` | A changed file whose change the snapshots confirm | Yes |
| `conditional` | A dependent reachable in the static graph; runtime behaviour not verified | Yes |
| `unresolved` | Cannot be verified (no evidence, unreadable source, not in graph) | No |
| `rejected` | Contradicted (invented file or ID, wrong commit, wrong line, broken or forged path) | No |

Consequences to know:

- **Without a reader, no finding can be verified.** A record with findings or compatibility evidence then comes out `partial` or `failed`.
- **Validation is structural, not semantic.** A line that exists and matches does not prove that the change breaks anything. Prose is never accepted as evidence.
- **Field checks** work on Python literal dictionary keys only. A consumer line must be supplied by an agent or a caller; nothing here discovers it.
- A test result is reported only from a `TestExecutionRecord` passed to `run_workflow`. `review_record` passes none, so its reports never contain observed test results.

## 7. AI, model budgets and consent

**AI is off by default.** `run_workflow(..., ai_enabled=False)` and `review_record(record, reader)` make no model request.

| Control | Behaviour |
|---|---|
| Providers | At most two, in the order given. `configured_providers` puts Gemini first and Groq second unless configured otherwise. |
| Requests | At most **3 per analysis**, including fallbacks. Each agent gets one handle, good for one request plus its permitted fallback. |
| Tokens | 12,000 input and 3,000 output per analysis; 4,000 input and 1,000 output per request. Input is **estimated** at 3 characters per token. |
| Concurrency | One model request at a time per process |
| Retries | None. An adapter must declare `sdk_retries=0`. |
| Fallback | Only after `rate_limited` or `provider_unavailable` |
| Failure guard | After `auth`, `timeout` or `internal` (including any unknown exception), nothing more is sent for that analysis |
| Secret screen | A prompt that appears to contain a key, password or token is not sent |
| Keys | Member 1B code reads no API key. Keys belong inside the adapters. |

**Run metadata.** `WorkflowResult` carries `workflow_version`, `duration_ms` and, per request, stage, provider, configured model ID, the model ID the adapter reports (if any), fallback, error class, estimated and reported tokens and latency. Only the Risk Assessment Agent's prompt has a version (`risk-1`); the other prompts belong to Member 1A. The scoring-rule version is in the risk result. **None of this is persisted**, and `review_record` returns the public report only.

After a fallback the three requests can be used up before the Risk Assessment Agent runs; it then writes rule-based text.

### Consent

A request is sent only if a `ConsentSource` returns a `ConsentGrant` that:

- matches the analysis ID, repository ID and both commits;
- names the provider (**Groq must be listed separately from Gemini**);
- has not expired (timezone-aware `expires_at`) and is not revoked.

Consent is read again before **every** request, including fallback, and the first refusal is final for that analysis. API keys and configured providers never authorize anything. If consent cannot be read, nothing is sent and the report is `partial`. A request already in flight cannot be recalled.

**Real revocation and expiry are unverified:** no consent service exists yet. Only the interface is tested.

## 8. Backend integration

```python
from backend.ai.service import review_record

result = review_record(record, reader)   # static review, no model
```

Call it once, after the worker has given the record its final status. The reader must be bound to that repository and commit pair and stay open until the call returns. The function does not change the record, store anything, set a timeout or retry, and it does not raise an `Exception` to the caller.

With AI (all four keyword arguments are required, otherwise the review is static):

```python
result = review_record(
    record,
    reader,
    consent=consent_source,          # Member 3
    providers=providers,             # Member 1A adapters wrapped in Provider
    code_agent=code_agent,           # Member 1A
    dependency_agent=dependency_agent,
)
```

A record whose `provider` is not `static`, or that already has `agents` results, has already used a model, so no second model run happens. A record without a `provider` key is treated as static.

**Record fields read**

| Group | Keys |
|---|---|
| Required | `status`, `id`, `repository_id`, `base_commit`, `target_commit` (40-character hashes), `files`, `diff` |
| Graph | `changed`, `nodes`, `edges`, `evidence`, `eligible`, `parse_complete`, `tests`, `test_count`, `limitations` |
| Compatibility | `contracts`, `cascades`, `removed_fields` |
| Optional | `diff_only`, `linked`, `provider`, `agents` |

Missing graph or compatibility data becomes "unknown" with a fixed limitation; it is never read as empty.

**`ReviewResult`**

| Field | Values |
|---|---|
| `status` | `completed`, `partial`, `failed` |
| `report` | a `PublicReport`, or `null` when nothing could be produced |
| `reason` | `null` when completed, otherwise `not_finished`, `analysis_failed`, `malformed_record`, `incomplete`, `review_failed`, `internal_error` |
| `message` | fixed wording, safe to show |

**Interfaces Member 3 provides**

```python
class SnapshotReader(Protocol):
    def read(self, commit: str, path: str) -> str | None:
        """File text; None if the path is certainly absent at that commit.
        Raise SnapshotUnavailable for anything else."""

class ConsentSource(Protocol):
    def current(self, identity: AnalysisIdentity) -> ConsentGrant | None: ...
```

Each review must run **once per analysis**: the three-request budget is per call. No route, storage or response envelope exists yet. Serve `ReviewResult`; **never serialize `WorkflowResult`**, which holds unverified model text and call records.

## 9. Frontend report contract

`PublicReport`, `schema_version` `"1"`. Every field is copied by name from validated data; there is no field for source snippets, model prose, rejected material or usage.

| Field | Contents |
|---|---|
| `analysis_id`, `repository_id`, `base_commit`, `target_commit` | Identity |
| `status` | `completed`, `partial`, `failed` |
| `summary` | Generated text, or `null` |
| `risk` | `null`, or `score` (nullable), `level`, `rules_version`, `factors`, `unknown_factors`, plus the explanation fields below |
| `findings` | `component_id`, `impact` (`changed`/`direct`/`indirect`), `support`, `path`, `evidence_ids` |
| `impacts` | Sentences describing **predicted** impact |
| `recommendations` | `text`, `origin` |
| `tests` | `kind` (`existing_discovered`/`proposed`), `name`, `test_file`, `origin` |
| `observed_test_results` | Empty means nothing is known, not that tests passed |
| `evidence` | `evidence_id`, `path`, `line`, `commit_side`, `provenance` (no source text) |
| `limitations`, `messages` | Fixed, safe wording |

**Explanation and uncertainty fields.** All are optional and `schema_version` is still `"1"`. A consumer that rejects unknown fields must update its schema.

| Field | Contents |
|---|---|
| `risk.contributions`, `weights`, `formula`, `basis` | How the score is built. Weights, formula and basis only for rules `v1`; basis only for known factors. |
| `risk.unknown_reasons` | Why a factor is unknown, reworded from a fixed list |
| `risk.evidence_ids` | Evidence cited by the calculation |
| `findings[].reason` | Built from the checked dependency path |
| `findings[].severity`, `severity_reason` | Always `unknown`: there is no approved per-finding rule. Show as "not rated", not "low". |
| `findings[].observation` | `changed_in_diff` or `predicted_not_observed` |
| `mechanisms` | `kind`, `status` (`conditional` or `removal_only`), `changed_path`, `function`, `field`, `consumer_path`, `consumer_line`, `line_source`, `evidence_ids`, `observed_at_runtime` (always `false`), `uncertainty` |
| `caveats` | `component_id`, `text` |
| `open_questions` | What is still unconfirmed; fixed wording |

| `origin` | Meaning |
|---|---|
| `model_assisted` | A model chose it from the allowed set |
| `rule_based` | Produced by rules |
| `discovered` | An existing test found in the repository (not run) |

Display guidance:

- `risk.score: null` means **unknown**. Never show it as zero.
- `completed` can have an unknown score.
- `partial` can have empty `messages` (for example a truncated diff), so show `limitations` too.
- File paths and component names come from the analyzed repository; escape them like any user content.

**Samples** are in [`tests/fixtures/public_reports/`](tests/fixtures/public_reports/), with [`schema.json`](tests/fixtures/public_reports/schema.json) and [`index.json`](tests/fixtures/public_reports/index.json). Their inputs are synthetic and their models fake. They show the inner report, not the `ReviewResult` wrapper.

`completed_low_risk`, `completed_high_risk`, `completed_model_assisted`, `verified_field_use`, `unknown_score`, `partial_missing_evidence`, `partial_provider_failure`, `ai_disabled`, `ai_consent_denied`, `oversized_repository`, `truncated_diff`, `b007_score_discrepancy`

Regenerate after a deliberate change:

```powershell
.\.venv\Scripts\python.exe -m tests.report_fixtures
```

## 10. Testing

Set up as in [README.md](README.md), then from the repository root in PowerShell. The first two lines stop tests from loading `.env` and keep test data out of your workspace; they stay set for that PowerShell window.

```powershell
$env:PYTHON_DOTENV_DISABLED = "1"
$env:CHANGEGUARD_WORKSPACE_ROOT = "$env:TEMP\changeguard-test-workspace"
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider tests
```

Result on 2026-12-23: **739 passed, 70 skipped, 0 failed** (whole `tests/` folder, including tests that existed before Member 1B's work). Verified with Python 3.13.6, pytest 8.3.4, pydantic 2.14.4, LangGraph 1.3.5 and python-dotenv 1.2.4. Python 3.12, which the root README names, was not verified.

**The 70 skipped tests are not passes.** They need components that do not exist here:

| Skipped | Needs | Enable with |
|---|---|---|
| 38 | Real Gemini and Groq adapters | `CHANGEGUARD_PROVIDER_ADAPTERS=module:factory`, see [`tests/provider_contract.py`](tests/provider_contract.py) |
| 32 | Real source reader | `CHANGEGUARD_SNAPSHOT_READER=module:factory`, see [`tests/test_snapshot_reader_contract.py`](tests/test_snapshot_reader_contract.py) |

| Test file (`tests/`) | Covers |
|---|---|
| `test_ai_contracts.py` | Data types and converters |
| `test_risk_calculator.py` | Scoring and unknown handling |
| `test_evidence_validator.py`, `test_field_claims.py` | Source, path and claim checks |
| `test_report_explanation.py` | Explanation and uncertainty fields |
| `test_evaluation_metrics.py`, `test_evaluation_runner.py` | Evaluation framework, synthetic data only |
| `test_run_metadata.py` | Versions, model identity, duration |
| `test_risk_agent.py` | Recommendations and wording |
| `test_ai_workflow.py` | Orchestration, budgets, failures |
| `test_consent.py` | Authorization |
| `test_legacy_input.py`, `test_report_view.py`, `test_review_service.py` | Adapter, projection, entry point |
| `test_report_fixtures.py` | Sample reports |
| `test_end_to_end.py` | Record to public report; two cases use records from the real worker |
| `test_provider_acceptance.py`, `test_snapshot_reader_contract.py` | Contracts for Members 1A and 3 |

**What mocks cannot show.** Agents, providers, consent and most source reading are fakes. Passing says nothing about real model behaviour, quotas, token counts, latency, adapter timeouts, a real reader, or the quality of results.

## 11. Integration dependencies

| Member | Must provide |
|---|---|
| **1A** | Gemini and Groq adapters as `ModelCall(prompt, max_output_tokens) -> ModelReply`: one HTTP request per call, their own timeout and keys, output cap honoured, SDK retries off, every failure raised as `ModelError(kind)` (401/403 as `auth`). Code and Dependency agents as `agent(context, model)` returning `CodeAnalysisResult` and `DependencyAnalysisResult`, making at most one model call each. Approve (or revise) the two field-claim fields, supply prompt versions, and provide a `SingleLLMAgent` for evaluation methods A and C. |
| **2** | A graph interface for the knowledge graph, mappable to `DependencyInput` with provider → consumer edges, commit-specific evidence and an eligible count. Consumer reads of removed fields, if confirmed incompatibility is wanted for in-process calls. |
| **3** | An evaluation scenario loader and isolated test execution; commit-specific `SnapshotReader`; the call to `review_record`; storage and route for `ReviewResult`; a `ConsentSource` and consent capture that names every provider; feature flag; access control. |
| **4** | UI for the report, including unknown, partial, limitations, mechanisms and origin labels; evaluation coordination and charts. |
| **All** | Evaluation scenarios and observed ground truth, per [the data contract](backend/ai/evaluation/CONTRACT.md). |

## 12. Explicit exclusions

Member 1B did **not** implement:

- AST parsing for dependency discovery, or any new language support;
- knowledge graph construction, dependency extraction, graph traversal or impact ranking;
- the Git source reader;
- Gemini or Groq adapters, or the Code and Dependency Analysis Agents;
- backend endpoints, persistence, history, consent capture or feature flags;
- any frontend interface;
- changes to the existing scoring, pipeline or API.

(`evidence_validator.py` uses Python's `ast` module only to check a specific field claim in two files; it does not discover dependencies.)

## 13. Known limitations

### B-007 (OPEN)

`v1` and the existing application score the same conditional incompatibility differently. `v1` uses C = 60; the application uses 90.

| Case | `v1` review | Existing app |
|---|---|---|
| `demostore` fixture | 37.67 (`low`) | 48.17 (`medium`) |
| `b007_score_discrepancy` sample | 66.0 | 76.5 |

In the `demostore` case the change makes that fixture's own test fail, yet `v1` calls it low. Neither value is calibrated. The team has not decided; **`v1` should not replace the application's scoring until it does.** The report states the rules version and formula, but does not warn a user about this difference.

### Other limitations

- **Score and findings can disagree.** D is computed from the whole static graph, so it may count a component whose evidence was rejected and which is therefore not listed. The report states this.
- **Semantic validation is incomplete** (section 6).
- **Agents do not add components** (section 4). Rejected claims appear only as a count.
- **A same-named key read from another object passes the field check.** The report says data flow is unverified.
- **One model-chosen field action** for a consumer suppresses its other rule-based field actions.
- **Calculator file-and-line evidence is not re-checked**; `open_questions` says so.
- **`demonstrated_compatible` is never produced** from today's record, so many scores are unknown.
- **No per-analysis time limit and no cooldown across analyses.**
- **Final validation is limited** to detecting changes after generation.
- **An empty diff scores 0 `low`**; the report adds that this does not show the change is safe.
- **Linked repositories are excluded** from the review.
- **Provider behaviour is unverified:** timeouts, retries, output limits and error mapping depend on the adapters. A hung adapter or slow consent source would hold the single request slot.
- **Single process only.** The concurrency limit and budgets are not shared across processes or persisted.
- **With consent refused**, agent code still runs locally with its context; only its model handle is blocked. Code that calls a provider outside that handle escapes every control.
- **Skipped integration tests** (section 10).
- Some older tests import `backend.main`, which loads `.env`; keep `PYTHON_DOTENV_DISABLED=1`.

## 14. Research contribution and evaluation

The hypothesis is that evidence-grounded multi-agent collaboration with validation may improve impact prediction or reduce unsupported claims, compared with graph-only or single-model baselines. **It has not been tested: no real comparative experiment has been run, and no result exists.** The tests use invented scenarios and scripted models; they verify arithmetic and plumbing only.

| Method | What it is | Readiness |
|---|---|---|
| A | Single model, Git diff only | Interface only; needs Member 1A |
| B | Static graph candidates | Ready |
| C | Single model, diff and the same graph | Interface only; needs Member 1A |
| D | Multi-agent workflow with validation (the production workflow) | Tested with scripted agents |
| D without validator | Optional ablation: agent claims accepted unchecked | Experiment harness only; production validation has no off switch |

**Metrics**, by component (file path, changed files excluded): TP, FP, FN, precision, recall, F1 (pooled and per-scenario average), recall counting failed runs as missed, unsupported finding rate, rejected claim rate, partial, failed and unknown-score rates, median and p95 latency, model requests, fallbacks, and estimated and reported tokens. A zero denominator or unmeasured value is empty, never zero.

**Outputs:** `results.json`, `records.csv`, `summary.csv`, carrying manifest version and fingerprint, scenario and analysis IDs, commit hashes, ground truth, method, workflow and rules versions, models, prompt versions, timestamps and error classes. Development and held-out data are kept apart. Format: [CONTRACT.md](backend/ai/evaluation/CONTRACT.md); synthetic examples: [`tests/evaluation_scenarios/`](tests/evaluation_scenarios/).

Points that limit what a study can show:

- **D cannot discover components outside the supplied graph**, so its recall cannot exceed B's. Showing a recall gain from multiple agents would need a design change.
- **D's unsupported rate is zero by construction**, because "unsupported" is judged by its own validator. It is not accuracy.
- **Budgets differ:** A and C make one request (at most 4,000 input tokens), D up to three.
- Not provided: confidence intervals, automated repeated runs, test-recommendation recall, risk calibration.

## 15. Integration checklist

**Member 1A**
- [ ] Deliver adapters; run the acceptance tests with `CHANGEGUARD_PROVIDER_ADAPTERS` (all 38 must run and pass)
- [ ] Deliver both analysis agents against `AgentContext`
- [ ] Approve the field-claim fields; supply prompt versions and the single-model agent
- [ ] Confirm model names, limits and token accounting with an approved, budgeted live test

**Member 2**
- [ ] Publish the graph interface and confirm edge direction and evidence identifiers
- [ ] Say whether consumer field reads can be supplied

**Member 3**
- [ ] Deliver the reader; run the contract tests with `CHANGEGUARD_SNAPSHOT_READER` (all 32 must run and pass)
- [ ] Call `review_record` once per analysis; store and serve `ReviewResult` only, with access control
- [ ] Deliver the consent source and test real expiry and revocation
- [ ] Ask consent for every provider, including Groq

**Member 4**
- [ ] Render the sample reports, including every unknown and partial case
- [ ] Label recommendation origin and predicted impact clearly
- [ ] Review the optional explanation fields

**Team**
- [ ] Decide B-007 and the eligible population for D
- [ ] Confirm or revise the interfaces in this document
- [ ] Agree evaluation scenarios, ground truth and budgets
- [ ] Run a real end-to-end test before claiming compatibility
