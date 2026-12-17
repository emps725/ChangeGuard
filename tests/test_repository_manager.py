from pathlib import Path

import pytest

from backend.services.repository_manager import (
    RepositoryManager,
    RepositoryManagerError,
)


def test_rejects_file_repository_url(tmp_path: Path) -> None:
    manager = RepositoryManager(tmp_path)

    with pytest.raises(RepositoryManagerError, match="http:// or https://"):
        manager.clone("file:///tmp/example")


def test_rejects_credentials_in_repository_url(tmp_path: Path) -> None:
    manager = RepositoryManager(tmp_path)

    with pytest.raises(RepositoryManagerError, match="http:// or https://"):
        manager.clone("https://user:password@example.com/repo.git")
