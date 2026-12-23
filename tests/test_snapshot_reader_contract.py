"""Behavioural contract for the commit-specific source reader (Stage 2).

``read(commit: str, path: str) -> str | None``
    text                 the file at that authorized commit
    None                 the path is certainly absent from that commit
    SnapshotUnavailable  anything else: the reader cannot vouch for an answer

The real reader belongs to Member 3 and does not exist here. To run the same
tests against it, set ``CHANGEGUARD_SNAPSHOT_READER=module:factory``, where

    factory(repo_path, base_commit, target_commit, max_bytes) -> reader

``max_bytes`` is the configured size limit; no particular value is assumed. A
reader with a ``close()`` method has it called. Without the variable, every test
of the real reader is skipped, which means it is NOT verified.

The fake below answers from an in-memory table, not from Git. Passing with it
shows that the cases are consistent and runnable, nothing about real reading.
"""

import hashlib
import importlib
import os
import stat
from pathlib import Path

import pytest
from git import Repo

from backend.ai import contracts as c
from backend.ai import evidence_validator as ev
from backend.ai import legacy_input as li
from tests.ai_fixtures import legacy_report
from tests.test_evidence_validator import GitSnapshots

ENV = "CHANGEGUARD_SNAPSHOT_READER"
LIMIT = 1000  # deliberately small: the contract is "the configured limit"
UNAVAILABLE = "<SnapshotUnavailable>"

# Path -> (kind, bytes). One table builds both the repository and the fake.
COMMON = {
    "app.py": ("file", b"import os\nvalue = 1\n"),
    "pkg/mod.py": ("file", b"x = 1\n"),
    "crlf.py": ("file", b"a = 1\r\nb = 2\r\n"),
    "latin.py": ("file", b"name = '\xff'\n"),
    "empty.py": ("file", b""),
    "at_limit.py": ("file", b"#" * LIMIT),
    "over_limit.py": ("file", b"#" * (LIMIT + 1)),
    "trap.py": ("file", b"open('EXECUTED', 'w').close()\n"),
    "link.py": ("symlink", b"app.py"),
    "vendor": ("submodule", b""),
    "broken.py": ("broken", b"this object is deleted after the commit\n"),
}
BASE_FILES = {**COMMON, "old.py": ("file", b"old = 1\n")}
TARGET_FILES = {
    **COMMON,
    "app.py": ("file", b"import os\nvalue = 2\n"),
    "new.py": ("file", b"new = 1\n"),
}

# name: (commit, path, expected)
CASES = {
    "base_text": ("base", "app.py", "import os\nvalue = 1\n"),
    "target_text": ("target", "app.py", "import os\nvalue = 2\n"),
    "nested": ("target", "pkg/mod.py", "x = 1\n"),
    "line_endings_kept": ("target", "crlf.py", "a = 1\r\nb = 2\r\n"),
    "non_utf8_replaced": ("target", "latin.py", "name = '\ufffd'\n"),
    "empty_file_is_not_absent": ("target", "empty.py", ""),
    "at_limit": ("target", "at_limit.py", "#" * LIMIT),
    "absent": ("target", "nope.py", None),
    "deleted_in_target": ("target", "old.py", None),
    "not_yet_in_base": ("base", "new.py", None),
    "wrong_case": ("target", "App.py", None),
    "below_a_file": ("target", "app.py/inner.py", None),
    "over_limit": ("target", "over_limit.py", UNAVAILABLE),
    "directory": ("target", "pkg", UNAVAILABLE),
    "symlink": ("target", "link.py", UNAVAILABLE),
    "submodule": ("target", "vendor", UNAVAILABLE),
    "missing_object": ("target", "broken.py", UNAVAILABLE),
    "third_commit": ("third", "app.py", UNAVAILABLE),
    "unknown_commit": ("f" * 40, "app.py", UNAVAILABLE),
    "symbolic_ref": ("HEAD", "app.py", UNAVAILABLE),
    "short_hash": ("short", "app.py", UNAVAILABLE),
    "upper_case_hash": ("upper", "app.py", UNAVAILABLE),
    "parent_traversal": ("target", "../app.py", UNAVAILABLE),
    "inner_traversal": ("target", "pkg/../app.py", UNAVAILABLE),
    "absolute_path": ("target", "/app.py", UNAVAILABLE),
    "backslash": ("target", "pkg\\mod.py", UNAVAILABLE),
    "drive_letter": ("target", "C:/app.py", UNAVAILABLE),
    "empty_path": ("target", "", UNAVAILABLE),
    "nul_byte": ("target", "app.py\0", UNAVAILABLE),
}


