# ChangeGuard --- Project Context & Member 3 Copilot Guide

**Purpose:** This document gives GitHub Copilot the full project
context, explains each teammate's ownership, defines the boundaries
between modules, and lists Member 3's implementation tasks. Read this
before generating or modifying code. The goal is to prevent overlapping
implementations.

------------------------------------------------------------------------

## 1. What is ChangeGuard?

ChangeGuard is a research prototype for **software change impact
analysis**. When a developer changes code, that change may affect other
functions, APIs, modules, or services that depend on it. Some effects
are direct; others cascade through dependencies.

A developer provides: - A source-code repository. - A base Git commit. -
A target Git commit.

ChangeGuard analyses the changes between those commits and produces a
report showing: - What files changed. - Which components or services may
be affected. - What dependency evidence supports the predicted impact. -
A risk assessment and explanation. - Recommended tests or checks before
merging/deploying.

**Initial scope:** Python repositories and a small Python microservice
demonstration application. This is a prototype, not a production
deployment platform. It does not automatically deploy or repair code,
and it cannot guarantee detection of every runtime dependency.

### Example

The Payment service changes an API response field from `amount` to
`total_amount`. The Order service may still expect `amount`. ChangeGuard
should identify the changed code, inspect dependencies, flag the Order
service as potentially affected, and recommend relevant tests.

### High-level workflow

``` text
Developer selects repository + base commit + target commit
                         |
                         v
                Member 3: FastAPI backend
                         |
                         v
              Member 3: Git diff extraction
                         |
                         v
             Member 2: Dependency analysis
                         |
                         v
               Member 1: AI risk analysis
                         |
                         v
             Member 3: Combined API report
                         |
                         v
               Member 4: React dashboard
```

------------------------------------------------------------------------

## 2. Four team members and strict ownership boundaries

### Member 1 --- Agentic AI and risk analysis

**Owns the AI reasoning layer.**

Responsibilities: - Implement the AI agents and workflow using
LangGraph. - Configure the LLM provider, such as Gemini API or a
suitable local model. - Design prompts, agent tools and workflow
transitions. - Accept the Git diff and dependency report as inputs. -
Produce a structured change summary, risk score/level, evidence,
recommendations and suggested tests. - Validate model outputs within the
AI module. - Evaluate the multi-agent approach against a single-LLM
baseline.

**Does NOT own:** Git cloning/diff extraction, FastAPI routes, AST
parsing, NetworkX graph algorithms, SQLite history, or React UI.

**Handoff to Member 3:** A documented callable Python function or
service endpoint that accepts a diff and dependency report and returns a
structured AI risk report.

### Member 2 --- Static analysis and knowledge graph

**Owns code parsing and dependency relationships.**

Responsibilities: - Parse supported Python files using Python AST and
related static-analysis methods. - Extract modules, functions, imports,
API routes and detectable service calls. - Construct the dependency
graph using NetworkX. - Implement direct and indirect impact
traversal. - Keep evidence for detected relationships, such as file
path, symbol and relationship type. - Report unresolved or unsupported
patterns instead of inventing dependencies. - Evaluate dependency
extraction and impact detection.

**Does NOT own:** Repository cloning, Git commit comparison, FastAPI
orchestration, AI prompts/agents, SQLite history, or React UI.

**Handoff to Member 3:** A documented callable Python function or
service endpoint that accepts a repository location and changed-file
list and returns a structured dependency-impact report.

### Member 3 --- Backend and repository integration (YOU)

**Owns the application backend and connects the other modules.**

Responsibilities: - Build and maintain the FastAPI backend. - Define API
request/response schemas in agreement with the team. - Accept repository
and commit-range requests from the frontend. - Clone/access repositories
in a controlled workspace. - Validate repository inputs and commit
references. - Extract Git diffs and changed-file metadata using
GitPython or an equivalent Git interface. - Call Member 2's
dependency-analysis interface. - Call Member 1's AI-analysis
interface. - Orchestrate the end-to-end analysis sequence. - Validate
module outputs at integration boundaries. - Store analysis metadata,
status and final reports in SQLite. - Expose endpoints for Member 4's
frontend. - Handle errors, timeouts, logging and backend integration
tests. - Build the small demo microservice application used for
controlled experiments, unless the team explicitly reallocates this
task. - Support reproducible experiments by recording commit IDs and
test outcomes. - Document backend setup and operation.

