"""Conservative HTTP propagation hypotheses across decorated Python handlers."""

import ast, re
from urllib.parse import urlsplit
from collections import defaultdict
import networkx as nx

METHODS = {"get", "post", "put", "patch", "delete"}


def literal(node):
    return (
        node.value
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        else None
    )


def signature(fn):
    args = fn.args
    pos = args.posonlyargs + args.args
    defaults = (
        [None] * (len(pos) - len(args.defaults)) + args.defaults + args.kw_defaults
    )
    return {
        a.arg: dict(
            required=d is None, type=ast.unparse(a.annotation) if a.annotation else None
        )
        for a, d in zip(pos + args.kwonlyargs, defaults)
        if a.arg not in ("self", "cls")
    }


def js_routes(path, src, routes):
    # Restricted to simple Express handlers with literal routes and HTTP URLs.
    defs = list(
        re.finditer(
            r"""(?m)^\s*(?:app|router)\.(get|post|put|patch|delete)\(\s*['"]([^'"]+)['"]""",
            src,
        )
    )
    for i, m in enumerate(defs):
        key = m[1].upper() + " " + m[2]
        body = src[m.start() : defs[i + 1].start() if i + 1 < len(defs) else len(src)]
        calls = []
        for hit in re.finditer(
            r"""(?:axios\.(get|post|put|patch|delete)|\b(fetch))\(\s*['"](https?://[^'"]+)['"]""",
            body,
        ):
            if hit[2] and not body[hit.end() :].lstrip().startswith(")"):
                continue
            try:
                u = urlsplit(hit[3])
            except ValueError:
                continue
            calls.append(
                dict(
                    endpoint=(hit[1] or "get").upper() + " " + u.path,
                    host=u.hostname,
                    file=path,
                    line=src.count("\n", 0, m.start() + hit.start()) + 1,
                    reads=[],
                )
            )
        routes[key].append(
            dict(
                file=path,
                line=src.count("\n", 0, m.start(1)) + 1,
                endpoint=key,
                fields={},
                calls=calls,
                body=body,
                params={},
                types={},
            )
        )


def index(files):
    routes = defaultdict(list)
    for path, src in files.items():
        if path.endswith((".js", ".ts", ".jsx", ".tsx")):
            js_routes(path, src, routes)
            continue
        if not any("." + m in src for m in METHODS):
            continue
        try:
            tree = ast.parse(src)
        except (ValueError, SyntaxError, RecursionError):
            continue
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in fn.decorator_list:
                if not (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr in METHODS
                    and dec.args
                ):
                    continue
                route = literal(dec.args[0])
                if not route:
                    continue
                key = dec.func.attr.upper() + " " + route
                info = dict(
                    file=path,
                    line=dec.lineno,
                    endpoint=key,
                    fields={},
                    params=signature(fn),
                    types={},
                    calls=[],
                    body=ast.dump(fn),
                )
                routes[key].append(info)
                for stmt in fn.body:
                    if isinstance(stmt, ast.Return) and isinstance(
                        stmt.value, ast.Dict
                    ):
                        for k, v in zip(stmt.value.keys, stmt.value.values):
                            if literal(k):
                                info["fields"][literal(k)] = k.lineno
                                if isinstance(v, ast.Constant):
                                    info["types"][literal(k)] = type(v.value).__name__
                    for n in ast.walk(stmt):
                        if not (
                            isinstance(n, ast.Call)
                            and isinstance(n.func, ast.Attribute)
                            and n.func.attr in METHODS
                            and n.args
                        ):
                            continue
                        url = literal(n.args[0])
                        if not url or not url.startswith(("http://", "https://")):
                            continue
                        try:
                            dest = urlsplit(url)
                        except ValueError:
                            continue
                        reads = [
                            literal(sub.slice)
                            for sub in ast.walk(stmt)
                            if isinstance(sub, ast.Subscript)
                            and n in ast.walk(sub.value)
                        ]
                        info["calls"].append(
                            dict(
                                endpoint=n.func.attr.upper() + " " + dest.path,
                                host=dest.hostname,
                                line=n.lineno,
                                file=path,
                                reads=reads,
                            )
                        )
    return routes


