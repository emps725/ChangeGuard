from backend import main, agents
from fastapi.testclient import TestClient
import time


def test_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "root", tmp_path)
    monkeypatch.setattr(main.diff_service, "workspace_root", tmp_path)
    c = TestClient(main.app)
    key = c.post(
        "/analysis",
        json=dict(
            repository_id="demostore", base_commit="baseline", target_commit="renamed"
        ),
    ).json()["id"]
    for _ in range(100):
        r = c.get("/analysis/" + key).json()
        if r["status"] not in ("pending", "running"):
            break
        time.sleep(0.05)
    assert r["status"] == "completed", r
    assert len(r["nodes"]) == 5
    assert r["tests"] == ["test_store.py"]
    assert r["removed_fields"][0]["field"] == "amount"
    assert r["risk"]["level"] == "medium"
    assert c.get("/analysis").json()[0]["id"] == key

    def fake(p, task, data, schema):
        return {
            agents.Code: dict(summary="Test", compatibility="possible"),
            agents.Findings: dict(
                findings=[dict(file="fake", refs=["E100"], reason="bad")]
            ),
            agents.Advice: dict(proposed_tests=["contract"], recommendations=[]),
        }[schema]

    agents.run(r, "ollama/test", lambda s: None, fake)
    assert len(r["agents"]) == 5 and not r["findings"] and r["summary"] == "Test", r
    assert agents.score(100, 100, None)["score"] is None
    assert agents.score(100, 100, 100)["level"] == "high"


def test_demo_regression(tmp_path):
    # Execute only this project's own generated fixture, never a submitted repository.
    import sys, subprocess
    from git import Repo

    main.demo.fixture(tmp_path)
    with Repo(tmp_path / "demostore") as repo:
        for tag in ["baseline", "renamed"]:
            folder = tmp_path / tag
            folder.mkdir()
            for blob in repo.commit(tag).tree.blobs:
                (folder / blob.name).write_bytes(blob.data_stream.read())
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from test_store import test_checkout; test_checkout()",
                ],
                cwd=folder,
                capture_output=True,
                text=True,
            )
            if tag == "baseline":
                assert result.returncode == 0, result.stderr
            else:
                assert result.returncode and "KeyError: 'amount'" in result.stderr


def test_consent():
    client = TestClient(main.app)
    assert (
        client.post(
            "/analysis",
            json=dict(
                repository_id="demostore",
                base_commit="baseline",
                target_commit="renamed",
                provider="gemini",
            ),
        ).status_code
        == 400
    )