**Does NOT own:** AST parsing, graph construction/traversal, AI
agents/prompts/model reasoning/risk methodology, React components, or
graph visualization.

**Handoffs:** - Receives a dependency report from Member 2. - Receives
an AI risk report from Member 1. - Provides documented REST endpoints
and final response schemas to Member 4. - Provides repository diff data
and experiment support to the whole team.

### Member 4 --- Frontend and experimental evaluation

**Owns the user interface and research-result presentation.**

Responsibilities: - Build the React + TypeScript frontend. - Create
repository/commit input screens and analysis status views. - Display
changed files, affected components, risk summaries and
recommendations. - Visualize dependency relationships using React Flow
or an agreed graph library, using graph data returned by the backend. -
Display analysis history and detailed reports. - Build charts comparing
experimental results. - Lead presentation and interpretation of
evaluation results for the paper, with input from all members.

**Does NOT own:** FastAPI, Git operations, repository cloning, AST
parsing, NetworkX graph construction, or AI agents.

**Handoff to Member 3:** Frontend API requirements and feedback on
missing response fields. Member 4 should initially use mock JSON
matching the agreed API schema so UI work is not blocked.

------------------------------------------------------------------------

## 3. Ownership matrix

  -----------------------------------------------------------------------
  Component               Primary owner           Other members'
                                                  involvement
  ----------------------- ----------------------- -----------------------
  FastAPI app and routes  Member 3                M4 consumes API

  Shared API schemas      Member 3 coordinates    M1/M2/M4 agree on
                                                  fields

  Repository              Member 3                M1/M2 consume
  cloning/workspace                               repository data

  Git diff and changed    Member 3                M1/M2 consume output
  files                                           

  Python AST parsing      Member 2                M3 passes repository
                                                  location

  Dependency graph        Member 2                M3 calls graph
  construction                                    interface

  Direct/indirect impact  Member 2                M1 uses its report
  traversal                                       

  LangGraph agents and    Member 1                M3 calls AI interface
  prompts                                         

  AI risk assessment      Member 1                M3 validates/serves
                                                  result

  SQLite analysis history Member 3                M4 requests history

  React dashboard         Member 4                M3 provides API

  Graph UI visualization  Member 4                M2 provides graph data

  Demo microservice       Member 3, with team     All members use it
  application             support                 

  Cross-module            Member 3 coordinates    All members test their
  integration tests                               modules

  Experimental scenarios  All members             M3 helps manage
                                                  reproducible commits

  Result charts           Member 4                All members review

  Research paper          All members             Each writes their
                                                  technical section
  -----------------------------------------------------------------------

**Boundary rule:** If a feature belongs to another member, do not build
a second version. Ask for that member's public interface and integrate
it.

------------------------------------------------------------------------

## 4. Member 3's role in the complete application

Member 3 is the **backend orchestrator**, not the owner of every
algorithm.

The backend should: 1. Receive an analysis request. 2. Identify or clone
the requested repository into a controlled workspace. 3. Validate the
base and target commits. 4. Extract the Git diff and changed-file list.
5. Pass the repository location and changed files to Member 2. 6.
Receive and validate the dependency report. 7. Pass the diff and
dependency report to Member 1. 8. Receive and validate the AI risk
report. 9. Combine repository metadata, diff metadata, dependency report
and risk report. 10. Save the analysis and status. 11. Return the report
to Member 4's frontend.

The backend must not implement its own AST parser, graph traversal, LLM
agent or competing risk-scoring method.

------------------------------------------------------------------------

## 5. Shared module contracts

These are **proposed examples**, not existing implementations. Agree on
the final function names and schemas with the relevant member before
coding.

### A. Git change data --- Member 3 produces