def compare(old, new):
    issues = []
    for k, v in new["params"].items():
        prev = old["params"].get(k)
        if v["required"] and (not prev or not prev["required"]):
            issues.append(f"Required parameter added: {k}")
        if prev and prev["type"] and v["type"] and prev["type"] != v["type"]:
            issues.append(f"Parameter {k}: {prev['type']} → {v['type']}")
    for k in old["params"].keys() - new["params"].keys():
        issues.append(f"Parameter removed: {k}")
    for k in old["fields"].keys() - new["fields"].keys():
        issues.append(f"Response field missing: {k}")
    for k, v in old["types"].items():
        if k in new["types"] and new["types"][k] != v:
            issues.append(f"Response {k}: {v} → {new['types'][k]}")
    return sorted(issues)


def predict(old, new):
    return inspect_services(old, new)["cascades"]


def inspect_services(old, new):
    before, after = index(old), index(new)
    graph = nx.DiGraph()
    for caller, items in after.items():
        if len(items) != 1:
            continue
        for call in items[0]["calls"]:
            provider = call["endpoint"]
            if (
                len(after.get(provider) or before.get(provider, [])) == 1
                and caller != provider
            ):
                graph.add_edge(provider, caller, call=call)
    endpoints = []
    contracts = []
    for key in sorted(set(before) | set(after)):
        if len(before.get(key, [])) > 1 or len(after.get(key, [])) > 1:
            continue
        prev = before.get(key, [None])[0]
        newer = after.get(key, [None])[0]
        item = newer or prev
        status = (
            "added"
            if not prev
            else (
                "removed"
                if not newer
                else "modified" if prev["body"] != newer["body"] else "stable"
            )
        )
        endpoints.append(
            dict(id=key, file=item["file"], line=item["line"], status=status)
        )
        issues = (
            compare(prev, newer)
            if prev and newer
            else ["Route removed"] if not newer else []
        )
        if issues:
            contracts.append(
                dict(
                    endpoint=key,
                    issues=issues,
                    file=prev["file"],
                    line=prev["line"],
                    action=(
                        "Keep the previous route during migration."
                        if not newer
                        else "Preserve prior fields and types, default new inputs or version the endpoint. Test old consumers."
                    ),
                )
            )
    names = {n["id"] for n in endpoints}
    graph.remove_nodes_from(set(graph) - names)
    links = [
        dict(source=a, target=b, **data["call"])
        for a, b, data in graph.edges(data=True)
    ]
    impacted = set()
    for n in endpoints:
        if n["status"] != "stable" and n["id"] in graph:
            impacted.update(nx.descendants(graph, n["id"]))
    predictions = []
    result = dict(
        cascades=predictions,
        architecture=dict(
            nodes=endpoints,
            edges=links,
            affected=sorted(impacted),
            ambiguous=sorted((set(before) | set(after)) - names),
        ),
        contracts=contracts,
    )

    for key, items in before.items():
        if len(items) != 1 or len(after.get(key, [])) > 1 or key not in graph:
            continue
        src = items[0]
        current = after.get(key, [None])[0]
        if current and src["body"] == current["body"]:
            continue
        lost = (
            sorted(src["fields"].keys() - current["fields"].keys()) if current else []
        )
        for dest, path in nx.single_source_shortest_path(graph, key, cutoff=8).items():
            if len(path) < 2:
                continue
            hops = [graph[a][b]["call"] for a, b in zip(path, path[1:])]
            reads = sorted(set(lost).intersection(hops[0]["reads"]))
            if not current:
                reason = "Route removed. The caller may receive HTTP 404 or 405."
            elif reads:
                reason = f"Response lost {reads}. The caller still indexes it and may raise KeyError."
            elif compare(src, current):
                reason = " · ".join(compare(src, current))
            elif lost:
                reason = f"Response may have lost {lost}. Verify the consumer schema."
            else:
                reason = (
                    "Handler changed. Check response compatibility and error handling."
                )
            predictions.append(
                dict(
                    path=path,
                    hops=hops,
                    source=src["file"],
                    line=src["fields"][reads[0]] if reads else src["line"],
                    reason=reason,
                    signal=(
                        "contract"
                        if not current or reads or compare(src, current)
                        else "review"
                    ),
                    downstream=len(hops) > 1,
                )
            )
            if len(predictions) >= 200:
                return result
    return result
