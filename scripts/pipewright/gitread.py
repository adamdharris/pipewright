"""Read-only Git calls that tell a failed read from an empty result."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import NamedTuple


class GitResult(NamedTuple):
    ok: bool
    out: str
    error: str


def git_run(repo: Path, *args: str, ok_codes: tuple[int, ...] = (0,)) -> GitResult:
    """Run git and decode its output as UTF-8. Some commands use an exit code to mean "not found"; list those in ok_codes."""
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    except Exception as exc:
        return GitResult(False, "", f"{type(exc).__name__}: {exc}")
    if p.returncode not in ok_codes:
        return GitResult(False, p.stdout, (p.stderr or "").strip()[:300] or f"exit {p.returncode}")
    return GitResult(True, p.stdout, "")


def git(repo: Path, *args: str) -> str:
    """Stripped output, or an empty string when git fails, even if it wrote to stdout. Use git_run to tell the two apart."""
    r = git_run(repo, *args)
    return r.out.strip() if r.ok else ""


def repo_state(path: Path) -> tuple[str, list[str]]:
    """clean, dirty or unknown, with the changed paths. A failed status read is unknown, never clean."""
    r = git_run(path, "status", "--porcelain")
    if not r.ok:
        return "unknown", []
    lines = [l for l in r.out.splitlines() if l.strip()]
    # a renamed path is "old -> new"; the new path is the one in the working copy
    return ("dirty" if lines else "clean"), sorted(l[3:].split(" -> ")[-1].strip('"') for l in lines)