``` json
{
  "repository_id": "repo_123",
  "repository_path": "workspace/repo_123",
  "base_commit": "abc123",
  "target_commit": "def456",
  "diff": "diff text...",
  "changed_files": ["services/payment/api.py"]
}
```

### B. Dependency report --- Member 2 produces

``` json
{
  "direct_impact": ["order-service"],
  "indirect_impact": ["notification-service"],
  "evidence": [
    {
      "source": "order-service",
      "target": "payment-service",
      "relationship": "calls",
      "file": "services/order/client.py"
    }
  ],
  "unresolved_dependencies": []
}
```

### C. AI risk report --- Member 1 produces

``` json
{
  "summary": "Payment API response field changed.",
  "risk_score": 72,
  "risk_level": "high",
  "evidence": [],
  "recommendations": [],
  "recommended_tests": []
}
```

### D. Final API report --- Member 3 serves

``` json
{
  "analysis_id": "analysis_001",
  "status": "completed",
  "repository": {
    "repository_id": "repo_123",
    "base_commit": "abc123",
    "target_commit": "def456"
  },
  "changed_files": ["services/payment/api.py"],
  "dependency_report": {},
  "risk_report": {}
}
```

Member 4 builds the UI against the final API response. Agree on exact
field names and types and encode them in Pydantic models. Do not assume
the illustrative risk score is a calibrated failure probability.

------------------------------------------------------------------------

## 6. Member 3's eight implementation phases

### Phase 1 --- Backend foundation (Week 1)

**Goal:** A running FastAPI app and agreed team boundaries.

Tasks: 1. Create/clone the shared ChangeGuard repository. 2. Set up a
Python virtual environment. 3. Install FastAPI, Uvicorn, GitPython,
Pydantic, Pytest and HTTPX. 4. Create the backend folder structure. 5.
Implement `GET /health`. 6. Add `.gitignore`, `.env.example` and README
setup steps. 7. Agree with Members 1 and 2 on their real module
interfaces.

**Deliverable:** Backend runs locally, `/health` works, and module
ownership/contracts are documented.

### Phase 2 --- Demo microservices (Week 2)

**Goal:** A small application with dependencies and tests for controlled
changes.

Create four simple Python services: - Order service - Payment service -
Inventory service - Notification service

Keep the flow small. For example, Order calls Payment and Inventory,
then triggers Notification after success. Implement and test actual HTTP
calls; do not only draw the relationships.

Tasks: 1. Implement simple service endpoints. 2. Configure
service-to-service URLs. 3. Add health endpoints. 4. Add a happy-path
integration test. 5. Commit a stable baseline. 6. Document how to run
services and tests.

**Deliverable:** Working demo services, passing baseline tests and a
known baseline commit.

**Team use:** Member 2 tests dependency extraction; Member 1 tests
change interpretation; Member 4 uses the service names and report
examples.

### Phase 3 --- Repository ingestion and Git diff (Week 3)

**Goal:** Compare two commits and extract changed files.

Tasks: 1. Implement a repository manager. 2. Clone into a controlled
workspace or reuse a registered repository. 3. Validate base and target
commit IDs. 4. Extract textual diff. 5. Extract changed file paths and
statuses. 6. Return a structured Git change result. 7. Test valid
commits, invalid commits, empty diffs and clone errors.

Starting example:

``` python
from git import Repo

repo = Repo("./sample-repository")
diff_text = repo.git.diff("BASE_COMMIT", "TARGET_COMMIT")
changed_files = repo.git.diff(
    "--name-only",
    "BASE_COMMIT",
    "TARGET_COMMIT"
).splitlines()
```

This is only a starting example. Add error handling and do not execute
repository code.

**Deliverable:** Tested repository and diff extraction.

**Handoffs:** Member 1 gets diff text; Member 2 gets repository location
and changed-file list; Member 4 gets repository metadata and status.

### Phase 4 --- Graph integration (Week 4)

**Goal:** Connect Member 2's actual graph module.

