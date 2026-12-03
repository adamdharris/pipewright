#!/usr/bin/env python3
"""ASSESS, part 3: reverse lookup for database objects that no scoped repo explains.

usage: find_references.py <system> [--workspace <dir>]

For each relevant database object with no repo evidence, search the folders in
SCOPE.yml `search_roots` (outside the scoped repos) for its name. A hit is
evidence that another repo reads or writes the object. A miss is recorded too:
it becomes an UNKNOWN ("no producer found").

Writes .modernise/analysis/<system>/raw/evidence/lookup.jsonl
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import COMMENT_RE, PLUGIN_ROOT, Evidence, EvidenceLog, is_secret_file, read_evidence, workspace_from_args  # noqa: E402

TEXT_EXT = {".sql", ".py", ".yml", ".yaml", ".ipynb", ".tf", ".toml", ".sh"}  # code and config only, not docs
LOOKUP_KINDS = {"external_reference", "no_reference_found", "lookup_skipped", "lookup_worktrees_skipped"}
GRANT_RE = re.compile(r"(?i)^\s*(grant|revoke)\b")
SKIP_DIRS = {".git", "node_modules", "target", "dbt_packages", ".venv", "venv", "__pycache__", "logs", ".modernise", ".publish"}


def classify(lines: list[str], rx: re.Pattern) -> tuple[int, str, str]:
    """How a file names an object: the first line that is not a comment, and the use: comment (in a comment
    only), grant (in GRANT or REVOKE statements only) or use (in code)."""
    naming = [(i + 1, l) for i, l in enumerate(lines) if rx.search(l)]
    code = [(n, l) for n, l in naming if not COMMENT_RE.match(l)]
    ln, line = (code or naming)[0]
    usage = "comment" if not code else "grant" if all(GRANT_RE.match(l) for _, l in code) else "use"
    return ln, line, usage


def unexplained_objects(evidence: list[dict]) -> list[str]:
    repo_text = " ".join(e["subject"].upper() + " " + e["excerpt"].upper() for e in evidence if e["source"] == "repo")
    out = []
    for e in evidence:
        if e["source"] != "db" or e["kind"] not in ("db_table", "db_view", "db_stage", "db_procedure", "db_task", "db_pipe"):
            continue
        name = e["subject"].split(".")[-1].upper()
        if not re.search(rf"(?<![A-Z0-9_]){re.escape(name)}(?![A-Z0-9_])", repo_text):
            out.append(e["subject"])
    return sorted(set(out))


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    scope = ws.scope()
    roots = [Path(r) for r in scope.get("search_roots", [])]
    scoped = [Path(r["path"]).resolve() for r in scope["repositories"]]
    # Ignore this script's own earlier output: it must not explain the objects it looks for.
    evidence = [e for e in read_evidence(ws) if e["kind"] not in LOOKUP_KINDS]
    targets = unexplained_objects(evidence)
    log = EvidenceLog(ws.path("evidence", "lookup.jsonl"))
    if not roots:
        print("no search_roots in SCOPE.yml: reverse lookup skipped")
        for t in targets:
            log.add(Evidence("repo", "lookup_skipped", t, f"lookup:{t}", "no search_roots configured", {}, True))
        log.write()
        return 0
    names = {t: re.compile(rf"(?i)(?<![a-z0-9_]){re.escape(t.split('.')[-1])}(?![a-z0-9_])") for t in targets}
    hits: dict[str, int] = {t: 0 for t in targets}
    worktrees = set()
    for root in roots:
        for top in root.iterdir() if root.is_dir() else []:
            if (top / ".git").is_file():          # a git worktree: same repo as its main checkout
                worktrees.add(top.resolve())
    if worktrees:
        log.add(Evidence("repo", "lookup_worktrees_skipped", "worktrees", "lookup:worktrees",
                         f"{len(worktrees)} git worktrees skipped: " + ", ".join(sorted(w.name for w in worktrees))[:180],
                         {"worktrees": sorted(w.name for w in worktrees)}, True))
    for root in roots:
        for f in root.rglob("*"):
            if not f.is_file() or f.suffix.lower() not in TEXT_EXT or any(p in SKIP_DIRS for p in f.parts):
                continue
            if any(str(f.resolve()).startswith(str(w)) for w in worktrees):
                continue
            rf = f.resolve()
            # the scoped repos, the workspace and this plugin are not consumers
            if any(str(rf).startswith(str(s)) for s in scoped) or str(rf).startswith(str(ws.root)) or str(rf).startswith(str(PLUGIN_ROOT)):
                continue
            rel = f.relative_to(root).as_posix()
            if is_secret_file(rel) or f.stat().st_size > 2_000_000:
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            lines = text.splitlines()
            for t, rx in names.items():
                if hits[t] >= 5 or not rx.search(text):
                    continue
                ln, line, usage = classify(lines, rx)
                repo = rel.split("/", 1)[0]
                short = re.escape(t.split(".")[-1])
                defines = bool(re.search(rf"(?is)\bcreate\s+(?:or\s+replace\s+)?(?:secure\s+)?(?:view|table|procedure|function|task|stage)\s+(?:if\s+not\s+exists\s+)?[\w.\"]*{short}\b", text))
                log.add(Evidence("repo", "external_reference", t, f"{repo}:{rel.split('/', 1)[-1]}:{ln}", line,
                                 {"outside_scope": True, "root": str(root), "defines": defines, "usage": usage}, True))
                hits[t] += 1
    for t, n in hits.items():
        if n == 0:
            log.add(Evidence("repo", "no_reference_found", t, f"lookup:{t}", f"no file under {', '.join(map(str, roots))} names this object", {}, True))
    log.write()
    print(f"{len(targets)} objects with no repo evidence; {sum(1 for n in hits.values() if n)} found elsewhere")
    for t, n in sorted(hits.items(), key=lambda x: -x[1]):
        print(f"  {'found ' + str(n) if n else 'not found'}: {t}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
