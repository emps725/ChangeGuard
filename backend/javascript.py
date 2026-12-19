"""Resolve local source imports using only objects from a pinned Git tree."""

import json
import posixpath as posix
import re
from types import SimpleNamespace
from tree_sitter import Language, Parser
import tree_sitter_javascript as js
import tree_sitter_typescript as ts

LANGUAGES = {
    "ts": Language(ts.language_typescript()),
    "tsx": Language(ts.language_tsx()),
    "js": Language(js.language()),
}
EXTS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
SKIP = {"node_modules", "dist", "build", "coverage", ".expo", ".next", "vendor"}


def sources(repo, sha, warnings):
    result = {}
    configs = {}
    for b in repo.commit(sha).tree.traverse():
        if (
            b.type != "blob"
            or b.mode == 0o120000
            or SKIP.intersection(b.path.split("/")[:-1])
        ):
            continue
        if b.name in ("tsconfig.json", "jsconfig.json") and b.size <= 64000:
            folder = posix.dirname(b.path)
            if b.name == "jsconfig.json" and folder in configs:
                continue
            try:
                raw = b.data_stream.read().decode("utf-8-sig")
                raw = re.sub(r"(?m)^\s*//[^\n]*", "", raw)
                options = json.loads(re.sub(r",\s*([}\]])", r"\1", raw)).get(
                    "compilerOptions", {}
                )
                if (
                    not isinstance(options, dict)
                    or not isinstance(options.get("paths", {}), dict)
                    or not isinstance(options.get("baseUrl", ""), str)
                ):
                    raise ValueError()
                configs[folder] = options
            except (ValueError, AttributeError, RecursionError):
                warnings.append("Cannot read path aliases in " + b.path)
        if not b.path.endswith(EXTS):
            continue
        if b.size > 250000 or len(result) >= 350:
            warnings.append("Some JS/TS files skipped (350 files, 250 KB per file).")
            continue
        result[b.path] = b.data_stream.read().decode("utf8", "replace")
    return result, configs


def resolve(file, spec, files, configs):
    folder = posix.dirname(file)
    if spec.startswith("."):
        choices = [posix.join(folder, spec)]
    else:
        while folder and folder not in configs:
            folder = posix.dirname(folder)
        options = configs.get(folder, {})
        root = posix.join(folder, options.get("baseUrl", ""))
        choices = []
        for pattern, values in sorted(
            options.get("paths", {}).items(), key=lambda x: -len(x[0])
        ):
            left, star, right = pattern.partition("*")
            if (
                (not star and spec != left)
                or not spec.startswith(left)
                or not spec.endswith(right)
            ):
                continue
            if not isinstance(values, list):
                continue
            suffix = spec[len(left) : len(spec) - len(right)]
            choices.extend(
                posix.join(root, v.replace("*", suffix))
                for v in values
                if isinstance(v, str)
            )
        if "baseUrl" in options:
            choices.append(posix.join(root, spec))
        if not choices:
            return None
    for path in choices:
        p = posix.normpath(path)
        if p in files:
            return p
        if p.endswith((".js", ".jsx", ".mjs", ".cjs")):
            p = posix.splitext(p)[0]
        for stem in (p, p + "/index"):
            for ext in EXTS:
                if stem + ext in files:
                    return stem + ext
    return ""


def scan(files, configs, graph, cite, warnings):
    parsers = {k: Parser(v) for k, v in LANGUAGES.items()}
    for file, source in files.items():
        lang = (
            "tsx"
            if file.endswith(".tsx")
            else "ts" if file.endswith((".ts", ".cts", ".mts")) else "js"
        )
        root = parsers[lang].parse(source.encode()).root_node
        if root.has_error:
            warnings.append("Partial JavaScript/TypeScript parse in " + file)
        stack = [root]
        while stack:
            node = stack.pop()
            stack.extend(reversed(node.named_children))
            spec = None
            if node.type in ("import_statement", "export_statement"):
                spec = node.child_by_field_name("source")
            elif node.type == "call_expression":
                fn = node.child_by_field_name("function")
                args = node.child_by_field_name("arguments")
                if (
                    fn
                    and fn.type in ("identifier", "import")
                    and fn.text in (b"require", b"import")
                    and args
                    and args.named_child_count
                ):
                    spec = args.named_children[0]
            if not spec or spec.type != "string":
                continue
            name = spec.text.decode()[1:-1]
            provider = resolve(file, name, files, configs)
            if provider == "" and (not posix.splitext(name)[1] or name.endswith(EXTS)):
                warnings.append(f"Unresolved local import in {file}: {name[:120]}")
            if provider and provider != file:
                ref = cite(file, SimpleNamespace(lineno=spec.start_point.row + 1))
                graph.add_edge(provider, file, eid=ref, kind="module import")
