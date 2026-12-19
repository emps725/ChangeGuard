from backend import main, cascade, demo
from fastapi.testclient import TestClient
from git import Repo
import time


def test_pushed_commits(tmp_path, monkeypatch):
    # Git itself rewrites this fixture URL to local disk. No network is used.
    upstream = tmp_path / "fixture"
    remote = Repo.init(upstream, initial_branch="main")
    with remote.config_writer() as c:
        c.set_value("user", "name", "Tester")
        c.set_value("user", "email", "tests@example.org")

    def push(value):
        (upstream / "handler.py").write_text("value=" + str(value))
        remote.index.add(["handler.py"])
        return remote.index.commit("revision " + str(value)).hexsha

    first = push(1)
    remote.create_head("other")
    second = push(2)
    url = "https://github.com/sample/fixture"
    cfg = tmp_path / "gitconfig"
    cfg.write_text(f'[url "{upstream.as_uri()}"]\n    insteadOf = {url}\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(cfg))
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    root = tmp_path / "storage"
    root.mkdir()
    monkeypatch.setattr(main, "root", root)
    for svc in [main.repository_manager, main.diff_service]:
        monkeypatch.setattr(svc, "workspace_root", root)
    c = TestClient(main.app)
    repo = c.post("/repositories", json={"url": url}).json()
    assert "repository_id" in repo, repo
    rid = repo["repository_id"]
    assert repo in c.get("/repositories").json()
    assert c.post("/repositories", json={"url": url + ".git"}).json() == repo
    path = "/repositories/" + rid
    assert c.get(path + "/commits?branch=other").json()[0]["sha"] == first
    last = push(3)
    assert c.get(path + "/commits").json()[0]["sha"] == second
    assert c.post(path + "/refresh").status_code == 200
    assert c.get(path + "/commits").json()[0]["sha"] == last
    assert c.get(path + "/commits?offset=1").json()[0]["sha"] == second
    for repo_id, start, end in [
        (rid, second, last),
        ("servicechain", "HEAD~1", "HEAD"),
    ]:
        if repo_id == "servicechain":
            start = c.get("/repositories/servicechain/commits").json()[1]["sha"]
        key = c.post(
            "/analysis",
            json=dict(repository_id=repo_id, base_commit=start, target_commit=end),
        ).json()["id"]
        for _ in range(150):
            r = c.get("/analysis/" + key).json()
            if r["status"] not in ["pending", "running"]:
                break
            time.sleep(0.03)
        assert r["status"] == "completed", r
        if repo_id == rid:
            assert "+value=3" in r["diff"]
        else:
            assert len(r["cascades"]) == 2
            assert "KeyError" in r["cascades"][0]["reason"]
            assert r["cascades"][1]["path"] == [
                "GET /payment",
                "GET /order",
                "GET /notice",
            ]
    h = c.get("/analysis?repository_id=" + rid).json()
    assert len(h) == 1 and h[0]["target_commit"] == last

    import hashlib, hmac, json

    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "fixture")
    remote.git.update_ref("refs/pull/17/head", last)
    for kind, body in [
        ("push", dict(before=second, after=last, ref="refs/heads/main")),
        (
            "pull_request",
            dict(
                action="opened",
                number=17,
                pull_request=dict(base={"sha": second}, head={"sha": last}),
            ),
        ),
    ]:
        data = json.dumps(
            dict(repository={"full_name": "sample/fixture"}, **body)
        ).encode()
        headers = {
            "X-GitHub-Event": kind,
            "X-Hub-Signature-256": "sha256="
            + hmac.new(b"fixture", data, hashlib.sha256).hexdigest(),
        }
        event = c.post("/webhooks/github", content=data, headers=headers).json()
        assert not event["duplicate"]
        assert c.post("/webhooks/github", content=data, headers=headers).json()[
            "duplicate"
        ]
        for _ in range(150):
            report = c.get("/analysis/" + event["id"]).json()
            if report["status"] not in ["running", "pending"]:
                break
            time.sleep(0.03)
        assert report["status"] == "completed", report
        assert report["provider"] == "static" and report["target_commit"] == last
        assert report["base_commit"] == second


def test_route_deleted_or_ambiguous():
    src = '@app.get("/data")\ndef get():return {"value":1}'
    call = (
        '@app.get("/result")\ndef result():return httpx.get("http://svc/data").json()'
    )
    old = {"a.py": src, "b.py": call}
    assert "404" in cascade.predict(old, {"b.py": call})[0]["reason"]
    assert not cascade.predict(
        old, {**old, "c.py": src, "a.py": src.replace("value", "new")}
    )
    assert not cascade.predict(old, old)


def test_diff_without_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "root", tmp_path)
    monkeypatch.setattr(main.diff_service, "workspace_root", tmp_path)

    def limit(*args):
        raise main.graph.SnapshotLimit("Too large")

    monkeypatch.setattr(main.graph, "snapshot", limit)
    req = main.Analysis(
        repository_id="demostore", base_commit="baseline", target_commit="renamed"
    )
    run = {"id": "size", "created": time.time(), **req.model_dump()}
    main.worker(req, run)
    assert run["status"] == "partial" and run["diff_only"]
    assert "total_amount" in run["diff"] and run["risk"]["score"] is None


def test_cross_language_contract():
    base = {
        "pay.py": '@app.get("/pay")\ndef pay(uid:int):return {"amount":100}',
        "other/orders.ts": 'app.get("/order", async(req,res)=>{res.send(await axios.get("http://pay/pay"))})',
    }
    target = {
        **base,
        "pay.py": '@app.get("/pay")\ndef pay(uid:str,region:str):return {"amount":"100"}',
    }
    report = cascade.inspect_services(base, target)
    assert report["architecture"]["affected"] == ["GET /order"]
    assert len(report["contracts"][0]["issues"]) == 3
    assert report["cascades"][0]["signal"] == "contract"


def test_invalid_signature(monkeypatch):
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "fixture")
    assert TestClient(main.app).post("/webhooks/github", json={}).status_code == 403
    monkeypatch.delenv("GITHUB_WEBHOOK_SECRET")
    assert TestClient(main.app).post("/webhooks/github", json={}).status_code == 503


def test_linked_snapshots(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "root", tmp_path)
    for svc in [main.repository_manager, main.diff_service]:
        monkeypatch.setattr(svc, "workspace_root", tmp_path)
    demo.chain(tmp_path)
    with Repo(tmp_path / "servicechain") as repo:
        start = repo.head.commit.parents[0].hexsha
    req = main.Analysis(
        repository_id="servicechain",
        base_commit=start,
        target_commit="HEAD",
        linked=["demostore"],
    )
    run = {"id": "joined", "created": time.time(), **req.model_dump()}
    main.worker(req, run)
    assert run["status"] == "completed" and len(run["snapshots"]["demostore"]) == 40
