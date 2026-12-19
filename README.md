# ChangeGuard

Explore how a change can propagate from a provider to its consumers. This single-user prototype compares two Git snapshots without executing the submitted application.

## Start from a GitHub clone

Install Git, Python 3.12 and Node.js 22. In Windows PowerShell run the following from the repository root. The compiled dashboard is generated locally, so build it before starting FastAPI.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd frontend
npm.cmd ci
npm.cmd run build
cd ..
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

On macOS or Linux replace `py -3.12` with `python3.12`, use `.venv/bin/python` and replace `npm.cmd` with `npm`. Open http://127.0.0.1:8000/ or http://127.0.0.1:8000/docs for the API.

**Upgrading from the ZIP** — Stop the old server and back up the workspace. Set CHANGEGUARD_WORKSPACE_ROOT in .env to the absolute path of the old workspace including runs.db and the clone folders with their hidden .git directories. Reanalyze older comparisons to populate new fields. Keep .env and workspace out of Git.

## Try the dashboard

1. Choose **HTTP cascade demo**. Payment renames a field, Order still reads the old key, and Notification calls Order. Inventory has no detected link. Inspect Service cascade for the base and target evidence. These are static fixtures.
2. Open **Architecture**. Arrows point from provider to consumer. Select Order to simulate an outage. The graph highlights Notification and leaves the stored comparison unchanged. Reset the simulation to restore the changed endpoints. Blast radius counts reachable endpoints beyond the starting set, including paths beyond the eight-hop explanation cutoff.
3. Try **Checkout demo** for the import graph and ranked tests. AI & risk lists linked tests ordered by shortest dependency distance. The project's regression test runs only its own fixture.
4. Use **Add repository** for a small public HTTPS github.com project with at least two commits. The first run uses static mode. Switch branches, load 60 older commits at a time, or choose **Refresh pushes**. A new tip selects the prior tip as the base. Picking another target defaults to its first parent. Select **Analyze changes** to compare the chosen range.
5. Under **Linked services**, optionally include up to three other saved repositories. Refresh each first. The analyzer holds their locally cached default branch snapshots fixed on both sides of the comparison and records their hashes. Linked files are prefixed by repository ID. Links participate in HTTP matching only.
6. **History** groups runs for the selected GitHub project, including earlier clones and all branches. Scores show a delta when both adjacent runs have scores. Inspect the commit pairs before comparing different branches. **Export report** saves the analysis as JSON.

## File impact and repository views

After updating, install the new Python dependencies, rebuild the dashboard and restart the API. Open saved runs from History and click Analyze changes to regenerate any legacy report. Opening a saved report restores its actual commit range. Changed files counts all Git changes. The direct and indirect cards count additional files, excluding those already changed. An edge between two changed files is still shown. Risk can remain unknown even with a populated graph.

Impact map shows changed and affected files. Repository shows the indexed target snapshot including isolated files, and opens by default for documentation-only comparisons. Larger graphs start focused on the most imported module. Pick a file to explore callers and dependencies with line evidence, or select Show all. These are possible source dependencies. A React Native import alone cannot establish a failed API request.

Tree-sitter reads static imports, re-exports, literal require and dynamic import calls. Resolution uses relative paths, directory index files, and paths/baseUrl in the nearest tsconfig.json or jsconfig.json with simple JSON syntax. Extended configs, Metro platform-specific resolution, implicit Expo Router links, workspace packages and computed module names can be missed. Inspect limitations in AI & risk. Generated directories are skipped. Configuration files inform resolution but do not count as source nodes.

## Optional GitHub automation

Manual refresh needs no webhook. For automatic reports import the repository first and set GITHUB_WEBHOOK_SECRET in .env to a strong random value, then restart the backend. Use a trusted HTTPS reverse proxy that forwards only POST /webhooks/github to the local receiver. Never expose the rest of this unauthenticated application to the internet.

In the source repository's GitHub webhook settings configure that HTTPS endpoint, application/json, the same secret, and push and pull request events. Check the delivery result and reopen History. The receiver verifies HMAC-SHA256 and deduplicates identical payloads in SQLite. It accepts payloads up to 2 MB. A 202 acknowledges receipt, not job success. Runs stay local. No GitHub comments or checks are posted.

