from backend.cascade import inspect_services

"""Snapshot-level import and literal HTTP analysis. No imports of user code."""

import ast
from pathlib import PurePosixPath
from urllib.parse import urlparse
import networkx as nx


class SnapshotLimit(ValueError):
    pass


def snapshot(repo, sha):
    data = {}
    for blob in repo.commit(sha).tree.traverse():
        if (
            blob.type != "blob"
            or not blob.path.endswith(".py")
            or blob.mode == 0o120000
        ):
            continue
        if len(data) >= 350 or blob.size > 250000:
            raise SnapshotLimit("Prototype limit: 350 Python files, 250 KB per file")
        data[blob.path] = blob.data_stream.read().decode("utf8", errors="replace")
    return data


def scripts(repo, sha):
    result = {}
    for b in repo.commit(sha).tree.traverse():
        if (
            b.type == "blob"
            and b.mode != 0o120000
            and b.path.endswith((".js", ".jsx", ".ts", ".tsx"))
            and "node_modules" not in b.path.split("/")
            and b.size <= 250000
        ):
            result[b.path] = b.data_stream.read().decode("utf8", "replace")
            if len(result) >= 350:
                break
    return result


def analyze(repo, changes, linked=None):
    base, target = changes["base_commit"], changes["target_commit"]
    old, new = snapshot(repo, base), snapshot(repo, target)
    changed = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
    edges = []
    warnings = []
    paths = {}
    symbols = []
    evidence = []
    contracts = {}
    for sha, files in [(target, new), (base, old)]:
        graph = nx.DiGraph()
        contracts[sha] = {}
        routes = {}
        calls = []

        def cite(file, n):
            eid = "E" + str(len(evidence) + 1)
            evidence.append(
                dict(
                    id=eid,
                    commit=sha,
                    path=file,
                    line=n.lineno,
                    snippet=lines[file][n.lineno - 1][:240],
                )
            )
            return eid

        lines = {f: s.split("\n") for f, s in files.items()}
        for f, src in files.items():
            try:
                tree = ast.parse(src)
            except (SyntaxError, ValueError, RecursionError):
                warnings.append("Unable to parse " + f)
                continue
            for n in ast.walk(tree):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    if f in changed:
                        symbols.append(dict(name=n.name, evidence=cite(f, n)))
                        for ret in n.body:
                            if isinstance(ret, ast.Return) and isinstance(
                                ret.value, ast.Dict
                            ):
                                for key in ret.value.keys:
                                    if isinstance(key, ast.Constant) and isinstance(
                                        key.value, str
                                    ):
                                        contracts[sha][(f, n.name, key.value)] = cite(
                                            f, key
                                        )
                    for d in n.decorator_list:
                        if (
                            isinstance(d, ast.Call)
                            and isinstance(d.func, ast.Attribute)
                            and d.args
                            and isinstance(d.args[0], ast.Constant)
                        ):
                            routes.setdefault(
                                (d.func.attr, str(d.args[0].value)), set()
                            ).add(f)
                if (
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and n.func.attr in ("post", "get", "delete", "put", "patch")
                    and n.args
                ):
                    arg = n.args[0]
                    if isinstance(arg, ast.Constant) and str(arg.value).startswith(
                        ("http://", "https://")
                    ):
                        calls.append((f, n, (n.func.attr, urlparse(arg.value).path)))
                mods = []
                if isinstance(n, ast.Import):
                    mods = [a.name for a in n.names]
                if isinstance(n, ast.ImportFrom):
                    prefix = list(PurePosixPath(f).parts[: -n.level]) if n.level else []
                    root = ".".join(prefix + ([n.module] if n.module else []))
                    mods = [root] + [
                        (root + "." if root else "") + a.name for a in n.names
                    ]
                for mod in mods:
                    for provider in (
                        mod.replace(".", "/") + ".py",
                        mod.replace(".", "/") + "/__init__.py",
                    ):
                        if provider in files and provider != f:
                            graph.add_edge(provider, f, eid=cite(f, n), kind="import")
        for f, n, key in calls:
            candidates = routes.get(key, set()) - {f}
            if len(candidates) == 1:
                graph.add_edge(
                    next(iter(candidates)),
                    f,
                    eid=cite(f, n),
                    kind="HTTP route candidate",
                )
            else:
                warnings.append("Unresolved HTTP route in " + f)
        for start in changed:
            candidates = (
                nx.single_source_shortest_path(graph, start, cutoff=8)
                if start in graph
                else {start: [start]}
            )
            for f, path in candidates.items():
                if f in paths and paths[f]["depth"] <= len(path) - 1:
                    continue
                refs = [graph[a][b]["eid"] for a, b in zip(path, path[1:])]
                paths[f] = dict(
                    id=f, depth=len(path) - 1, path=path, refs=refs, commit=sha
                )
        edges.extend(
            dict(source=a, target=b, commit=sha, **attrs)
            for a, b, attrs in graph.edges(data=True)
        )
    removed = [
        dict(file=f, function=fn, field=k, ref=contracts[base][(f, fn, k)])
        for f, fn, k in sorted(contracts[base].keys() - contracts[target].keys())
        if f in new
    ]

    def is_test(path):
        name = PurePosixPath(path).name
        return name.startswith("test_") or name.endswith("_test.py")

    tests = sorted(f for f in new if is_test(f))
    affected_tests = [f for f in tests if f in paths and paths[f]["commit"] == target]
    context = linked or {}
    services = inspect_services(
        {**old, **scripts(repo, base), **context},
        {**new, **scripts(repo, target), **context},
    )

    ranked = []
    for f in affected_tests:
        distance = paths[f]["depth"]
        ranked.append(dict(file=f, hops=distance, reason=" → ".join(paths[f]["path"])))
    ranked.sort(key=lambda item: (item["hops"], item["file"]))
    return dict(
        **services,
        test_plan=ranked,
        removed_fields=removed,
        tests=affected_tests,
        test_count=len(tests),
        parse_complete=not warnings,
        nodes=list(paths.values()),
        edges=[e for e in edges if e["source"] in paths and e["target"] in paths],
        evidence=evidence,
        symbols=symbols,
        changed=changed,
        eligible=len((old.keys() | new.keys()) - set(changed)),
        limitations=sorted(set(warnings))
        + [
            "File-level candidates only. Dynamic calls and unrecognized routes may be missing."
        ],
    )
