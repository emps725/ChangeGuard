from backend import workspaces as ws
from dotenv import load_dotenv

load_dotenv()
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.services.diff_service import GitDiffError, GitDiffService
from backend.services.repository_manager import (
    RepositoryManager,
    RepositoryManagerError,
)

app = FastAPI(
    title="ChangeGuard API",
    description="Backend API for software change impact analysis.",
    version="0.1.0",
)

repository_manager = RepositoryManager()
diff_service = GitDiffService()


class RepositoryRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2048)


class DiffRequest(BaseModel):
    repository_id: str = Field(min_length=1, max_length=128)
    base_commit: str = Field(min_length=1, max_length=128)
    target_commit: str = Field(min_length=1, max_length=128)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/repositories")
def register_repository(request: RepositoryRequest) -> dict[str, str]:
    try:
        label = ws.name(request.url)
        if not label:
            raise HTTPException(400, "Use an HTTPS github.com owner/repository URL")
        with ws.lock:
            for item in ws.catalog(root):
                if item["name"].lower() == label.lower():
                    return item
            info = repository_manager.clone(request.url)
            return {"repository_id": info["repository_id"], "name": label}
    except RepositoryManagerError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.post("/diff")
def extract_diff(request: DiffRequest) -> dict[str, object]:
    try:
        return diff_service.extract(
            repository_id=request.repository_id,
            base_commit=request.base_commit,
            target_commit=request.target_commit,
        )
    except GitDiffError as exc:
        return JSONResponse(status_code=400, content={"detail": str(exc)})


from fastapi import HTTPException, Request
from backend.events import delivery
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from git import Repo
from concurrent.futures import ThreadPoolExecutor
import time, sqlite3, json, uuid, re
from contextlib import closing
from backend import agents, graph, demo

pool = ThreadPoolExecutor(2)
root = repository_manager.workspace_root


def database():
    db = sqlite3.connect(root / "runs.db")
    db.execute(
        "create table if not exists runs(id text primary key, created real, data text)"
    )
    return db


def save(record):
    with closing(database()) as db:
        db.execute(
            "insert or replace into runs values(?,?,?)",
            (record["id"], record["created"], json.dumps(record)),
        )
        db.commit()


class Analysis(DiffRequest):
    linked: list[str] = Field(default_factory=list, max_length=3)
    provider: str = "static"
    cloud_consent: bool = False


@app.get("/models")
def models():
    return agents.options()


@app.get("/repositories")
def repositories():
    return ws.catalog(root)


def checkout(rid):
    if rid == "demostore":
        demo.fixture(root)
    if rid == "servicechain":
        demo.chain(root)
    try:
        return Repo(repository_manager.get_repository_path(rid))
    except Exception:
        raise HTTPException(404, "Repository unavailable in this workspace.")


@app.post("/repositories/{rid}/refresh")
def refresh(rid: str):
    with ws.lock, checkout(rid) as repo:
        if rid not in ("demostore", "servicechain"):
            ws.sync(repo)
        return ws.branches(repo)


@app.get("/repositories/{rid}/branches")
def branches(rid: str):
    with checkout(rid) as repo:
        return ws.branches(repo)


@app.get("/repositories/{rid}/commits")
def commits(rid: str, branch: str = "", offset: int = 0):
    with checkout(rid) as repo:
        ref = ws.revision(repo, branch)
        try:
            return [
                dict(
                    sha=c.hexsha,
                    title=c.summary[:100],
                    parent=c.parents[0].hexsha if c.parents else None,
                )
                for c in repo.iter_commits(ref, max_count=60, skip=max(offset, 0))
            ]
        except Exception:
            raise HTTPException(400, "No readable commits on this branch.")


