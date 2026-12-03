#!/usr/bin/env python3
"""Run ASSESS, MAP, PLAN and REPORT in order. Stop at the first step that fails.

usage: modernise.py <system> [--workspace <dir>] [--skip-db] [--stale | --from <step> | --only <step>] [--list]

--skip-db      is passed to ASSESS: it reuses the database evidence of an earlier run.
--stale        starts at the first step that status.py finds stale or not run, and runs the steps after it.
               It does not run a step that is only marked "check": a person decides those.
--from <step>  starts at the step (assess, map, plan or report), and runs the steps after it.
--only <step>  runs that step only, for example --only report to render the pages again.
--list         prints the steps that it would run, and runs nothing. ASSESS queries the database: the
               /pipewright:run skill uses --list to ask the person before ASSESS runs.
With no step option, it runs all steps. BUILD and PROVE are not part of this plugin yet.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import PLUGIN_ROOT, opt, workspace_from_args  # noqa: E402

LABELS = ["ASSESS", "MAP", "PLAN", "REPORT"]
STEPS = [("ASSESS", "assess.py"), ("MAP", "build_topology.py"), ("PLAN", "build_plan.py"),
          ("PLAN", "render_plan.py"), ("REPORT", "render_report.py"),
          ("REPORT", "render_topology_html.py"), ("REPORT", "render_html.py")]


def step_label(name: str) -> str:
    label = (name or "").upper()
    if label not in LABELS:
        raise SystemExit(f"{name}: not a step. The steps are {', '.join(l.lower() for l in LABELS)}.")
    return label


def steps_from(name: str) -> list[tuple[str, str]]:
    first = step_label(name)
    return [x for x in STEPS if LABELS.index(x[0]) >= LABELS.index(first)]


def steps_only(name: str) -> list[tuple[str, str]]:
    label = step_label(name)
    return [x for x in STEPS if x[0] == label]


def stale_steps(st: dict) -> list[tuple[str, str]]:
    """The steps from the first stale or missing one, from a status.py result. Empty when nothing is stale."""
    return steps_from(st["from"]) if st.get("from") else []


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    chosen = [x for x in ("--stale", "--from", "--only") if x in argv]
    if len(chosen) > 1:
        raise SystemExit(f"give one of --stale, --from and --only, not {' and '.join(chosen)}")
    steps = steps_from(opt(argv, "--from")) if "--from" in argv else steps_only(opt(argv, "--only")) if "--only" in argv else STEPS
    if "--stale" in argv:
        from status import status as run_status
        st = run_status(ws)
        for s in st["steps"]:
            if s["state"] != "ok":
                print(f"{s['step'].upper():>7} {s['state']}: {'; '.join(s['why'])}")
        steps = stale_steps(st)
        if not steps:
            print(f"Nothing is stale. Next: {st['next']}")
            return 0
    if "--list" in argv:
        labels = list(dict.fromkeys(step for step, _ in steps))
        print(f"steps: {', '.join(labels)}" + ("; ASSESS queries the database" + (" (--skip-db: it reuses the last evidence)" if "--skip-db" in argv else "")
                                              if "ASSESS" in labels else ""))
        for step, script in steps:
            print(f"{step:>7} {script}")
        return 0
    for step, script in steps:
        args = [sys.executable, str(PLUGIN_ROOT / "scripts" / script), ws.system, "--workspace", str(ws.root)]
        if script == "assess.py" and "--skip-db" in argv:
            args.append("--skip-db")
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
        last = [l for l in p.stdout.splitlines() if l.strip()]
        print(f"{step:>7} {script:<20} {'ok' if p.returncode == 0 else 'FAILED'}  {last[-1][:110] if last else ''}")
        if p.returncode != 0:
            print("\n".join(p.stdout.splitlines()[-15:] + p.stderr.splitlines()[-10:]))
            return p.returncode
    print(f"report: {ws.dir / 'REPORT.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
