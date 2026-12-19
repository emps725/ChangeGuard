import Architecture from "./Architecture";
import { useState as state, useEffect as effect } from "react";
import { createRoot } from "react-dom/client";
import { ReactFlow, Background, Controls, Position } from "@xyflow/react";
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
    const siblings = r.nodes.filter((m) => m.depth === n.depth);
    const color =
      n.depth === 0 ? "#ff977e" : n.depth === 1 ? "#c3a0ff" : "#7eddd6";
    return {
      id: n.id,
      position: {
        x: n.depth * 236,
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
              {n.depth === 0
                ? "Changed"
                : n.depth === 1
                  ? "Direct"
                  : "Indirect"}
            </div>
            {n.id}
          </motion.div>
        ),
      },
    };
  });
  const edges = r.edges
    .filter(
      (e, i, a) =>
        a.findIndex((f) => f.source === e.source && f.target === e.target) ===
        i,
    )
    .map((e, i) => ({
      id: String(i),
      source: e.source,
      target: e.target,
      animated: true,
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
function App() {
  const [r, set] = state<any>(),
    [id, open] = state(""),
    [tab, view] = state("Impact map"),
    [selected, pick] = state(""),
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
    if (x.nodes && !x.nodes.length)
      view(x.architecture?.nodes.length ? "Architecture" : "Code diff");
    set(x);
    if (x.nodes) pick(x.nodes[0]?.id || "");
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
  const n = r?.nodes?.find((x) => x.id === selected);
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
            {(r.target_commit !== target || r.base_commit !== base) && (
              <p className="purple">
                Viewing a saved comparison. Analyze changes to show the selected
                range.
              </p>
            )}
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
                    ? "No Python file graph. Check Code diff and Architecture for supported HTTP handlers."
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
                <div className="grid">
                  <section>
                    <h3>
                      <Network />
                      Dependency paths
                    </h3>
                    <div className="map">
                      {n ? (
                        <MapView r={r} selected={selected} pick={pick} />
                      ) : (
                        <p>
                          {r.diff_only ? r.summary : "No Python files changed"}
                        </p>
                      )}
                    </div>
                  </section>
                  <aside>
                    <small className="purple">
                      <ScanLine />
                      SOURCE EVIDENCE
                    </small>
                    <h2>{selected || "No selection"}</h2>
                    {n && (
                      <>
                        <p>
                          {n.depth === 0
                            ? "Changed file"
                            : n.depth + " dependency hop(s)"}{" "}
                          · {n.commit.slice(0, 8)}
                        </p>
                        {n.path.map((s, i) => (
                          <div className="path" key={s}>
                            <ChevronRight />
                            {s}
                          </div>
                        ))}
                        {r.evidence
                          .filter(
                            (e) =>
                              n.refs.includes(e.id) ||
                              (e.path === n.id && n.depth === 0),
                          )
                          .map((e) => (
                            <div key={e.id}>
                              <small>
                                {e.path}:{e.line} · {e.commit.slice(0, 7)}
                              </small>
                              <pre>{e.snippet}</pre>
                            </div>
                          ))}
                      </>
                    )}
                    <p>{r.limitations[0]}</p>
                  </aside>
                </div>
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
