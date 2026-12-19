from git import Repo
from backend.graph import analyze


def compare(tmp_path, files, edits):
    with Repo.init(tmp_path) as repo:
        with repo.config_writer() as cfg:
            cfg.set_value("user", "name", "Test")
            cfg.set_value("user", "email", "test@example.org")
        commits = []
        for snapshot in (files, edits):
            for name, value in snapshot.items():
                path = tmp_path / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if value is None:
                    repo.index.remove([name], working_tree=True)
                else:
                    path.write_text(value)
                    repo.index.add([name])
            commits.append(repo.index.commit("fixture").hexsha)
        return analyze(repo, dict(base_commit=commits[0], target_commit=commits[1]))


def test_expo_graph(tmp_path):
    provider = "mobile/services/auth.ts"
    screen = "mobile/app/(auth)/signup.tsx"
    files = {
        "mobile/tsconfig.json": '{"compilerOptions":{"paths":{"@/*":["./*"]}}}',
        provider: "export const signup=()=>true",
        screen: "import {\n signup\n} from '@/services/auth'; export const Screen=()=> <Button onPress={signup}/>;",
        "mobile/app/index.ts": "export * from './(auth)/signup';",
        "mobile/app/index.test.ts": "import './index';",
        "mobile/other.js": "// require('./services/auth')",
        "other/services/auth.ts": "export const x=0",
    }
    r = compare(tmp_path, files, {provider: "export const signup=()=>false"})
    nodes = {n["id"]: n for n in r["nodes"]}
    assert nodes[screen]["depth"] == 1
    assert nodes["mobile/app/index.ts"]["depth"] == 2
    assert r["tests"] == ["mobile/app/index.test.ts"]
    assert len(nodes) == 4
    assert (
        next(e for e in r["evidence"] if e["id"] == nodes[screen]["refs"][0])["line"]
        == 3
    )


def test_readme_fallback(tmp_path):
    r = compare(
        tmp_path,
        {
            "lib/index.js": "export default 5",
            "index.jsx": "const lazy = () => import('./lib')",
            "test.cjs": "require('./lib')",
        },
        {"README.md": "docs"},
    )
    assert not r["nodes"] and not r["changed"]
    assert len(r["repository_graph"]["edges"]) == 2


def test_deleted_module_keeps_base_evidence(tmp_path):
    r = compare(
        tmp_path,
        {"auth.ts": "export default 0", "app.ts": "import auth from './auth.js'"},
        {"auth.ts": None},
    )
    assert any(n["id"] == "app.ts" and n["depth"] == 1 for n in r["nodes"])
    assert r["repository_graph"]["files"] == ["app.ts"]
    assert not r["repository_graph"]["edges"]
