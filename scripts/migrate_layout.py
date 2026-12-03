#!/usr/bin/env python3
"""Move the run files of an older run folder to the subfolders of the current layout (see GLOSSARY.md: Run folder).

usage: migrate_layout.py <system> [--workspace <dir>] [--dry-run]

Moves each file that LAYOUT (pipewright/core.py) puts in data/ or raw/ from the top level of the run folder to its
subfolder. A file that git tracks moves with `git mv`, so the history follows it; any other file (for example the
evidence, which a target repository does not commit) moves with a plain rename. The content does not change, and
the names in the run stay the same, so the hashes that the steps recorded still match: no step turns stale.

It stops, and moves nothing, when a file is at the top level and in its subfolder: a person decides which to keep.
A run in the current layout has nothing to move. Run it again after a stop: it does the same checks.
It writes nothing else, and does not commit.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import old_layout, workspace_from_args  # noqa: E402
from pipewright.gitread import git_run  # noqa: E402


def tracked(run_dir: Path, name: str) -> bool:
    """True when git tracks the file or a file in the folder. False outside a git repository."""
    r = git_run(run_dir, "ls-files", "--", name)
    return r.ok and bool(r.out.strip())


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    d = ws.dir
    if not d.is_dir():
        raise SystemExit(f"no run folder: {d}")
    moves = old_layout(d)
    if not moves:
        print(f"{ws.system}: the run folder has the current layout. Nothing to move.")
        return 0
    both = [(n, p) for n, p in moves if (d / p).exists()]
    if both:
        for n, p in both:
            print(f"in both places: {n} and {p}", file=sys.stderr)
        print("Nothing moved. Keep one copy of each file, then run this again.", file=sys.stderr)
        return 1
    for n, p in moves:
        how = "git mv" if tracked(d, n) else "move"
        print(f"{how}: {n} -> {p}")
        if "--dry-run" in argv:
            continue
        (d / p).parent.mkdir(parents=True, exist_ok=True)
        if how == "git mv":
            r = git_run(d, "mv", "--", n, p)
            if not r.ok:
                raise SystemExit(f"git mv {n} failed: {r.error.strip()}")
        else:
            shutil.move(str(d / n), str(d / p))
    if "--dry-run" in argv:
        print(f"{len(moves)} files to move. Nothing moved (--dry-run).")
    else:
        print(f"moved {len(moves)} files. Check with status.py, then commit the renames.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
