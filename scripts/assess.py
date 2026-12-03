#!/usr/bin/env python3
"""ASSESS: run every script in order and write the run manifest.

usage: assess.py <system> [--workspace <dir>] [--skip-db]

Scripts: discover_repos, discover_db, find_references, find_writers, build_model, run_checks,
build_claims, render_assessment. Writes .modernise/analysis/<system>/data/run.json.

--skip-db reuses the database evidence of an earlier run, and says so in run.json.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import packs  # noqa: E402
from pipewright.core import PLUGIN_ROOT, current_and_target, sha16, workspace_from_args  # noqa: E402
from pipewright.gitread import git, repo_state  # noqa: E402
from pipewright.run import Run  # noqa: E402

SCRIPTS = ["discover_repos", "discover_db", "find_references", "find_writers", "build_model", "run_checks", "build_claims", "render_assessment"]


def versions(scope: dict | None = None, root: Path | None = None) -> dict:
    out = {"python": platform.python_version(), "platform": platform.platform()}
    try:
        import snowflake.connector as sc
        out["snowflake_connector"] = sc.__version__
    except Exception:
        out["snowflake_connector"] = None
    scripts = sorted((PLUGIN_ROOT / "scripts").rglob("*.py")) + packs.files("checks/catalogue.yml", scope, root)
    h = hashlib.sha256()
    for f in scripts:
        h.update(f.read_bytes())
    out["plugin_sha256"] = h.hexdigest()[:16]
    out["plugin_git"] = git(PLUGIN_ROOT, "rev-parse", "--short", "HEAD") or "not a git repository"
    out["packs"] = packs.fingerprint(scope, root)
    return out


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    scope = ws.scope()
    both = current_and_target(scope, ws.root)
    if both:          # the target repository would be read as the current pipeline
        raise SystemExit(f"{', '.join(both)} is in repositories, and it is the target repository or the workspace of the run. "
                         "A repository is current or target, not both. Move it to target.repository in SCOPE.yml, then run ASSESS again.")
    started = dt.datetime.now().isoformat(timespec="seconds")
    passthru = argv[1:]
    passthru = [a for a in passthru if a != "--skip-db"]
    scripts, ok = [], True
    for script in SCRIPTS:
        if script in ("discover_db", "find_writers") and "--skip-db" in argv:
            scripts.append({"script": script, "status": "skipped", "note": "database evidence reused from an earlier run"})
            continue
        t0 = time.time()
        p = subprocess.run([sys.executable, str(PLUGIN_ROOT / "scripts" / f"{script}.py"), ws.system, "--workspace", str(ws.root)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        lines = [l for l in p.stdout.splitlines() if l.strip()]
        scripts.append({"script": script, "status": "ok" if p.returncode == 0 else f"exit {p.returncode}", "seconds": round(time.time() - t0, 1),
                      "summary": lines[-3:] if lines else [], "stderr": [l for l in p.stderr.splitlines() if "Error" in l][-3:]})
        print(f"{script:>18}: {scripts[-1]['status']} ({scripts[-1]['seconds']}s) {lines[-1][:110] if lines else ''}")
        if p.returncode != 0 and script != "build_claims":
            ok = False
            break
        if p.returncode != 0:
            ok = False
    scope_text = (ws.dir / "SCOPE.yml").read_bytes()
    rn = Run(ws)   # read after the scripts above wrote the artefacts
    inventory = {r["name"]: r for r in rn.read("repo_inventory.json")}
    repos = []
    for r in scope["repositories"]:
        path = Path(r["path"])
        st, dirty_files = ("missing", []) if not path.exists() else repo_state(path)
        inv = inventory.get(r["name"], {})
        repos.append({"name": r["name"], "path": str(path), "status": st, "dirty_files": dirty_files,
                      "head": git(path, "rev-parse", "--short", "HEAD") or None if path.exists() else None,
                      "branch": git(path, "branch", "--show-current") if path.exists() else None,
                      "discovery_complete": inv.get("discovery_complete"), "git_failures": len(inv.get("git_failures") or []),
                      "extra_branches": {b: git(path, "rev-parse", "--short", b if "/" in b else f"origin/{b}") for b in r.get("branches", [])} if path.exists() else {}})
    model = rn.read("model.json")
    qlog = ws.file("db_queries.log")
    queries = [json.loads(l) for l in qlog.read_text(encoding="utf-8").splitlines() if l.strip()] if qlog.exists() else []
    ctx = model.get("context") or {}
    manifest = {
        "system": ws.system, "started_at": started, "finished_at": dt.datetime.now().isoformat(timespec="seconds"), "ok": ok,
        "scope_sha256": sha16(scope_text), "seeds": scope["seeds"], "search_roots": scope.get("search_roots", []),
        "repositories": repos,
        "database": {"connections": [d.get("connection") for d in scope["databases"]], "databases": [x for d in scope["databases"] for x in d.get("databases", [])],
                     "account": ctx.get("account"), "region": ctx.get("region"), "role": ctx.get("role"), "version": ctx.get("version"),
                     "queries": len(queries), "errors": sum(1 for q in queries if q.get("error")),
                     "evidence_from": "this run" if "--skip-db" not in argv else "an earlier run"},
        "tools": versions(scope, ws.root), "scripts": scripts,
    }
    rn.write("run.json", manifest)
    # the assessment is rendered again so that it includes this manifest; a failed render fails the run
    final = subprocess.run([sys.executable, str(PLUGIN_ROOT / "scripts" / "render_assessment.py"), ws.system, "--workspace", str(ws.root)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    if final.returncode != 0:
        ok = manifest["ok"] = False
        manifest["scripts"].append({"script": "render_assessment_final", "status": f"exit {final.returncode}",
                                  "stderr": [l for l in final.stderr.splitlines() if l.strip()][-3:]})
        rn.write("run.json", manifest)
        print(f"render_assessment_final: exit {final.returncode}")
    print(f"run manifest: {ws.file('run.json')} (ok={ok})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