Tasks: 1. Obtain Member 2's public function or endpoint and schema. 2.
Pass repository location and changed files. 3. Validate the dependency
report. 4. Handle graph errors and unresolved dependencies. 5. Add
integration tests using a small fixture repository.

**Deliverable:** Backend can obtain a Git diff and dependency report.

### Phase 5 --- AI integration (Week 5)

**Goal:** Connect Member 1's actual AI workflow.

Tasks: 1. Obtain Member 1's public function or endpoint and schema. 2.
Pass the diff and dependency report. 3. Validate the AI risk report. 4.
Handle timeouts, provider errors and malformed output. 5. Add tests with
mocked AI output, then test the real workflow.

**Deliverable:** End-to-end backend analysis from Git commits to AI risk
report.

### Phase 6 --- API, database and frontend integration (Week 6)

**Goal:** Stable endpoints and saved reports.

Suggested endpoints:

  Method   Endpoint                    Purpose
  -------- --------------------------- ---------------------------
  GET      `/health`                   Backend status
  POST     `/repositories`             Register/clone repository
  POST     `/analysis`                 Start analysis
  GET      `/analysis/{analysis_id}`   Retrieve report/status
  GET      `/analysis`                 List analysis history

Tasks: 1. Finalize Pydantic request/response models. 2. Implement routes
that call the service layer. 3. Persist repository metadata and reports
in SQLite. 4. Add analysis IDs, statuses and timestamps. 5. Add logging
and useful error responses. 6. Give Member 4 endpoint docs and example
JSON. 7. Test success and failure paths.

**Deliverable:** Member 4 can use the real API instead of mock data.

### Phase 7 --- Research experiments (Week 7)

**Goal:** Support reproducible evaluation.

For each scenario record: - Scenario ID and change category. - Baseline
and modified commit IDs. - Predicted affected services. - Actual
integration-test failures. - Risk score and risk level. - Analysis
duration. - Token usage where available. - Errors and unresolved
dependencies.

Compare the agreed methods on the same scenarios: 1. Single-LLM
analysis. 2. Static dependency graph analysis. 3. Combined graph +
multi-agent analysis.

Keep scenarios consistent across methods. Separate tuning scenarios from
final evaluation scenarios.

**Deliverable:** Reproducible JSON/CSV experiment records for the team.

### Phase 8 --- Final integration and demo (Week 8)

Tasks: 1. Fix integration bugs. 2. Add Docker Compose if useful for a
repeatable local demo. 3. Verify setup from a clean clone. 4. Document
environment variables and endpoints. 5. Ensure no credentials are
committed. 6. Prepare a repeatable demo using known commits. 7. Write
the backend and experimental setup sections of the paper.

**Deliverable:** Reproducible application, backend docs and demo
workflow.

------------------------------------------------------------------------

## 7. Suggested repository structure and ownership

Agree this structure with the team before creating all folders.

