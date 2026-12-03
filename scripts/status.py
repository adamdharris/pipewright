#!/usr/bin/env python3
"""Where a run is: the state of each step, the reason, and the next command.

usage: status.py <system> [--workspace <dir>] [--json]

Read-only. ASSESS is checked here; the Run module (pipewright/run.py: Run.stale) owns the rule for the other steps:
  ASSESS  run.json: the SCOPE.yml hash; the seeds, search roots, repositories and databases;
          the commit and state of each repository; the diagnostics of the run;
          and the role of the run against the assessment role that SCOPE.yml names
  MAP, PLAN, REPORT, CRITIC
          the hash of each run file that the step read (inputs.files in topology.target.json, plan.json
          and CRITIC.json; report.json for REPORT) against the files now. MAP is also stale when its lineage
          view is from an older MAP, and PLAN when plan.validation.json is not valid. An output from before
          the steps recorded these hashes falls back to file times (MAP, REPORT) or the older record (PLAN, CRITIC).
The state of a step is "ok", "stale" (run it again), "check" (a person decides: for example,
SCOPE.yml changed, but not in the keys that run.json records) or "not run". A step after a
stale or missing step is stale too.
A note says when a policy rule changed in its source document after the last debate (policy.lock.json),
and when a review candidate rests on a provisional answer (reviews/candidates.json, see review_log.py).
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import PLUGIN_ROOT, old_layout, phase_name, run_scripts, sha16, workspace_from_args  # noqa: E402
from pipewright import reviews as RV  # noqa: E402
from pipewright.gitread import git, git_run, repo_state  # noqa: E402
from pipewright.run import STEP_OUTPUTS, Run  # noqa: E402
from render_assessment import table  # noqa: E402
from pipewright.roles import ADMIN_ROLES, DESIGN  # noqa: E402

STEPS = ["assess", "map", "plan", "report"]


def when(path: Path) -> str:
    return dt.datetime.fromtimestamp(path.stat().st_mtime).isoformat(sep=" ", timespec="minutes") if path.exists() else ""


def repo_now(path: Path) -> tuple[str | None, str]:
    """The short commit and the state (clean, dirty or unknown) of a repository now."""
    return git(path, "rev-parse", "--short", "HEAD") or None, repo_state(path)[0]


def assess_state(ws, scope: dict, run: dict) -> tuple[str, list[str]]:
    if not run:
        return "not run", ["no run.json"]
    stale, check = [], []
    if not run.get("ok"):
        stale.append("the last ASSESS run failed")
    db = run.get("database") or {}
    if run.get("scope_sha256") != sha16((ws.dir / "SCOPE.yml").read_bytes()):
        recorded = {        # the scope keys that run.json records: (in run.json, in SCOPE.yml now)
            "seeds": (run.get("seeds"), scope["seeds"]),
            "search roots": (run.get("search_roots", []), scope.get("search_roots", [])),
            "repositories": ([(r["name"], str(Path(r["path"]))) for r in run.get("repositories", [])],
                             [(r["name"], str(Path(r["path"]))) for r in scope["repositories"]]),
            "databases": ((db.get("connections"), db.get("databases")),
                          ([d.get("connection") for d in scope["databases"]], [x for d in scope["databases"] for x in d.get("databases", [])]))}
        keys = [k for k, (was, now) in recorded.items() if was != now]
        if keys:
            stale.append(f"SCOPE.yml changed after ASSESS: {', '.join(keys)}")
        else:
            check.append("SCOPE.yml changed after ASSESS, but not in the seeds, search roots, repositories or databases "
                         "that run.json records (another key can still need ASSESS)")
    used = str(db.get("role") or "").upper()
    named = sorted({str(d["role"]).upper() for d in scope["databases"] if d.get("role")})
    if used and named and used not in named:
        stale.append(f"ASSESS ran with role {used}, but SCOPE.yml names {', '.join(named)}. A role sees only the objects that it has privileges on")
    elif used in ADMIN_ROLES:
        check.append(f"ASSESS ran with the admin role {used}")
    for r in run.get("repositories", []):
        path = Path(r["path"])
        if not path.exists():
            check.append(f"repository {r['name']} is not at {path}")
            continue
        head, state = repo_now(path)
        if r.get("head") and head and head != r["head"]:
            stale.append(f"repository {r['name']} moved from {r['head']} to {head}")
        elif r.get("status") == "dirty":
            check.append(f"repository {r['name']} had uncommitted changes when ASSESS ran")
        elif state == "dirty":
            check.append(f"repository {r['name']} has uncommitted changes now")
    diag = [x["script"] for x in run_scripts(run) if x.get("stderr")]
    if diag:
        check.append(f"the run recorded diagnostic errors in {', '.join(diag)} (only a new ASSESS clears them)")
    return ("stale" if stale else "check" if check else "ok"), stale + check


def map_state(rn: Run) -> tuple[str, list[str]]:
    if not rn.ran("map"):
        return "not run", ["no topology files"]
    why = rn.stale("map")
    return ("stale", why) if why else ("ok", [])


def plan_state(rn: Run) -> tuple[str, list[str]]:
    if not rn.plan:
        return "not run", ["no plan.json"]
    why = rn.stale("plan")
    return ("stale" if why else "ok"), why


def report_state(rn: Run) -> tuple[str, list[str]]:
    if not rn.ran("report"):
        return "not run", [f"no {', '.join(Path(o).name for o in STEP_OUTPUTS['report'] if not rn.ws.file(o).exists())}"]
    why = rn.stale("report")
    return ("stale", why) if why else ("ok", [])


def critic_state(rn: Run) -> tuple[str, list[str], dict[str, int]]:
    if not rn.ran("critic"):
        return "not run", ["no CRITIC.json"], {}
    counts: dict[str, int] = {}
    for f in rn.read("CRITIC.json").get("findings") or []:
        st = f.get("status", "candidate")
        counts[st] = counts.get(st, 0) + 1
    why = rn.stale("critic")
    return ("stale", why, counts) if why else ("current", [], counts)


def next_step(ws, steps: list[dict], rn: Run, stale: dict | None) -> str:
    if stale:
        cmd = f'python "{PLUGIN_ROOT / "scripts" / "modernise.py"}" {ws.system} --workspace "{ws.root}" --stale'
        text = f"Run the steps from {stale['step'].upper()}: `{cmd}`"
        if stale["step"] == "assess":
            text += ". ASSESS queries the database. Add `--skip-db` to reuse the database evidence of the last run, if a person agrees."
        return text
    first = rn.first_blocked
    if first:
        name = phase_name(first.phase, first.title)
        text = (f"Close the {len(first.decisions)} decisions of {name}: ask for \"grill me\" (the grill-me skill), or list them with "
                f'`python "{PLUGIN_ROOT / "scripts" / "frontier.py"}" {ws.system} --workspace "{ws.root}"`.')
    else:
        text = "No decision blocks the plan. BUILD is not part of this plugin yet."
    if any(s["state"] == "check" for s in steps):
        text = "A person decides on each step marked \"check\". If nothing must run again: " + text[0].lower() + text[1:]
    return text


def policy_notes(ws, scope: dict) -> list[str]:
    """A note when a policy rule changed in its source after the last debate (policy.lock.json)."""
    lock = Run(ws).read("policy.lock.json")
    if not lock:
        return []
    import sync_policy as SP
    from pipewright import policy as P
    pol = P.load(scope=scope, root=ws.root)
    diff = SP.compare(SP.current(pol, scope, ws.root), lock)
    out = []
    if diff["changed"]:
        rn = Run(ws)
        items = SP.affected(pol, rn.target, diff["changed"], rn.judged_debates())
        out.append(f"Policy rules changed after the debate of {(lock.get('locked_at') or '')[:10]}: {', '.join(diff['changed'])}. "
                   f"Debate again: {', '.join(items) or 'no item cites them'}. Run sync_policy.py check.")
    if diff["missing"]:
        out.append(f"Policy rules whose source section is not found: {', '.join(diff['missing'])}. Run sync_policy.py check.")
    return out


def review_notes(rn: Run) -> list[str]:
    """A note for each review candidate that rests on a provisional answer, and for a log with problems."""
    log = rn.read(RV.LOG)
    out = []
    prov = RV.provisional(log)
    if prov:
        out.append(f"Review candidates rest on provisional answers: {', '.join(prov)}. A person confirms them before a Bolt "
                   f"builds on them: review_log.py set <system> <R-id> --status decided --by <name>.")
    bad = RV.problems(log)
    if bad:
        out.append(f"The review log has {len(bad)} problems. Run review_log.py check.")
    return out


def status(ws) -> dict:
    if not (ws.dir / "SCOPE.yml").exists():
        return {"system": ws.system, "title": ws.system, "preflight": "not run", "steps": [], "notes": [],
                "next": "Run the preflight first: the preflight skill, or scripts/preflight.py check."}
    old = old_layout(ws.dir)
    if old:   # the steps would look "not run": their files are at the top level, not where LAYOUT puts them
        return {"system": ws.system, "title": ws.system, "preflight": "done" if (ws.dir / "PREFLIGHT.md").exists() else "not run", "steps": [], "layout": "old",
                "notes": [f"{len(old)} run files are at the top level of the run folder, for example {old[0][0]}."],
                "next": f'Move the run files to the current layout first: python "{PLUGIN_ROOT / "scripts" / "migrate_layout.py"}" '
                        f'{ws.system} --workspace "{ws.root}". The recorded hashes stay valid.'}
    rn = Run(ws)
    scope = rn.scope
    run, plan = rn.run_record, rn.plan
    found = {"assess": assess_state(ws, scope, run), "map": map_state(rn),
             "plan": plan_state(rn), "report": report_state(rn)}
    last = {"assess": (run.get("finished_at") or "")[:16].replace("T", " "), "map": when(ws.file("topology.target.json")),
            "plan": when(ws.file("plan.json")), "report": when(ws.dir / "REPORT.md")}
    steps, before = [], None
    for s in STEPS:
        state, why = found[s]
        if before and state == "ok":
            state, why = "stale", [f"{before['step'].upper()} is {before['state']}"]
        steps.append({"step": s, "state": state, "last_run": last[s] if state != "not run" else "", "why": why})
        if state in ("stale", "not run") and not before:
            before = steps[-1]
    notes = []
    head = git(PLUGIN_ROOT, "rev-parse", "--short", "HEAD")
    for step, used in (("ASSESS", (run.get("tools") or {}).get("plugin_git")), ("PLAN", (plan.get("inputs") or {}).get("plan_plugin_git"))):
        if used and head and used != head:
            notes.append(f"{step} used plugin {used}. The plugin is now {head}.")
    if git_run(PLUGIN_ROOT, "status", "--porcelain").out.strip():
        notes.append("The plugin has uncommitted changes.")
    if scope["databases"] and not any(d.get("role") for d in scope["databases"]):
        notes.append(f"SCOPE.yml names no assessment role. ASSESS used {(run.get('database') or {}).get('role') or 'an unknown role'}. See {DESIGN}.")
    c_state, c_why, c_counts = critic_state(rn)
    notes += policy_notes(ws, scope)
    notes += review_notes(rn)
    return {"system": ws.system, "title": scope.get("title") or ws.system,
            "preflight": "done" if (ws.dir / "PREFLIGHT.md").exists() else "not run",
            "critic": {"state": c_state, "why": c_why, "counts": c_counts,
                       "last_run": when(ws.file("CRITIC.json")) if c_state != "not run" else ""},
            "reviews": RV.counts(rn.read(RV.LOG)),
            "steps": steps, "from": before["step"] if before else None, "notes": notes, "next": next_step(ws, steps, rn, before)}


def text_of(st: dict) -> str:
    L = [f"Status: {st['title']} ({st['system']})", "", f"Preflight: {st['preflight']}."]
    if "critic" in st:
        c = st["critic"]
        cs = c.get("state", "not run")
        if cs == "not run":
            L.append("Critic: not run.")
        elif cs == "stale":
            L.append(f"Critic: stale ({'; '.join(c.get('why', []))}).")
        else:
            cnt_str = ", ".join(f"{cnt} {k}" for k, cnt in sorted(c.get("counts", {}).items())) or "no findings"
            L.append(f"Critic: current ({cnt_str}).")
    if st.get("reviews"):
        L.append("Reviews: " + ", ".join(f"{n} {s}" for s, n in sorted(st["reviews"].items())) + ".")
    L.append("")
    if st["steps"]:
        L += [table(["Step", "State", "Last run", "Why"],
                    [(s["step"].upper(), s["state"], s["last_run"] or "-", "; ".join(s["why"]) or "-") for s in st["steps"]]), ""]
    if st["notes"]:
        L += ["Notes:"] + [f"- {n}" for n in st["notes"]] + [""]
    L.append(f"Next: {st['next']}")
    return "\n".join(L) + "\n"


def main(argv: list[str]) -> int:
    st = status(workspace_from_args(argv))
    print(json.dumps(st, indent=2) if "--json" in argv else text_of(st))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
