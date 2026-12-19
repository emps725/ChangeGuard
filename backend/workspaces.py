"""Discover previous clones from Git metadata, including pre-upgrade folders."""

import re, os, subprocess, threading
from git import Repo
from fastapi import HTTPException

lock = threading.Lock()


def name(url):
    match = re.fullmatch(r"https://github[.]com/([\w.-]+)/([\w.-]+)/?", url, re.ASCII)
    if not match:
        return None
    owner, project = match.groups()
    project = project.removesuffix(".git")
    if not owner.strip(".") or not project.strip("."):
        return None
    return owner + "/" + project


def catalog(root):
    items = [
        dict(repository_id="servicechain", name="HTTP cascade demo"),
        dict(repository_id="demostore", name="Checkout demo"),
    ]
    for folder in sorted(root.iterdir()):
        if (
            not folder.name.isalnum()
            or folder.name == "demostore"
            or folder.is_symlink()
            or not (folder / ".git").is_dir()
        ):
            continue
        try:
            with Repo(folder) as repo:
                label = name(repo.remotes.origin.url)
                if label:
                    items.append(dict(repository_id=folder.name, name=label))
        except Exception:
            continue
    return items


def sync(repo, pr=None):
    url = repo.remotes.origin.url
    if not name(url):
        raise HTTPException(400, "Only public GitHub origins can be refreshed.")
    try:
        subprocess.run(
            [
                "git",
                "-c",
                "credential.helper=",
                "-c",
                "http.followRedirects=false",
                "fetch",
                "--prune",
                "--no-recurse-submodules",
                url,
                "+refs/heads/*:refs/remotes/origin/*",
                *([f"+refs/pull/{pr}/head:refs/changeguard/pr/{pr}"] if pr else []),
            ],
            cwd=repo.working_tree_dir,
            timeout=60,
            check=True,
            capture_output=True,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.SubprocessError:
        raise HTTPException(
            502,
            "Refresh failed. Check network and repository access. Saved commits remain available.",
        )


def branches(repo):
    refs = (
        [
            r.name.removeprefix("origin/")
            for r in repo.remotes.origin.refs
            if r.name != "origin/HEAD"
        ]
        if "origin" in repo.remotes
        else []
    )
    if not refs:
        return ["HEAD"]
    try:
        default = repo.remotes.origin.refs.HEAD.reference.name.removeprefix("origin/")
    except Exception:
        default = "main"
    return sorted(refs, key=lambda x: (x != default, x))


def revision(repo, branch):
    names = branches(repo)
    selected = branch or names[0]
    if selected not in names:
        raise HTTPException(400, "Branch unavailable. Reload branches.")
    return "HEAD" if selected == "HEAD" else "refs/remotes/origin/" + selected
