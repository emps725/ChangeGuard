import Architecture from "./Architecture";
import { useState as state, useEffect as effect } from "react";
import { createRoot } from "react-dom/client";
import {
  ReactFlow,
  Background,
  Controls,
  Position,
  MarkerType,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { motion } from "motion/react";
import {
  ShieldCheck,
  GitBranch,
  History,
  Plus,
  FileCode2,
  Network,
  ArrowRight,
  Activity,
  ScanLine,
  X,
  ChevronRight,
  Download,
  Box,
} from "lucide-react";
import "./style.css";
async function api(path: string, body?: any) {
  const res = await fetch(
    "/" + path,
    body
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {},
  );
  const data = await res.json();
  if (!res.ok) throw Error(String(data.detail));
  return data;
}
const demo = {
  repository_id: "demostore",
  base_commit: "baseline",
  target_commit: "renamed",
};
function MapView({ r, pick, selected }) {
  const nodes = r.nodes.map((n, i) => {
    const siblings = r.nodes.filter((m) => m.column === n.column);
    const color =
      n.depth == null
        ? "#aed4ff"
        : n.depth === 0
          ? "#ff977e"
          : n.depth === 1
            ? "#c3a0ff"
            : "#7eddd6";
    return {
      id: n.id,
      position: {
        x: n.column * 234,
        y: (siblings.indexOf(n) - (siblings.length - 1) / 2) * 148,
      },
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
      style: {
        borderColor: color,
        boxShadow: selected === n.id ? "0 0 32px " + color + "55" : "none",
      },
      data: {
        label: (
          <motion.div
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: Math.min(0.1 * i, 1) }}
          >
            <div style={{ color }}>
              <FileCode2 size={16} />
              {n.depth == null
                ? "Module"
                : n.depth === 0
                  ? "Changed"
                  : n.depth === 1
                    ? "Direct"
                    : "Indirect"}
            </div>
            <span title={n.id}>{n.id.split("/").slice(-2).join("/")}</span>
          </motion.div>
        ),
      },
    };
  });
  const edges = r.edges.map((e, i) => ({
    id: String(i),
    source: e.source,
    target: e.target,
    animated: e.target === selected || e.source === selected,
    markerEnd: { type: MarkerType.ArrowClosed, color: "#c4adff" },
    style: {
      stroke: e.target === selected ? "#e4ceff" : "#9578f2",
      strokeWidth: 2.4,
    },
  }));
  return (
    <ReactFlow
      nodes={nodes}
      edges={edges}
      onNodeClick={(_, n) => pick(n.id)}
      fitView
      fitViewOptions={{ padding: 0.13 }}
      minZoom={0.08}
      nodesDraggable={false}
      nodesConnectable={false}
      className="dark"
    >
      <Background color="#424059" gap={20} />
      <Controls showInteractive={false} />
    </ReactFlow>
  );
}
function DependencyView({ r }) {
  const full = r.repository_graph;
  const [overview, toggle] = state(!r.nodes.length);
  const nodes = overview
    ? (full?.files || []).map((id) => ({
        id,
        depth: null,
        commit: r.target_commit,
        path: [],
        refs: [],
      }))
    : r.nodes;
  const ids = new Set(nodes.map((n) => n.id));
  const links = overview ? full?.edges || [] : r.edges;
  const distinct = new Map();
  for (const edge of links) {
    const key = JSON.stringify([edge.source, edge.target]);
    if (!distinct.has(key)) distinct.set(key, edge);
  }
  const edges = [...distinct.values()];
  const degree = new Map();
  for (const edge of edges)
    degree.set(edge.source, (degree.get(edge.source) || 0) + 1);
  const ranked = [...nodes].sort(
    (a, b) => (degree.get(b.id) || 0) - (degree.get(a.id) || 0),
  );
  const [choice, choose] = state("");
  const [focus, narrow] = state(nodes.length > 12);
  const selected = ids.has(choice) ? choice : ranked[0]?.id;
  const n = nodes.find((x) => x.id === selected);
  const nearby = edges.filter((e) => [e.source, e.target].includes(selected));
  const before = new Set(
    nearby.filter((e) => e.target === selected).map((e) => e.source),
  );
  const after = new Set(
    nearby.filter((e) => e.source === selected).map((e) => e.target),
  );
  const visible = focus
    ? nodes.filter(
        (x) => x.id === selected || before.has(x.id) || after.has(x.id),
      )
    : nodes;
  const display = visible.map((node, i) => ({
    ...node,
    column: focus
      ? node.id === selected
        ? 1
        : before.has(node.id)
          ? 0
          : 2
      : nodes.length > 10 || overview
        ? i % Math.ceil(Math.sqrt(nodes.length))
        : node.depth,
  }));
  const evidence = new Map(r.evidence.map((x) => [x.id, x]));
  function changeMode(value) {
    toggle(value);
    choose("");
    narrow((value ? full.files : r.nodes).length > 12);
  }
  return (
    <>
      <div className="mapTools">
        <button
          disabled={!r.nodes.length}
          className={!overview ? "active" : ""}
          onClick={() => changeMode(false)}
        >
          Changed & affected · {r.nodes.length}
        </button>
        {full && (
          <button
            className={overview ? "active" : ""}
            onClick={() => changeMode(true)}
          >
            Repository · {full.files.length}
          </button>
        )}
        {n && (
          <>
            <select
              aria-label="Explore file"
              value={selected}
              onChange={(e) => choose(e.target.value)}
            >
              {ranked.map((x) => (
                <option key={x.id} value={x.id}>
                  {x.id}
                </option>
              ))}
            </select>
            <button onClick={() => narrow(!focus)}>
              {focus ? "Show all" : "Focus on file"}
            </button>
          </>
        )}
      </div>
      {!n ? (
        <article>
          {r.diff_only
            ? r.summary
            : full
              ? "No supported source files were indexed. Check Code diff."
              : "This saved report predates the module graph. Run Analyze changes again."}
        </article>
      ) : (
        <div className="grid">
          <section>
            <div className="map">
              <MapView
                key={String(overview) + (focus ? selected : "all")}
                r={{ nodes: display, edges: focus ? nearby : edges }}
                selected={selected}
                pick={choose}
              />
            </div>
            <p className="legend">
              {overview ? "Target snapshot" : "Base and target"} ·{" "}
              {display.length} of {nodes.length} files · Provider → dependent
            </p>
          </section>
          <aside className="detail">
            <small className="purple">
              <ScanLine />
              SOURCE EVIDENCE
            </small>
            <h2>{selected}</h2>
            <p>
              {overview
                ? "Repository file"
                : n.depth === 0
                  ? "Changed file"
                  : n.depth + " dependency hop(s)"}{" "}
              · {n.commit.slice(0, 8)}
            </p>
            {n.depth > 0 &&
              n.path.map((s) => (
                <div className="path" key={s}>
                  <ChevronRight />
                  {s}
                </div>
              ))}
            {n.depth > 0 &&
              n.refs.map((id) => {
                const ev: any = evidence.get(id);
                return (
                  ev && (
                    <p key={id}>
                      {ev.path}:{ev.line}
                      <br />
                      {ev.snippet}
                    </p>
                  )
                );
              })}
            <h3>
              {after.size} dependents · {before.size} dependencies
            </h3>
            {nearby.map((e) => {
              const ev: any = evidence.get(e.eid);
              const child = e.source === selected;
              const other = child ? e.target : e.source;
              return (
                <div key={e.eid}>
                  <button className="jump" onClick={() => choose(other)}>
                    {child ? "Used by" : "Uses"} · {other}
                  </button>
                  {ev && (
                    <>
                      <small>
                        {ev.path}:{ev.line} · {ev.commit.slice(0, 8)}
                      </small>
                      <pre>{ev.snippet}</pre>
                    </>
                  )}
                </div>
              );
            })}
            {!nearby.length && (
              <p>
                No resolved imports here. Framework routing and dynamic calls
                can be implicit.
              </p>
            )}
            {r.evidence
              .filter(
                (e) =>
                  e.path === selected &&
                  n.depth === 0 &&
                  !nearby.some((x) => x.eid === e.id),
              )
              .slice(0, 12)
              .map((e) => (
                <pre key={e.id}>
                  {e.line} · {e.snippet}
                </pre>
              ))}
          </aside>
        </div>
      )}
    </>
  );
}