class FakeReader:
    """Injected stand-in that applies the contract to the tables above."""

    def __init__(self, store, base, target, max_bytes):
        self.store, self.allowed, self.limit = store, (base, target), max_bytes

    def read(self, commit, path):
        tree = self.store.get(commit)
        parts = path.split("/")
        if commit not in self.allowed or tree is None:
            raise ev.SnapshotUnavailable
        if not path or path[0] == "/" or "\\" in path or "\0" in path:
            raise ev.SnapshotUnavailable
        if ".." in parts or ":" in parts[0]:
            raise ev.SnapshotUnavailable
        if path not in tree:
            if any(p.startswith(path + "/") for p in tree):
                raise ev.SnapshotUnavailable  # a directory
            return None
        kind, data = tree[path]
        if kind != "file" or len(data) > self.limit:
            raise ev.SnapshotUnavailable
        return data.decode("utf8", "replace")


def build(path: Path):
    """Commit the tables with plumbing commands, so Windows rewrites nothing."""
    repo = Repo.init(path)
    repo.git.update_environment(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    scratch = path / ".git" / "scratch"

    def blob(data):
        scratch.write_bytes(data)
        return repo.git.hash_object("-w", "--no-filters", str(scratch))

    def commit(files, parent=None):
        repo.git.read_tree("--empty")
        for name, (kind, data) in files.items():
            mode = {"symlink": "120000", "submodule": "160000"}.get(kind, "100644")
            sha = "1" * 40 if kind == "submodule" else blob(data)
            repo.git.update_index("--add", "--cacheinfo", f"{mode},{sha},{name}")
        args = ["-p", parent] if parent else []
        tree = repo.git.write_tree("--missing-ok")
        return repo.git.commit_tree(tree, "-m", "c", *args)

    base = commit(BASE_FILES)
    target = commit(TARGET_FILES, base)
    third = commit({"app.py": ("file", b"third = 3\n")}, target)
    repo.git.update_ref("HEAD", third)

    broken = blob(COMMON["broken.py"][1])
    loose = path / ".git" / "objects" / broken[:2] / broken[2:]
    loose.chmod(stat.S_IWRITE)
    loose.unlink()
    scratch.unlink()

    # A dirty working tree: a reader must answer from commits, not from disk.
    (path / "app.py").write_text("WORKING TREE\n")
    (path / "nope.py").write_text("untracked\n")
    hook = path / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\ntouch EXECUTED\n")
    hook.chmod(0o755)
    repo.close()
    return dict(path=path, base=base, target=target, third=third)


@pytest.fixture(scope="module")
def repository(tmp_path_factory):
    return build(tmp_path_factory.mktemp("reader_contract"))


def real_factory():
    spec = os.environ.get(ENV)
    if not spec:
        pytest.skip(f"Member 3's reader not supplied ({ENV}); NOT verified")
    module, _, name = spec.partition(":")
    return getattr(importlib.import_module(module), name)


def make(kind, repository, target=None):
    args = (
        repository["path"],
        repository["base"],
        target or repository["target"],
        LIMIT,
    )
    if kind == "real":
        return real_factory()(*args)
    if kind == "naive":
        return GitSnapshots(Repo(repository["path"]))
    store = {repository["base"]: BASE_FILES, repository["target"]: TARGET_FILES}
    return FakeReader(store, args[1], args[2], LIMIT)


def close(reader):
    for item in (reader, getattr(reader, "repo", None)):
        if hasattr(item, "close"):
            item.close()


@pytest.fixture(params=["fake", "real"])
def reader(request, repository):
    made = make(request.param, repository)
    yield made
    close(made)


def commit_for(repository, key):
    if key in ("base", "target", "third"):
        return repository[key]
    if key == "short":
        return repository["target"][:12]
    if key == "upper":
        return repository["target"].upper()
    return key


def answer(reader, commit, path):
    try:
        return reader.read(commit, path)
    except ev.SnapshotUnavailable:
        return UNAVAILABLE
    except Exception as exc:  # the wrong exception breaks the contract
        return f"<{type(exc).__name__}>"


def outcomes(reader, repository):
    return {
        name: answer(reader, commit_for(repository, key), path)
        for name, (key, path, _) in CASES.items()
    }


# --- The reader contract: each test runs for the fake and the real reader ----


@pytest.mark.parametrize("name", CASES)
def test_read(reader, repository, name):
    key, path, expected = CASES[name]
    assert answer(reader, commit_for(repository, key), path) == expected


@pytest.mark.parametrize("kind", ["fake", "real"])
def test_authorized_commit_that_does_not_exist_is_unavailable(kind, repository):
    reader = make(kind, repository, target="e" * 40)
    try:
        assert answer(reader, "e" * 40, "app.py") == UNAVAILABLE
    finally:
        close(reader)


def test_answers_are_deterministic(reader, repository):
    assert outcomes(reader, repository) == outcomes(reader, repository)


def fingerprint(root: Path):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


# The fake never touches disk, so the simple Git mock stands in for it here.
@pytest.mark.parametrize("kind", ["naive", "real"])
def test_reading_changes_nothing_and_runs_nothing(kind, repository):
    reader = make(kind, repository)
    before = fingerprint(repository["path"])
    try:
        outcomes(reader, repository)
    finally:
        close(reader)
    assert fingerprint(repository["path"]) == before
    assert not list(repository["path"].rglob("EXECUTED"))
    assert not Path("EXECUTED").exists()


def test_the_cases_catch_a_reader_that_breaks_the_contract(repository):
    reader = make("naive", repository)
    try:
        got = outcomes(reader, repository)
    finally:
        close(reader)
    failed = {name for name, (_, _, want) in CASES.items() if got[name] != want}
    assert {"directory", "symlink", "over_limit", "third_commit"} <= failed
    assert not {"base_text", "target_text", "absent"} & failed


# --- How the validator and adapter treat each answer (fake readers) ----------

BASE, TARGET = "a" * 40, "b" * 40
IDENTITY = c.AnalysisIdentity(
    analysis_id="a1", repository_id="r1", base_commit=BASE, target_commit=TARGET
)
SOURCE = "import os\r\nvalue = 2\r\n"


class Scripted:
    def __init__(self, result):
        self.result, self.asked = result, []

    def read(self, commit, path):
        self.asked.append((commit, path))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def check(reader, **over):
    item = dict(
        id="E1",
        commit=TARGET,
        path="app.py",
        start_line=2,
        end_line=2,
        snippet="value = 2",
    )
    item.update(over)
    found = ev.validate_evidence(IDENTITY, [item], reader)["E1"]
    return found.verdict.value, found.codes


@pytest.mark.parametrize(
    "result,expected",
    [
        (SOURCE, ("supported", ())),
        (None, ("rejected", ("file_not_found",))),
        (ev.SnapshotUnavailable("SECRET"), ("unresolved", ("snapshot_unavailable",))),
        (OSError("SECRET"), ("unresolved", ("snapshot_unavailable",))),
        (TimeoutError(), ("unresolved", ("snapshot_unavailable",))),
        (b"value = 2\n", ("unresolved", ("source_unreadable_or_too_large",))),
        (
            "#" * (ev.MAX_FILE_CHARS + 1),
            ("unresolved", ("source_unreadable_or_too_large",)),
        ),
    ],
    # Explicit: pytest puts the id in an environment variable.
    ids=["text", "absent", "unavailable", "os", "timeout", "bytes", "too_large"],
)
def test_validator_separates_absent_from_unavailable(result, expected):
    assert check(Scripted(result)) == expected


def test_no_reader_is_unresolved():
    assert check(None) == ("unresolved", ("snapshot_unavailable",))


@pytest.mark.parametrize(
    "over,code",
    [
        (dict(start_line=9, end_line=9), "line_out_of_range"),
        (dict(snippet="value = 3"), "snippet_mismatch"),
        (dict(start_line=1, end_line=1), "snippet_mismatch"),
    ],
)
def test_line_and_snippet_checks_still_apply(over, code):
    assert check(Scripted(SOURCE), **over) == ("rejected", (code,))


@pytest.mark.parametrize(
    "over,code",
    [
        (dict(commit="c" * 40), "unauthorized_commit"),
        (dict(path="../app.py"), "invalid_path"),
        (dict(path="/app.py"), "invalid_path"),
        (dict(path="app.py\0"), "invalid_path"),
    ],
)
def test_validator_rejects_bad_requests_without_reading(over, code):
    reader = Scripted(SOURCE)
    assert check(reader, **over) == ("rejected", (code,))
    assert reader.asked == []


@pytest.mark.parametrize("result", [ev.SnapshotUnavailable("SECRET"), None])
def test_adapter_flags_source_that_cannot_be_read(result):
    record = legacy_report()
    record.update(
        status="completed", diff="-a\n+b\n", contracts=[], cascades=[],
        removed_fields=[],
    )
    out = li.request_from_record(record, Scripted(result))
    assert li.Notice.SOURCE_UNAVAILABLE in out.notices
    assert "SECRET" not in out.model_dump_json()