``` text
ChangeGuard/
├── backend/
│   ├── main.py                    # M3: FastAPI app
│   ├── api/
│   │   ├── routes/                # M3: REST endpoints
│   │   └── schemas/               # M3 coordinates shared schemas
│   ├── services/
│   │   ├── repository_manager.py  # M3
│   │   ├── diff_service.py        # M3
│   │   └── analysis_service.py    # M3: orchestration
│   ├── integrations/
│   │   ├── graph_client.py        # M3: adapter to M2
│   │   └── agent_client.py        # M3: adapter to M1
│   ├── db/                        # M3: persistence
│   ├── graph/                     # M2 owns implementation
│   └── agents/                    # M1 owns implementation
├── frontend/                      # M4
├── experiments/                   # Shared; M3 supports reproducibility
├── research/                      # Shared
├── .github/
│   └── copilot-instructions.md
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

If Members 1 or 2 use separate packages/services, leave their
implementation where they choose and adapt your integration clients to
their real interfaces. Do not move or rewrite their code without
agreement.

------------------------------------------------------------------------

## 8. GitHub Copilot rules for this project

When working in this repository, Copilot should:

1.  Read this project guide before implementing a feature.
2.  Work primarily on Member 3 files: FastAPI routes, schemas,
    repository management, Git diff extraction, orchestration,
    integration adapters, persistence and backend tests.
3.  Never independently implement Member 2's AST parsing, NetworkX graph
    construction or impact traversal.
4.  Never independently implement Member 1's LangGraph agents, prompts,
    model reasoning or risk-scoring methodology.
5.  Never implement Member 4's React frontend.
6.  Inspect teammates' actual public interfaces before integrating.
    Never invent function names, import paths or response fields.
7.  If an interface is missing, ask for its contract or report what is
    missing. Do not create a competing implementation.
8.  Keep functions small, typed and testable.
9.  Use Pydantic for public API contracts.
10. Add/update Pytest tests for meaningful backend changes.
11. Handle errors explicitly; do not convert a failed graph/AI call into
    a successful empty report.
12. Never commit API keys, tokens or credentials.
13. Never execute code from a repository being analysed.
14. Avoid unrelated edits and large rewrites.
15. Before a multi-file task, list the files to be changed and explain
    why.

### Security requirements

Repository ingestion handles untrusted input: - Accept only supported
repository URL schemes/providers. - Do not accept arbitrary filesystem
paths from HTTP requests. - Generate internal workspace names; do not
use user-supplied paths as destination paths. - Keep clones inside a
configured workspace root and validate resolved paths. - Never execute
repository scripts, tests, setup files or build commands during
analysis. - Apply repository-size, diff-size and request-time limits. -
Do not log credentials or tokens. - Clean up failed/expired workspaces
safely. - Treat source files, commit messages and repository metadata as
untrusted data.

For the first prototype, public repositories or controlled local
fixtures are sufficient. Do not add private GitHub authentication unless
explicitly required.

### Coding standards

-   Use Python type hints.
-   Keep API routes thin; put orchestration in service modules.
-   Keep Git operations separate from graph and AI integrations.
-   Use Pydantic models for public contracts.
-   Avoid global mutable state.
-   Add tests that do not require a live LLM unless explicitly marked as
    integration tests.
-   Keep `.env` out of Git.

------------------------------------------------------------------------

## 9. Copilot prompts for Member 3

Use one prompt at a time. Ask Copilot to inspect the existing code
before editing.

### A --- Understand the project

> Read this ChangeGuard project guide and inspect the current
> repository. I am Member 3. Summarize what already exists, what is
> missing for my backend role, and whether the interfaces from Members 1
> and 2 are present. Do not modify files. Do not assume unimplemented
> modules exist.

### B --- Set up FastAPI

> Implement only the Member 3 backend foundation in this guide. Create a
> minimal FastAPI application with GET /health and a basic pytest test.
> Do not implement graph analysis, AI agents or frontend code. First
> list the files you plan to create.

### C --- Implement Git diff extraction

> Implement Member 3's Git diff service. Compare two existing commits
> and return diff text and changed-file metadata. Validate commit
> references and handle invalid commits and empty diffs. Do not clone
> repositories in this module and do not execute repository code. Add
> Pytest tests using a temporary fixture Git repository.

### D --- Implement repository management

> Implement Member 3's repository manager. Store clones under a
> configured workspace root, generate internal directory names, validate
> paths and handle failures. Do not execute code from cloned
> repositories. Do not add private GitHub authentication unless asked.

### E --- Integrate Member 2's graph module

> Inspect Member 2's actual graph implementation and identify its public
> interface and output schema. Implement or update only Member 3's graph
> adapter. Do not implement AST parsing, NetworkX graphs or impact
> traversal. If the graph module or contract is missing, stop and state
> exactly what is needed rather than inventing it.

### F --- Integrate Member 1's AI workflow

> Inspect Member 1's actual AI workflow and identify its public entry
> point, input schema and output schema. Implement or update only Member
> 3's AI adapter. Do not create agents, prompts, model calls or a
> separate risk-scoring algorithm. If the interface is missing, state
> what contract is required.

### G --- Orchestrate analysis

> Implement Member 3's analysis orchestration service. It should call
> repository/diff extraction, then Member 2's graph adapter, then Member
> 1's AI adapter, validate each result, save the final report and return
> a structured response. Keep graph and AI logic inside their owners'
> modules. Add tests with mocked adapters for success and failure cases.

### H --- Build API endpoints

> Implement the FastAPI endpoints defined in this guide using Pydantic
> request/response schemas. Keep routes thin and call the existing
> service layer. Do not change graph or agent implementations. Add HTTPX
> tests for valid and invalid requests.

### I --- Add persistence

> Add SQLite persistence for repository metadata and analysis history.
> Store analysis ID, repository identifier, base commit, target commit,
> status, timestamps and final structured report. Keep database
> operations separate from routes. Add tests for create, retrieve and
> list operations.

### J --- Review security and integration

> Review the Member 3 backend for untrusted repository handling, path
> traversal, command injection, accidental execution of repository code,
> oversized diffs, timeouts, secret exposure, malformed module responses
> and swallowed errors. Report findings with file/function references
> and severity. Do not modify files until I approve a fix plan.

### K --- Explain code for project viva

> Explain this Member 3 backend module in beginner-friendly terms.
> Describe its purpose in ChangeGuard, inputs and outputs, key
> functions, how it connects to Members 1, 2 and 4, and likely viva
> questions. Do not claim it implements graph algorithms or AI reasoning
> unless that code is actually present.

------------------------------------------------------------------------

## 10. First seven working sessions

**Session 1** - Confirm the shared repository arrangement. - Read this
guide with the team. - Agree on module ownership and proposed
contracts. - Create the backend folder and Python environment.

**Session 2** - Install FastAPI, Uvicorn, GitPython, Pydantic, Pytest
and HTTPX. - Implement `/health`. - Run the server and open `/docs`.

**Session 3** - Design the repository manager and diff service. - Ask
the team for a small fixture repository with two commits. - Write tests
for diff extraction.

**Session 4** - Extract changed file names and diff text. - Test invalid
commit IDs and empty diffs. - Push the feature branch.

**Session 5** - Start the demo microservices. - Implement one
service-to-service workflow. - Add a passing integration test. - Create
a stable baseline commit.

**Session 6** - Review Member 2's graph interface and Member 1's AI
interface. - Record their real input/output types in shared schemas. -
Do not write speculative adapters before contracts are agreed.

**Session 7** - Share endpoint plans and example JSON with Member 4. -
Ask Member 4 to confirm dashboard fields. - Open a pull request for
review.

------------------------------------------------------------------------

## 11. Member 3 definition of done

-   [ ] FastAPI starts using documented instructions.
-   [ ] `/health` returns a successful response.
-   [ ] Demo microservices run and baseline tests pass.
-   [ ] Repository ingestion validates inputs and handles failures.
-   [ ] Git diff extraction returns changed files and diff text.
-   [ ] Graph analysis calls Member 2's actual interface.
-   [ ] AI analysis calls Member 1's actual interface.
-   [ ] Final API responses use agreed Pydantic schemas.
-   [ ] Analysis history is persisted in SQLite.
-   [ ] Integration tests cover success and failure paths.
-   [ ] No credentials/API keys are committed.
-   [ ] Repository code is never executed during static analysis.
-   [ ] Member 4 can use the documented API.
-   [ ] A clean clone can run the demo using the README.

------------------------------------------------------------------------

## 12. First task --- give this to Copilot

> Read this entire ChangeGuard project guide. I am Member 3, responsible
> only for the backend, repository/Git integration, orchestration,
> persistence and backend tests. Member 1 owns AI agents and risk
> reasoning, Member 2 owns static analysis and the dependency graph, and
> Member 4 owns the frontend and experiment-result visualization. First
> inspect the current repository and tell me what already exists, what
> is missing for my role, and the smallest useful first task. Do not
> modify files yet.

**First implementation milestone:** Run FastAPI locally, open `/docs`,
and make `GET /health` return `{"status": "ok"}`. Then proceed to Git
diff extraction.