function App() {
  const [r, set] = state<any>(),
    [id, open] = state(""),
    [tab, view] = state("Impact map"),
    [modal, show] = state(""),
    [msg, error] = state(""),
    [models, options] = state(["static"]),
    [provider, choose] = state("static"),
    [history, list] = state<any[]>([]),
    [linked, link] = state<string[]>([]),
    [repo, bind] = state<any>(),
    [repos, catalog] = state<any[]>([]),
    [base, from] = state(""),
    [target, to] = state(""),
    [notice, note] = state(""),
    [busy, wait] = state(false);
  async function load(key) {
    const x = await api("analysis/" + key);
    if (x.status === "failed") {
      set(null);
      throw Error(x.stage + " " + x.error);
    }
    if (x.nodes && !x.nodes.length && !x.repository_graph?.files.length)
      view(x.architecture?.nodes.length ? "Architecture" : "Code diff");
    set(x);

    return ["pending", "running"].includes(x.status);
  }
  async function launch(input, automatic = false) {
    if (
      !automatic &&
      provider === "gemini" &&
      !confirm(
        "Send the diff and relevant code evidence (including linked repository data) to Gemini? Proceed only for approved public code without secrets.",
      )
    )
      return;
    error("");
    wait(true);
    try {
      const x = await api("analysis", {
        ...input,
        linked: automatic ? [] : linked,
        provider: automatic ? "static" : provider,
        cloud_consent: !automatic && provider === "gemini",
      });
      show("");
      set(null);
      view("Impact map");
      open(x.id);
    } catch (e) {
      error(e.message);
      wait(false);
    }
  }
  effect(() => {
    api("models")
      .then(options)
      .catch((e) => error(e.message));
    api("repositories")
      .then((items) => {
        catalog(items);
        const active =
          items.find(
            (x) => x.repository_id === localStorage.getItem("cg.repo"),
          ) ||
          items.find((x) => x.name.includes("/")) ||
          items[0];
        selectRepo(active);
      })
      .catch((e) => error(e.message));
  }, []);
  effect(() => {
    if (!id) return;
    let timer,
      active = true;
    wait(true);
    async function poll() {
      try {
        if ((await load(id)) && active) timer = setTimeout(poll, 500);
        else wait(false);
      } catch (e) {
        error(e.message);
        wait(false);
      }
    }
    poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [id]);
  async function register(e) {
    e.preventDefault();
    error("");
    wait(true);
    try {
      let x = await api("repositories", { url: e.target.url.value });
      catalog(await api("repositories"));
      show("");
      await selectRepo(x);
    } catch (e) {
      error(e.message);
    } finally {
      wait(false);
    }
  }
  async function selectRepo(item, branch = "", refresh = false, more = false) {
    wait(true);
    error("");
    note("");
    const rid = item.repository_id,
      path = "repositories/" + rid;
    const switching = rid !== repo?.repository_id;
    if (switching) {
      link([]);
      bind({ ...item, commits: [], branches: [] });
      set(null);
      open("");
      view("Impact map");
      from("");
      to("");
    }
    try {
      const branches = await api(
        path + (refresh ? "/refresh" : "/branches"),
        refresh ? {} : undefined,
      );
      if (!branches.includes(branch)) branch = branches[0];
      const prior = more ? item.commits : [];
      const page = await api(
        path +
          "/commits?branch=" +
          encodeURIComponent(branch) +
          "&offset=" +
          prior.length,
      );
      const commits = [...prior, ...page];
      bind({ ...item, branches, branch, commits, more: page.length === 60 });
      localStorage.setItem("cg.repo", rid);
      if (more) return;
      const head = commits[0],
        parent = head?.parent || "";
      const old = refresh && branch === item.branch && item.commits[0];
      const advanced = old && head && old.sha !== head.sha;
      const first = advanced ? old.sha : parent;
      to(head?.sha || "");
      from(first);
      if (refresh)
        note(
          advanced
            ? "Updated. Compare the previous tip with the latest push."
            : "Fetched branches. No change to the selected tip.",
        );
      if (!first) note("This branch needs a second commit for comparison.");
      if (switching) {
        link([]);
        const previous = (await api("analysis?repository_id=" + rid)).find(
          (x) => ["completed", "partial"].includes(x.status),
        );
        if (previous) {
          from(previous.base_commit);
          to(previous.target_commit);
          open(previous.id);
          return;
        }
        if (first) {
          await launch(
            {
              repository_id: rid,
              base_commit: first,
              target_commit: head.sha,
              provider: "static",
              cloud_consent: false,
            },
            true,
          );
          return;
        }
      }
    } catch (e) {
      error(e.message);
    } finally {
      wait(false);
    }
  }
  function commitsFor(value) {
    const data = repo.commits;
    return value && !data.some((c) => c.sha === value)
      ? [{ sha: value, title: "Earlier commit" }, ...data]
      : data;
  }

  return (
    <>
      <header>
        <strong>
          <ShieldCheck size={29} />
          ChangeGuard
        </strong>
        <span className="divider" /> <small>Analysis workspace</small>
        <div className="space" />
        <button
          disabled={busy}
          onClick={async () => {
            try {
              list(await api("analysis?repository_id=" + repo.repository_id));
              show("History");
            } catch (e) {
              error(e.message);
            }
          }}
        >
          <History /> History
        </button>
        <button
          className="primary"
          disabled={busy}
          onClick={() => {
            show("Add repository");
          }}
        >
          <Plus />
          Add repository
        </button>
      </header>
      <main>
        {repo && (
          <section className="workspace">
            <label>
              Repository
              <select
                disabled={busy}
                value={repo.repository_id}
                onChange={(e) =>
                  selectRepo(
                    repos.find((x) => x.repository_id === e.target.value),
                  )
                }
              >
                {repos.map((x) => (
                  <option key={x.repository_id} value={x.repository_id}>
                    {x.name}{" "}
                    {repos.filter((y) => y.name === x.name).length > 1
                      ? x.repository_id.slice(0, 6)
                      : ""}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Branch
              <select
                disabled={busy}
                value={repo.branch || ""}
                onChange={(e) => selectRepo(repo, e.target.value)}
              >
                {repo.branches.map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
            <button
              disabled={busy}
              onClick={() => selectRepo(repo, repo.branch, true)}
            >
              Refresh pushes
            </button>
            <label>
              Base
              <select
                disabled={busy}
                value={base}
                onChange={(e) => from(e.target.value)}
              >
                <option value="">Choose base</option>
                {commitsFor(base).map((x) => (
                  <option value={x.sha} key={x.sha}>
                    {x.sha.slice(0, 8)} · {x.title}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Target
              <select
                disabled={busy}
                value={target}
                onChange={(e) => {
                  to(e.target.value);
                  from(
                    repo.commits.find((x) => x.sha === e.target.value)
                      ?.parent || "",
                  );
                }}
              >
                {commitsFor(target).map((x) => (
                  <option value={x.sha} key={x.sha}>
                    {x.sha.slice(0, 8)} · {x.title}
                  </option>
                ))}
              </select>
            </label>
            <button
              className="primary"
              disabled={busy || !base || !target || base === target}
              onClick={() =>
                launch({
                  repository_id: repo.repository_id,
                  base_commit: base,
                  target_commit: target,
                })
              }
            >
              Analyze changes
            </button>
            <label>
              Analysis mode
              <select value={provider} onChange={(e) => choose(e.target.value)}>
                {models.map((m) => (
                  <option key={m}>{m}</option>
                ))}
              </select>
            </label>
            {repo.more && (
              <button
                disabled={busy}
                onClick={() => selectRepo(repo, repo.branch, false, true)}
              >
                Older commits
              </button>
            )}
            <div className="hint">
              {base === target && target
                ? "Choose two different commits."
                : notice ||
                  "Select a target to compare it with its first parent. Override the base for a wider range."}
            </div>
            <details style={{ gridColumn: "1/-1" }}>
              <summary>Linked services · {linked.length} selected</summary>
              <p>
                Include up to three saved default branches in the next
                comparison. Refresh each repository first.
              </p>
              {repos
                .filter((x) => x.repository_id !== repo.repository_id)
                .map((x) => (
                  <label className="linkRepo" key={x.repository_id}>
                    <input
                      type="checkbox"
                      checked={linked.includes(x.repository_id)}
                      disabled={
                        !linked.includes(x.repository_id) && linked.length >= 3
                      }
                      onChange={(e) =>
                        link(
                          e.target.checked
                            ? [...linked, x.repository_id]
                            : linked.filter((k) => k !== x.repository_id),
                        )
                      }
                    />
                    {x.name}
                  </label>
                ))}
            </details>
          </section>
        )}
        {msg && <p role="alert">{msg}</p>}
        {busy && (
          <p className="pulse" role="status">
            {r?.status === "running" ? r.stage : "Loading workspace"}…
          </p>
        )}
        {r?.nodes && (
          <motion.div
            key={r.id}
            initial={{ opacity: 0, y: 14 }}
            animate={{ opacity: 1, y: 0 }}
          >
            <div className="row">
              <div>
                <small className="purple">
                  <GitBranch />
                  {["demostore", "servicechain"].includes(r.repository_id)
                    ? "DEMO REPOSITORY"
                    : "GIT REPOSITORY"}
                </small>
                <h1>
                  {r.repository_id === "demostore"
                    ? "Checkout service"
                    : repo?.name}
                </h1>
                <div className="refs">
                  <code>{r.base_commit.slice(0, 8)}</code>
                  <ArrowRight />
                  <code>{r.target_commit.slice(0, 8)}</code> • {r.provider} •{" "}
                  {r.status}
                </div>
              </div>
              <a
                href={
                  "data:application/json;charset=utf-8," +
                  encodeURIComponent(JSON.stringify(r, null, 2))
                }
                download="changeguard.json"
              >
                <Download />
                Export report
              </a>
            </div>
            {(r.target_commit !== target || r.base_commit !== base) && (
              <p className="alert">
                Report below uses {r.base_commit.slice(0, 8)} →{" "}
                {r.target_commit.slice(0, 8)}. Select Analyze changes to update
                it.
              </p>
            )}
            {!r.repository_graph && !r.diff_only && (
              <p className="alert">
                Older saved report. Run Analyze changes to index JavaScript and
                TypeScript.
              </p>
            )}
            <div className="cards">
              {[
                ["Changed files", r.files.length, FileCode2],
                [
                  "Direct impact",
                  r.nodes.filter((x) => x.depth === 1).length,
                  Network,
                ],
                [
                  "Indirect impact",
                  r.nodes.filter((x) => x.depth > 1).length,
                  GitBranch,
                ],
                ["Risk score", r.risk.score ?? "Unknown", Activity],
              ].map(([t, v, Icon], i) => (
                <motion.div
                  className="card"
                  key={t}
                  initial={{ opacity: 0, y: 15 }}
                  animate={{ opacity: 1, y: 0 }}
                  transition={{ delay: i * 0.08 }}
                >
                  <small>{t}</small>
                  <b>{v}</b>
                  <Icon />
                </motion.div>
              ))}
            </div>
            {r.cascades?.length > 0 && (
              <button className="alert" onClick={() => view("Service cascade")}>
                {r.cascades.length} possible service impacts · Inspect paths →
              </button>
            )}
            {!r.nodes.length && (
              <p>
                {r.diff_only
                  ? r.summary
                  : r.files.length
                    ? "No indexed source changes in this range. The repository map shows the target snapshot."
                    : "No file changes between these commits."}
              </p>
            )}
            {r.trigger && <small className="purple">{r.trigger}</small>}
            {r.architecture?.nodes.length > 0 && (
              <button
                style={{ marginTop: 12 }}
                onClick={() => view("Architecture")}
              >
                Architecture · {r.architecture.nodes.length} endpoints ·{" "}
                {r.contracts.length} contract alerts
              </button>
            )}
            <nav>
              {[
                "Impact map",
                "Architecture",
                "Service cascade",
                "Code diff",
                "AI & risk",
              ].map((t) => (
                <button
                  key={t}
                  className={t === tab ? "active" : ""}
                  onClick={() => view(t)}
                >
                  {t}
                </button>
              ))}
            </nav>
            <motion.div
              key={tab}
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              className="panel"
            >
              {tab === "Architecture" ? (
                <Architecture r={r} />
              ) : tab === "Impact map" ? (
                <DependencyView key={r.id} r={r} />
              ) : tab === "Service cascade" ? (
                <article>
                  <h2>Potential failure paths</h2>
                  <p>
                    Matched by HTTP method and literal path. Verify host
                    routing, retries and fallbacks before assuming an outage.
                  </p>
                  {!r.cascades?.length && (
                    <p>
                      No supported HTTP chain detected. Dynamic URLs, queues and
                      external services may still be affected. Try the HTTP
                      cascade demo or rerun older reports.
                    </p>
                  )}
                  {r.cascades?.map((c, i) => (
                    <motion.div
                      className="trace"
                      key={i}
                      initial={{ opacity: 0, x: -12 }}
                      animate={{ opacity: 1, x: 0 }}
                      transition={{ delay: Math.min(0.08 * i, 0.5) }}
                    >
                      <small className="purple">
                        {c.downstream
                          ? "DOWNSTREAM · CONDITIONAL"
                          : c.signal === "contract"
                            ? "DIRECT · CONTRACT CHANGE"
                            : "DIRECT · REVIEW"}
                      </small>
                      <h3>{c.path.join(" → ")}</h3>
                      <p>{c.reason}</p>
                      {c.downstream && (
                        <p>
                          If the first caller fails and the error is unhandled,
                          the final endpoint may return an error or incomplete
                          data.
                        </p>
                      )}
                      <code>
                        Base · {c.source}:{c.line}
                      </code>
                      {c.hops.map((h, j) => (
                        <p key={j}>
                          Target · {h.file}:{h.line} calls {h.host} ·{" "}
                          {h.endpoint}
                        </p>
                      ))}
                      <p>
                        Test {c.path.at(-1)} with a missing field and an
                        upstream error. Check the response and fallback
                        behavior.
                      </p>
                    </motion.div>
                  ))}
                </article>
              ) : tab === "Code diff" ? (
                <article>
                  {r.files.map((f) => (
                    <p key={f.new_path || f.old_path}>
                      {f.status}　{f.old_path} → {f.new_path}
                    </p>
                  ))}
                  <pre>
                    {r.diff.split("\n").map((l, i) => (
                      <div
                        key={i}
                        className={
                          l.startsWith("+")
                            ? "plus"
                            : l.startsWith("-")
                              ? "minus"
                              : ""
                        }
                      >
                        {l}
                      </div>
                    ))}
                  </pre>
                </article>
              ) : (
                <article>
                  <h2>
                    {r.provider === "static"
                      ? "Static analysis"
                      : "AI review · verify suggestions"}
                  </h2>
                  {r.summary}
                  {r.agents.map((a) => (
                    <p key={a.name}>
                      {a.name} · {a.seconds}s
                    </p>
                  ))}
                  {r.findings.map((f) => (
                    <p key={f.file}>
                      {f.file} — {f.reason} ({f.refs.join(", ")})
                    </p>
                  ))}
                  <h3>Suggested tests</h3>
                  {r.test_plan?.length ? (
                    r.test_plan.map((t, i) => (
                      <p key={t.file}>
                        {i + 1}. {t.reason} · {t.hops} hops
                      </p>
                    ))
                  ) : r.tests?.length ? (
                    r.tests.map((t) => <p key={t}>{t}</p>)
                  ) : (
                    <p>No linked target tests found.</p>
                  )}
                  <h3>Risk factors</h3>
                  {Object.entries(r.risk).map(([k, v]) => (
                    <p key={k}>
                      {k} — {String(v ?? "Unknown")}
                    </p>
                  ))}
                  {[
                    ...r.limitations,
                    ...r.recommendations,
                    ...r.proposed_tests.map((t) => "Proposed test — " + t),
                  ].map((s, i) => (
                    <p key={i}>{s}</p>
                  ))}
                </article>
              )}
            </motion.div>
          </motion.div>
        )}
      </main>
      {modal && (
        <div className="shade">
          <motion.article
            initial={{ scale: 0.93, opacity: 0 }}
            animate={{ scale: 1, opacity: 1 }}
            role="dialog"
          >
            <button style={{ float: "right" }} onClick={() => show("")}>
              <X />
            </button>
            <h2>{modal}</h2>
            {modal === "History" && (
              <p>
                {repo?.name} · Risk change compares the preceding run across
                branches.
              </p>
            )}
            {msg && <p>{msg}</p>}
            {modal === "History" ? (
              !history.length ? (
                <p>No runs for this repository yet.</p>
              ) : (
                history.map((x, i) => (
                  <button
                    className="history"
                    key={x.id}
                    onClick={() => {
                      error("");
                      show("");
                      view("Impact map");
                      from(x.base_commit);
                      to(x.target_commit);
                      open(x.id);
                    }}
                  >
                    {new Date(x.created * 1000).toLocaleString()} ·{" "}
                    {x.base_commit.slice(0, 8)} → {x.target_commit.slice(0, 8)}{" "}
                    · {x.provider} · {x.status}
                    <br />
                    {x.trigger} · Risk {x.score ?? "—"}{" "}
                    {x.score != null && history[i + 1]?.score != null
                      ? "(Δ " +
                        (x.score - history[i + 1].score).toFixed(2) +
                        ")"
                      : ""}{" "}
                    · {x.affected} downstream · {x.contracts} contracts
                  </button>
                ))
              )
            ) : (
              <form onSubmit={register}>
                <label>
                  Public GitHub URL
                  <input
                    type="url"
                    name="url"
                    placeholder="https://github.com/owner/repository"
                    required
                  />
                </label>
                <button className="primary" disabled={busy}>
                  {busy ? "Importing…" : "Import repository"}
                </button>
              </form>
            )}
          </motion.article>
        </div>
      )}
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
