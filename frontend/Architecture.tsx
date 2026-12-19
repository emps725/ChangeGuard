import { useState } from "react";
import {
  ReactFlow,
  Background,
  Controls,
  Position,
  MarkerType,
} from "@xyflow/react";
import { motion } from "motion/react";

// OTLP/JSON stays in the browser. Infer edges only from actual parent chains.
function observations(data) {
  const spans = new Map<string, any>(),
    edges = new Map<string, number>();
  for (const resource of data.resourceSpans) {
    for (const scope of resource.scopeSpans)
      for (const s of scope.spans) {
        const attrs = Object.fromEntries(
          (s.attributes || []).map((a) => [a.key, a.value.stringValue]),
        );
        const method = attrs["http.request.method"] || attrs["http.method"];
        const endpoint =
          method && attrs["http.route"]
            ? method.toUpperCase() + " " + attrs["http.route"]
            : null;
        if (s.traceId && s.spanId)
          spans.set(s.traceId + "/" + s.spanId, { ...s, endpoint });
      }
  }
  for (const s of spans.values()) {
    if (!s.endpoint) continue;
    let parent = s.parentSpanId;
    for (let i = 0; parent && i < 64; i++) {
      const prev = spans.get(s.traceId + "/" + parent);
      if (!prev) break;
      if (prev.endpoint && prev.endpoint !== s.endpoint) {
        const k = JSON.stringify([s.endpoint, prev.endpoint]);
        edges.set(k, (edges.get(k) || 0) + 1);
        break;
      }
      parent = prev.parentSpanId;
    }
  }
  return edges;
}

export default function Architecture({ r }) {
  const a = r.architecture;
  const [fault, choose] = useState(""),
    [seen, record] = useState(new Map<string, number>()),
    [info, note] = useState("");
  if (!a?.nodes.length)
    return (
      <article>
        <h2>No mapped endpoints</h2>
        <p>
          Compare commits containing decorated Python routes or literal Express
          handlers. Older reports need a new analysis.
        </p>
      </article>
    );
  const seeds = fault
    ? [fault]
    : a.nodes.filter((n) => n.status !== "stable").map((n) => n.id);
  const depth = new Map<string, number>(
    seeds.map((k) => [k, 0] as [string, number]),
  );
  const queue = [...seeds];
  const outgoing = new Map<string, string[]>();
  for (const e of a.edges)
    outgoing.set(e.source, [...(outgoing.get(e.source) || []), e.target]);
  for (const src of queue)
    for (const dest of outgoing.get(src) || []) {
      if (!depth.has(dest)) {
        depth.set(dest, depth.get(src) + 1);
        queue.push(dest);
      }
    }
  const unaffected = Math.max(0, ...depth.values()) + 1;
  const rows = new Map<number, number>();
  const nodes = a.nodes.map((n) => {
    const x = depth.get(n.id) ?? unaffected,
      y = rows.get(x) || 0;
    rows.set(x, y + 1);
    const color = ["#ffa18d", "#c5aaff", "#66e0cd"][Math.min(2, x)];
    return {
      id: n.id,
      position: { x: 240 * x, y: y * 164 },
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
      style: {
        borderColor: depth.has(n.id) ? color : "#474356",
        opacity: depth.has(n.id) ? 1 : 0.7,
      },
      data: {
        label: (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ delay: Math.min(0.65, x * 0.13) }}
          >
            <div style={{ color: depth.has(n.id) ? color : "#aaa" }}>
              {x === 0
                ? fault
                  ? "Simulated outage"
                  : n.status
                : depth.has(n.id)
                  ? x + " hops"
                  : "Outside path"}
            </div>
            {n.id}
            <small>{n.file.split("/").pop()}</small>
          </motion.div>
        ),
      },
    };
  });
  const edges = a.edges.map((e, i) => {
    const traced = seen.get(JSON.stringify([e.source, e.target]));
    const active = depth.has(e.source),
      color = traced ? "#55dfbc" : active ? "#b897ff" : "#564e66";
    return {
      ...e,
      id: String(i),
      animated: active,
      style: { stroke: color, strokeWidth: 2 },
      markerEnd: { type: MarkerType.ArrowClosed, color },
      label: traced ? traced + " observed" : "",
      labelBgStyle: { fill: "#202439" },
      labelStyle: { fill: "#fff" },
    };
  });
  const count = depth.size - seeds.length;
  return (
    <>
      <div className="grid">
        <section>
          <h3>Provider → dependent</h3>
          <div className="map">
            <ReactFlow
              key={fault}
              nodes={nodes}
              edges={edges}
              onNodeClick={(_, n) => choose(n.id)}
              fitView
              nodesDraggable={false}
              nodesConnectable={false}
              minZoom={0.02}
              className="dark"
            >
              <Background color="#454058" />
              <Controls showInteractive={false} />
            </ReactFlow>
          </div>
        </section>
        <aside>
          <small className="purple">
            {fault ? "SIMULATION" : "CHANGE IMPACT"}
          </small>
          <h2>
            {count} downstream · {a.nodes.length} mapped
          </h2>
          <p>
            Blast radius counts reachable endpoints beyond the starting set. It
            does not measure outage likelihood.
          </p>
          <label>
            Simulate endpoint outage
            <select value={fault} onChange={(e) => choose(e.target.value)}>
              <option value="">Show actual changes</option>
              {a.nodes.map((n) => (
                <option key={n.id}>{n.id}</option>
              ))}
            </select>
          </label>
          {fault && (
            <button onClick={() => choose("")}>Reset simulation</button>
          )}
          <p>
            Click a node to explore propagation. Simulations leave saved results
            unchanged.
          </p>
        </aside>
      </div>
      <article>
        <h2>Contract review · {r.contracts.length}</h2>
        {!r.contracts.length && (
          <p>
            No supported breaking change detected. Check dynamically built
            schemas manually.
          </p>
        )}
        {r.contracts.map((c) => (
          <div className="trace" key={c.endpoint}>
            <b>{c.endpoint}</b> · base {c.file}:{c.line}
            {c.issues.map((issue) => (
              <p key={issue}>{issue}</p>
            ))}
            <p>{c.action}</p>
          </div>
        ))}
        <h3>Runtime evidence</h3>
        <label>
          Compare an OpenTelemetry trace export (OTLP JSON, up to 10 MB,
          processed locally)
          <input
            type="file"
            accept=".json"
            onChange={async (e) => {
              const file = e.target.files[0];
              if (!file) return;
              try {
                if (file.size > 10000000) throw Error();
                const result = observations(JSON.parse(await file.text()));
                record(result);
                note(
                  result.size +
                    " observed endpoint pairs. Matching edges appear in green.",
                );
              } catch {
                record(new Map());
                note("Choose a valid OTLP JSON export under 10 MB.");
              }
            }}
          />
        </label>
        <p>{info}</p>
        {a.edges.map((e, i) => (
          <p key={i}>
            {e.source} → {e.target} · {e.file}:{e.line} · {e.host} ·{" "}
            {seen.get(JSON.stringify([e.source, e.target])) || 0} observed
          </p>
        ))}
        {Object.entries(r.snapshots || {}).map(([k, v]) => (
          <p key={k}>
            Linked repository {k} · {String(v).slice(0, 10)}
          </p>
        ))}
        {a.ambiguous.length > 0 && (
          <p>Skipped ambiguous routes · {a.ambiguous.join(", ")}</p>
        )}
        <p>
          Literal method and route matching can confuse unrelated hosts. Verify
          routing and error recovery. A trace confirms a call path only.
        </p>
      </article>
    </>
  );
}
