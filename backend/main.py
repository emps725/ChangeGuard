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
        return repository_manager.clone(request.url)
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
