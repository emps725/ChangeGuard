from pathlib import Path
import os
import re

from git import GitCommandError, Repo


class GitDiffError(Exception):
    pass


class GitDiffService:
    def __init__(self, workspace_root: str | Path | None = None) -> None:
        configured_root = workspace_root or os.getenv(
            "CHANGEGUARD_WORKSPACE_ROOT",
            "./workspace",
        )
        self.workspace_root = Path(configured_root).resolve()

    def extract(
        self,
        repository_id: str,
        base_commit: str,
        target_commit: str,
    ) -> dict[str, object]:
        if not repository_id or not repository_id.isalnum():
            raise GitDiffError("Invalid repository identifier.")
        if not self._is_valid_commit_reference(base_commit):
            raise GitDiffError("Invalid base commit reference.")
        if not self._is_valid_commit_reference(target_commit):
            raise GitDiffError("Invalid target commit reference.")

        repository_path = (self.workspace_root / repository_id).resolve()
        if repository_path.parent != self.workspace_root:
            raise GitDiffError("Invalid repository workspace path.")
        if not repository_path.is_dir():
            raise GitDiffError("Repository is not registered.")

        try:
            repo = Repo(repository_path)
            base = repo.commit(base_commit)
            target = repo.commit(target_commit)
            diff_text = repo.git.diff(base.hexsha, target.hexsha)

            changed_files = [
                line
                for line in repo.git.diff(
                    "--name-status",
                    base.hexsha,
                    target.hexsha,
                ).splitlines()
                if line
            ]
        except GitCommandError as exc:
            raise GitDiffError(
                f"Could not compare commits: {exc.stderr or exc}"
            ) from exc
        except (ValueError, TypeError) as exc:
            raise GitDiffError("Base or target commit could not be resolved.") from exc

        return {
            "repository_id": repository_id,
            "repository_path": str(repository_path),
            "base_commit": base.hexsha,
            "target_commit": target.hexsha,
            "diff": diff_text,
            "changed_files": changed_files,
        }

    @staticmethod
    def _is_valid_commit_reference(reference: str) -> bool:
        if not reference or len(reference) > 128:
            return False
        if ".." in reference or "\\" in reference:
            return False
        return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", reference))
