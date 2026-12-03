"""The target files at their git ref: MAP and the map read what is committed on target.*.ref, not the working copy.

A target repository (target.repository, target.infrastructure) names a ref, for example main or a feature branch.
at_refs(scope) returns a copy of the scope in which the path of each target repository is a read-only snapshot of
that ref, and a list of what it read. The working copy stays as it is: a person can have another branch checked out.

The snapshot is `git archive` of the commit, extracted once into <cache>/<repository>/<commit>. The cache is
PIPEWRIGHT_SNAPSHOTS, or ~/.modernise/snapshots. A ref that git cannot resolve, a path that is not a git repository, or a
target with no ref keeps the working copy, and the list says why. The current state (ASSESS) is not changed.
"""
from __future__ import annotations

import copy
import io
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

from .core import target_repositories

DONE = ".pipewright-snapshot"   # written last: a folder without it is an interrupted extract


def cache_root() -> Path:
    return Path(os.environ.get("PIPEWRIGHT_SNAPSHOTS") or Path.home() / ".modernise" / "snapshots")


def git(path: Path, *args: str, binary: bool = False):
    p = subprocess.run(["git", "-C", str(path), *args], capture_output=True)
    if p.returncode:
        return None
    return p.stdout if binary else p.stdout.decode("utf-8", "replace").strip()


def resolve(path: Path, ref: str) -> tuple[str | None, str | None]:
    """(commit, the name that resolved): the ref, else origin/<ref>. A remote branch that is ahead of the local one wins
    only when the local one does not exist: the person decides when to pull."""
    for name in (ref, f"origin/{ref}"):
        sha = git(path, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        if sha:
            return sha, name
    return None, None


def safe_members(tar: tarfile.TarFile):
    """Regular files and folders inside the archive only: no absolute path, no "..", no link or device."""
    for m in tar.getmembers():
        p = Path(m.name)
        if p.is_absolute() or ".." in p.parts or not (m.isfile() or m.isdir()):
            continue
        yield m


def snapshot(path: Path, name: str, commit: str) -> Path:
    """The files of the commit, extracted once. Returns the folder.

    The files go straight into the folder, and the marker DONE is written last: a folder without it is an interrupted
    extract, and is made again. No rename: on Windows a scanner can hold the new files, and a rename then fails."""
    dest = cache_root() / name / commit[:12]
    if (dest / DONE).is_file():
        return dest
    data = git(path, "archive", "--format=tar", commit, binary=True)
    if data is None:
        raise RuntimeError(f"git archive {commit} failed in {path}")
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, members=list(safe_members(tar)))   # noqa: S202 - members are checked above
    (dest / DONE).write_text(commit, encoding="utf-8")
    return dest


KEYS = {"primary": "repository", "supporting": "infrastructure"}


def at_refs(scope: dict | None) -> tuple[dict | None, list[dict]]:
    """A copy of the scope whose target repositories point to a snapshot of their ref, and what was read.

    Each entry: {name, role, ref, commit, resolved, read: "git" | "working copy", why}."""
    if not scope:
        return scope, []
    out = copy.deepcopy(scope)
    read = []
    for t in target_repositories(scope):
        entry = (out.get("target") or {}).get(KEYS[t["role"]]) or {}
        path, ref = entry.get("path"), entry.get("ref")
        rec = {"name": t["name"], "role": t["role"], "ref": ref, "commit": None, "resolved": None, "read": "working copy", "why": None}
        if not path or not Path(path).is_dir():
            rec["why"] = "no path on this computer"
        elif not ref:
            rec["why"] = "no ref in SCOPE.yml"
        elif git(Path(path), "rev-parse", "--git-dir") is None:
            rec["why"] = "not a git repository"
        else:
            sha, name = resolve(Path(path), str(ref))
            if not sha:
                rec["why"] = f"git does not know the ref {ref}: fetch it, or change ref in SCOPE.yml"
            else:
                try:
                    entry["path"] = str(snapshot(Path(path), t["name"], sha))
                    rec.update(commit=sha[:12], resolved=name, read="git", working_copy=str(path))
                except (RuntimeError, OSError, tarfile.TarError) as e:
                    rec["why"] = f"snapshot failed: {e}"
        read.append(rec)
    return out, read


def describe(read: list[dict]) -> list[str]:
    """One line for each target repository, for the output of MAP and the notes of the map."""
    lines = []
    for r in read:
        if r["read"] == "git":
            lines.append(f"{r['name']}: read at {r['resolved']} ({r['commit']})")
        else:
            lines.append(f"{r['name']}: read from the working copy ({r['why']})")
    return lines