def worker(req, r):
    def progress(step):
        r.update(stage=step, status="running")
        save(r)

    try:
        progress("Reading commits")
        if req.repository_id == "servicechain":
            demo.chain(root)
        if req.repository_id == "demostore":
            demo.fixture(root)
        if r.get("trigger"):
            progress("Fetching event commits")
            with ws.lock, checkout(req.repository_id) as event_repo:
                ws.sync(event_repo, r.get("pr"))
                head = event_repo.commit(req.target_commit)
                if r.get("pr"):
                    common = event_repo.merge_base(req.base_commit, head)
                    if not common:
                        raise ValueError("No common history for pull request.")
                    req.base_commit = common[0].hexsha
                elif req.base_commit == "0" * 40:
                    if not head.parents:
                        raise ValueError("First commit has no parent to compare.")
                    req.base_commit = head.parents[0].hexsha
        diff = diff_service.extract(
            req.repository_id, req.base_commit, req.target_commit
        )
        folder = diff.pop("repository_path")
        progress("Mapping dependencies")
        with Repo(folder) as repo:
            raw = repo.git.diff(
                "--name-status", "-z", "-M", diff["base_commit"], diff["target_commit"]
            ).rstrip("\0")
            it = iter(raw.split("\0") if raw else [])
            files = []
            for flag in it:
                path = next(it)
                files.append(
                    dict(
                        status=flag[0],
                        old_path=None if flag == "A" else path,
                        new_path=(
                            next(it)
                            if flag[0] in "RC"
                            else None if flag == "D" else path
                        ),
                    )
                )
            diff["files"] = files
            r.update(diff)
            try:
                linked = {}
                r["snapshots"] = {}
                for rid in req.linked:
                    with checkout(rid) as other:
                        sha = other.commit(ws.revision(other, "")).hexsha
                        r["snapshots"][rid] = sha
                        sources = {
                            **graph.snapshot(other, sha),
                            **graph.scripts(other, sha),
                        }
                        linked.update({f"{rid}/{k}": v for k, v in sources.items()})
                r.update(graph.analyze(repo, diff, linked))

            except graph.SnapshotLimit as exc:
                r.update(
                    status="partial",
                    nodes=[],
                    edges=[],
                    changed=[],
                    cascades=[],
                    tests=[],
                    eligible=0,
                    evidence=[],
                    limitations=[str(exc)],
                    diff_only=True,
                )

        if len(r["diff"]) > 120000:
            r["diff"] = r["diff"][:120000]
            r["limitations"].append("Diff truncated.")
        agents.run(r, req.provider, progress)
        if r.get("diff_only"):
            r["summary"] = "Only Git changes are available. " + r["limitations"][0]
            r["risk"] = agents.score(None, None, None)
        if r["status"] != "partial":
            r["status"] = "completed"
        r["stage"] = "Finished"
    except Exception as e:
        r.update(
            status="failed",
            stage=(
                str(e)
                if isinstance(e, (GitDiffError, ValueError))
                else "Could not analyze these commits."
            ),
            error=type(e).__name__,
        )
    save(r)


@app.post("/analysis", status_code=202)
def start(req: Analysis):
    if req.linked:
        known = {x["repository_id"] for x in ws.catalog(root)} - {req.repository_id}
        if not set(req.linked) <= known:
            raise HTTPException(400, "Choose other saved repositories")

    if req.provider == "gemini" and not req.cloud_consent:
        raise HTTPException(400, "Cloud consent required")
    if req.provider != "static" and req.provider not in agents.options():
        raise HTTPException(400, "Model unavailable")
    record = dict(
        id=uuid.uuid4().hex,
        created=time.time(),
        status="pending",
        stage="Queued",
        **req.model_dump(),
    )
    save(record)
    pool.submit(worker, req, record)
    return {"id": record["id"]}


@app.post("/webhooks/github", status_code=202)
async def webhook(request: Request):
    event = await delivery(request)
    if not event:
        return {"ignored": True}
    name, base, target, label, number, key = event
    rid = next(
        (
            item["repository_id"]
            for item in ws.catalog(root)
            if item["name"].lower() == name and "/" in name
        ),
        None,
    )
    if not rid:
        raise HTTPException(404, "Import the repository first")
    req = Analysis(repository_id=rid, base_commit=base, target_commit=target)
    record = dict(
        id=key,
        created=time.time(),
        trigger=label,
        pr=number,
        status="pending",
        stage="Queued",
        **req.model_dump(),
    )
    with closing(database()) as db:
        created = db.execute(
            "insert or ignore into runs values(?,?,?)",
            (key, record["created"], json.dumps(record)),
        ).rowcount
        db.commit()
    if created:
        pool.submit(worker, req, record)
    return {"id": key, "duplicate": not created}


@app.get("/analysis")
def history(repository_id: str = ""):
    ids = [repository_id]
    if repository_id:
        catalog = ws.catalog(root)
        label = next(
            (x["name"].lower() for x in catalog if x["repository_id"] == repository_id),
            None,
        )
        ids.extend(x["repository_id"] for x in catalog if x["name"].lower() == label)
    placeholders = ",".join("?" for _ in ids)
    with closing(database()) as db:
        return [
            {
                k: r[k]
                for k in (
                    "id",
                    "created",
                    "repository_id",
                    "status",
                    "provider",
                    "base_commit",
                    "target_commit",
                )
            }
            | dict(
                trigger=r.get("trigger", "Manual"),
                score=r.get("risk", {}).get("score"),
                affected=len(r.get("architecture", {}).get("affected", [])),
                contracts=len(r.get("contracts", [])),
            )
            for (data,) in db.execute(
                f"select data from runs where ?='' or json_extract(data,'$.repository_id') in ({placeholders}) order by created desc",
                [repository_id, *ids],
            )
            for r in [json.loads(data)]
        ]


@app.get("/analysis/{key}")
def report(key: str):
    with closing(database()) as db:
        row = db.execute("select data from runs where id=?", (key,)).fetchone()
        if not row:
            raise HTTPException(404, "Unknown analysis")
        return json.loads(row[0])


dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
if dist.exists():
    app.mount("/", StaticFiles(directory=dist, html=True))
