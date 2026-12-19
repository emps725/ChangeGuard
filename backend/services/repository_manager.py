import os
import shutil
import uuid
from pathlib import Path
from urllib.parse import urlparse

import subprocess


class RepositoryManagerError(Exception):
    pass


class RepositoryManager:
    def __init__(self, workspace_root: str | Path | None = None) -> None:
        configured_root = workspace_root or os.getenv(
            "CHANGEGUARD_WORKSPACE_ROOT",
            "./workspace",
        )
        self.workspace_root = Path(configured_root).resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)

    def clone(self, repository_url: str) -> dict[str, str]:
        if not self._is_supported_url(repository_url):
            raise RepositoryManagerError("Repository URL must use http:// or https://.")

        repository_id = uuid.uuid4().hex
        destination = (self.workspace_root / repository_id).resolve()

        if destination.parent != self.workspace_root:
            raise RepositoryManagerError("Invalid repository workspace path.")

        try:
            subprocess.run(
                [
                    "git",
                    "clone",
                    "--no-checkout",
                    "--",
                    repository_url,
                    str(destination),
                ],
                check=True,
                capture_output=True,
                env={
                    **os.environ,
                    "GIT_TERMINAL_PROMPT": "0",
                    "GIT_CONFIG_COUNT": "2",
                    "GIT_CONFIG_KEY_0": "credential.helper",
                    "GIT_CONFIG_VALUE_0": "",
                    "GIT_CONFIG_KEY_1": "http.followRedirects",
                    "GIT_CONFIG_VALUE_1": "false",
                },
                timeout=60,
            )
        except subprocess.SubprocessError as exc:
            shutil.rmtree(destination, ignore_errors=True)
            raise RepositoryManagerError(
                "Could not clone public repository within 60 seconds. Check Git and the URL."
            ) from exc
        except (OSError, ValueError) as exc:
            shutil.rmtree(destination, ignore_errors=True)
            raise RepositoryManagerError(
                f"Could not create repository workspace: {exc}"
            ) from exc

        return {
            "repository_id": repository_id,
            "repository_path": str(destination),
        }

    def get_repository_path(self, repository_id: str) -> Path:
        if not repository_id or not repository_id.isalnum():
            raise RepositoryManagerError("Invalid repository identifier.")

        candidate = (self.workspace_root / repository_id).resolve()
        if candidate.parent != self.workspace_root or not candidate.is_dir():
            raise RepositoryManagerError("Repository is not registered.")

        return candidate

    @staticmethod
    def _is_supported_url(repository_url: str) -> bool:
        parsed = urlparse(repository_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return False
        if parsed.username or parsed.password:
            return False
        return True