Branch pushes compare before/after. A new branch compares the tip with its first parent when available. Deleted branches and tags are ignored. PR opened, synchronize, reopened and ready_for_review events fetch the PR head and compare the merge base to the event head. Unreachable commits and missing parents can fail. Automation always uses static analysis with no linked repositories. Keep a single backend process running. Interrupted jobs require a manual comparison.

## Runtime evidence and coverage

Architecture accepts a local OTLP JSON trace file up to 10 MB. It reads resourceSpans, scopeSpans, traceId, spanId, parentSpanId, http.route and http.request.method or http.method in the browser. Matching ancestor and child endpoints highlight a possible call relationship. Trace data is never uploaded or persisted. Matching a call does not establish that a failure occurred.

Python analysis covers literal HTTP decorators, annotated function parameters, simple dictionary returns, primitive literal type changes and direct chained field reads. Experimental JavaScript and TypeScript support recognizes simple Express app/router handlers, literal Axios calls and single-argument GET fetch calls by text pattern. It can misattribute unrelated calls. At most 350 scripts up to 250 KB each are indexed per snapshot. Import tracing and test selection also support local JS, JSX, TS and TSX modules. Host names are evidence, but matching uses method and literal route. Duplicate routes are skipped. Dynamic URLs, nested models, Java, queues and infrastructure routing are outside current coverage. Up to 200 cascade explanations are emitted. Unknown risk means insufficient evidence.

## Demo and models

* Static mode works without an API key.
* For Ollama, start the local Ollama application, pull a local model such as `ollama pull qwen2.5-coder:7b`, then check `ollama list`. Refresh ChangeGuard, select the installed ollama/ model and compare demo commits. The backend uses 127.0.0.1 port 11434. Use a local model with structured JSON support.
* For optional Gemini, copy .env.example to .env, set GOOGLE_API_KEY and GEMINI_MODEL to a supported model ID and restart. Keep secrets out of chat and Git. Consent sends the diff and selected evidence including linked contract details to Google. Use approved public code only. Keyword filtering cannot detect every secret. Large inputs or invalid model output can leave a partial report. There is no automatic cloud fallback.

For your own comparison choose a small public HTTPS github.com repository with at least two commits. Branches use remote-tracking refs with 60 commits per page. The API now returns repository_id and name on registration. POST /diff retains raw Git status lines. POST /analysis returns a job id. Poll GET /analysis/{id} or filter history via GET /analysis?repository_id=YOUR_ID. Renames carry old_path and new_path, deletions have null new_path. Git may classify extensive rewrites as separate deletions and additions.

## Interpretation and scope

NetworkX traces a shortest path from changed indexed files through imports and candidate literal HTTP routes in each Git tree, up to eight hops. Base evidence can explain deleted dependencies. Dynamic imports, ambiguous routes, package layouts and indirect runtime behavior may escape detection. Limits are 350 Python files per snapshot and 250 KB each. Diffs shown in reports are capped at 120,000 characters.

The illustrative score uses 40% dependency reach, 35% compatibility and 25% test gap. Reach counts each direct dependent once and indirect dependent half, divided by unchanged indexed files. Compatibility is 90 for a detected contract warning or missing literal dictionary return key in an existing file, otherwise unknown. Test gap is zero for a linked target test and 100 if conventionally named tests exist but none link. Missing test inventory, incomplete parsing or missing factors withhold the total. An empty diff scores zero. Medium starts at 40 and high at 70. These are uncalibrated heuristics. A linked test does not prove coverage.

LangGraph runs three model roles for code, impact and advice with deterministic evidence and scoring steps. Citation checks verify paths and references only. Review text for unsupported conclusions. History and cloned repositories persist under workspace. Keep this single-user prototype on localhost. It lacks authentication, disk quotas, job recovery and production isolation.

## Development

Run `python -m pytest -q` in the environment. To rebuild after UI changes, use Node 22, change into frontend, then run `npm.cmd ci` and `npm.cmd run build` on Windows or use npm on other platforms. Restart the server. frontend/dist is ignored by Git.
