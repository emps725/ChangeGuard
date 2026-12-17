from pathlib import Path

import pytest
from git import Repo

from backend.services.diff_service import GitDiffError, GitDiffService


def create_repository(tmp_path: Path) -> tuple[Path, str, str]:
    repo_path = tmp_path / "fixture"
    repo = Repo.init(repo_path)
    repo.config_writer().set_value("user", "name", "ChangeGuard Test").release()
    repo.config_writer().set_value(
        "user",
        "email",
        "changeguard@example.com",
    ).release()

    first_file = repo_path / "example.txt"
    first_file.write_text("first\n", encoding="utf-8")
    repo.index.add(["example.txt"])
    first_commit = repo.index.commit("Baseline").hexsha

    first_file.write_text("second\n", encoding="utf-8")
    repo.index.add(["example.txt"])
    second_commit = repo.index.commit("Update").hexsha
    repo.close()

    return repo_path, first_commit, second_commit


def test_extracts_diff(tmp_path: Path) -> None:
    repository_path, base_commit, target_commit = create_repository(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    repository_id = "fixture"
    repository_path.rename(workspace / repository_id)

    result = GitDiffService(workspace).extract(
        repository_id,
        base_commit,
        target_commit,
    )

    assert result["repository_id"] == repository_id
    assert result["base_commit"] == base_commit
    assert result["target_commit"] == target_commit
    assert "-first" in str(result["diff"])
    assert "+second" in str(result["diff"])
    assert result["changed_files"] == ["M\texample.txt"]


def test_empty_diff(tmp_path: Path) -> None:
    repository_path, base_commit, _ = create_repository(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    repository_id = "fixture"
    repository_path.rename(workspace / repository_id)

    result = GitDiffService(workspace).extract(
        repository_id,
        base_commit,
        base_commit,
    )

    assert result["diff"] == ""
    assert result["changed_files"] == []


def test_invalid_commit_reference(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with pytest.raises(GitDiffError, match="Invalid base"):
        GitDiffService(workspace).extract("fixture", "../bad", "HEAD")
