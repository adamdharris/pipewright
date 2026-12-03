#!/usr/bin/env python3
"""Compare the runs of two or more systems, and propose which candidates to promote.

usage: compare_runs.py [<system> ...] [--workspace <dir>] [--json] [--apply <id>,<id>,...]

The runs come from the run index (pipewright/runs.py): each run lives in the target repository of its
system, or in a holding workspace. With --workspace, only the runs under <dir>/.modernise/analysis/.
With no system, it compares every run that has checks.json.

A candidate is a check in checks/catalogue.yml, or the file plan/approach.yml or plan/phases.yml.
It is "confirmed" when it is useful in two or more systems. The script proposes; a person decides.
  - A check that fired in a system is proposed for its observed_in. A check with two or more
    systems in observed_in is proposed as confirmed.
  - A check that passed is never proposed. A pass can still be useful (column parity in
    one system showed which repository made its raw tables), so the table lists it for a person.
  - approach.yml and phases.yml are proposed for observed_in when PLAN used them. Their rule is
    "change it when a second system shows a better rule", so a person must judge them.

--apply writes the proposals for the named IDs only. "approach" and "phases" name the two plan
files. It changes the status and observed_in lines, and keeps the comments. Use it only after a
person approves each ID. Without --apply, the script changes no file.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import PLUGIN_ROOT, SYSTEM_RE, Workspace, analysis_dir, csv_opt, layout_path, opt, same_path  # noqa: E402
from pipewright.run import Run, addresses, touches  # noqa: E402
from pipewright import runs as run_index  # noqa: E402
from render_assessment import table  # noqa: E402

import yaml  # noqa: E402

CATALOGUE = PLUGIN_ROOT / "checks" / "catalogue.yml"
PLAN_FILES = {"approach": PLUGIN_ROOT / "plan" / "approach.yml", "phases": PLUGIN_ROOT / "plan" / "phases.yml"}


def run_dirs(root: Path | None) -> dict[str, Path]:
    """System -> analysis folder: the runs of one workspace, or with no workspace the runs of the run index."""
    if root is None:
        return run_index.runs()
    base = analysis_dir(root)
    return {d.name: d for d in sorted(base.iterdir()) if d.is_dir()} if base.exists() else {}


def load_runs(root: Path | None, systems: list[str]) -> dict[str, dict]:
    """The check results, claims and plan of each system. With no system: every run with checks.json."""
    dirs = run_dirs(root)
    if not systems:
        systems = [s for s, d in dirs.items() if (d / layout_path("checks.json")).exists()]
    where = f"under {analysis_dir(root)}" if root is not None else f"in the run index {run_index.index_file()}"
    runs = {}
    for s in systems:
        if not SYSTEM_RE.fullmatch(s):
            raise SystemExit(f"{s}: a system name has letters, digits, '-' and '_' only")
        d = dirs.get(s)
        if d is None:
            raise SystemExit(f"{s}: no run {where}. Render its pages once, or give --workspace.")
        if not (d / layout_path("checks.json")).exists():
            raise SystemExit(f"{s}: no checks.json in {d}. Run ASSESS first.")
        ws = Workspace(d.parents[2], d.name)   # a run folder is <root>/.modernise/analysis/<system>
        if not same_path(ws.dir, d):
            raise SystemExit(f"{s}: {d} is not a run folder under .modernise/analysis")
        rn = Run(ws)
        runs[s] = {"role": str((rn.run_record.get("database") or {}).get("role") or "").upper() or None,
                   "checks": rn.checks,
                   "claims_of": {cid: c.get("checks", []) for cid, c in rn.claims.items()},
                   "plan": rn.plan}
    return runs


def items_acting_on(run: dict, check: str) -> int:
    """Plan items that cite a fired finding of the check: evidence that the finding changed the plan."""
    claims = {cid for cid, checks in run["claims_of"].items() if check in checks}
    return sum(1 for i in run["plan"].get("items", [])
               if any(f["claim"] in claims for f in addresses(i) + touches(i)))


def promote(status: str, observed: list[str], add: list[str]) -> dict | None:
    new = observed + [s for s in add if s not in observed]
    new_status = "confirmed" if len(new) >= 2 else status
    if new == observed and new_status == status:
        return None
    return {"status": new_status, "observed_in": new}


def check_rows(catalogue: dict, runs: dict) -> list[dict]:
    rows = []
    for c in catalogue.get("checks", []):
        observed = list(c.get("observed_in") or [])
        result = {}
        for s, r in runs.items():
            x = r["checks"].get(c["id"])
            result[s] = {"result": x["status"] if x else "not run", "subjects": len(x.get("subjects") or []) if x else 0,
                         "items": items_acting_on(r, c["id"]) if x else 0}
        fired = [s for s, v in result.items() if v["result"] == "fired"]
        rows.append({"id": c["id"], "status": c.get("status"), "observed_in": observed, "result": result,
                     "proposal": promote(c.get("status"), observed, fired),
                     "judge": [s for s, v in result.items() if v["result"] == "pass" and s not in observed],
                     "fired_no_items": [s for s in fired if not result[s]["items"] and runs[s]["plan"].get("items")],
                     "listed_not_fired": [s for s in observed if s in result and result[s]["result"] != "fired"]})
    return rows


def plan_file_rows(runs: dict, files: dict[str, Path] = PLAN_FILES) -> list[dict]:
    rows = []
    for key, path in files.items():
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        observed = list(cfg.get("observed_in") or [])
        used = {}
        for s, r in runs.items():
            items = r["plan"].get("items")
            if not items:
                used[s] = None
            elif key == "approach":
                used[s] = sum(1 for i in items if (i.get("approach") or {}).get("answers"))
            else:
                used[s] = sum(1 for i in items if i.get("phase") is not None)
        rows.append({"id": key, "file": path.name, "status": cfg.get("status"), "observed_in": observed, "used": used,
                     "proposal": promote(cfg.get("status"), observed, [s for s, n in used.items() if n])})
    return rows


# ---------------------------------------------------------------- apply

def _set_lines(text: str, find_block, indent: str, proposal: dict, where: str) -> str:
    """Change the status and observed_in lines in the block that find_block(lines) gives as (start, end)."""
    lines = text.splitlines(keepends=True)
    start, end = find_block(lines)
    done = set()
    for n in range(start, end):
        for key in ("status", "observed_in"):
            if re.match(rf"{indent}{key}:", lines[n]) and key not in done:
                value = proposal[key] if key == "status" else "[" + ", ".join(proposal[key]) + "]"
                eol = "\r\n" if lines[n].endswith("\r\n") else "\n"
                lines[n] = f"{indent}{key}: {value}{eol}"
                done.add(key)
    if done != {"status", "observed_in"}:
        raise SystemExit(f"{where}: no 'status' or 'observed_in' line to change")
    return "".join(lines)


def apply_check(text: str, check: str, proposal: dict) -> str:
    def block(lines):
        starts = [n for n, l in enumerate(lines) if l.rstrip() == f"  - id: {check}"]
        if len(starts) != 1:
            raise SystemExit(f"{check}: found {len(starts)} entries in the catalogue")
        return starts[0], next((n for n in range(starts[0] + 1, len(lines)) if lines[n].startswith("  - id: ")), len(lines))
    return _set_lines(text, block, "    ", proposal, check)


def apply_top(text: str, proposal: dict, where: str) -> str:
    return _set_lines(text, lambda lines: (0, len(lines)), "", proposal, where)


def apply(ids: list[str], rows: list[dict], plan_rows: list[dict], catalogue: Path = CATALOGUE,
          files: dict[str, Path] = PLAN_FILES) -> list[str]:
    """Write the proposals of the named IDs. Refuses an ID with no proposal, so nothing is written by mistake."""
    by_id = {r["id"]: r for r in rows + plan_rows}
    bad = [i for i in ids if i not in by_id or not by_id[i]["proposal"]]
    if bad:
        raise SystemExit(f"No proposal to apply for: {', '.join(bad)}. Nothing was written.")
    done = []
    checks = [i for i in ids if i not in files]
    if checks:
        text = catalogue.read_text(encoding="utf-8")
        for i in checks:
            text = apply_check(text, i, by_id[i]["proposal"])
        yaml.safe_load(text)                                    # the file must still parse
        catalogue.write_text(text, encoding="utf-8", newline="")
        done += checks
    for i in (i for i in ids if i in files):
        text = apply_top(files[i].read_text(encoding="utf-8"), by_id[i]["proposal"], i)
        yaml.safe_load(text)
        files[i].write_text(text, encoding="utf-8", newline="")
        done.append(i)
    return [f"{i}: status {by_id[i]['proposal']['status']}, observed_in [{', '.join(by_id[i]['proposal']['observed_in'])}]" for i in done]


# ---------------------------------------------------------------- report

def roles_line(runs: dict) -> str:
    """A role sees only the objects that it has privileges on, so runs with different roles are not fully comparable."""
    roles = {s: r.get("role") or "unknown" for s, r in runs.items()}
    if len(set(roles.values())) == 1:
        return f"All runs used the role {next(iter(roles.values()))}."
    return ("The runs used different roles: " + ", ".join(f"{s} {r}" for s, r in roles.items())
            + ". A role sees only the objects that it has privileges on, so the results are not fully comparable.")


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def cell(v: dict) -> str:
    if v["result"] == "fired":
        return f"fired, {plural(v['subjects'], 'subject')}, {plural(v['items'], 'item')}"
    return v["result"].replace("_", " ")


def state_cell(status: str | None, observed: list[str]) -> str:
    return f"{status}, observed in {', '.join(observed) or '-'}"


def report(runs: dict, rows: list[dict], plan_rows: list[dict]) -> str:
    systems = list(runs)
    L = [f"# Promotion proposals: {', '.join(systems)}", "",
         "A person approves each ID. Then run this script again with `--apply <id>,<id>`.", "",
         roles_line(runs), "",
         "## Checks", "",
         table(["Check", "Now", *systems, "Proposal"],
               [(f"`{r['id']}`", state_cell(r["status"], r["observed_in"]), *(cell(r["result"][s]) for s in systems),
                 state_cell(r["proposal"]["status"], r["proposal"]["observed_in"]) if r["proposal"] else "-") for r in rows])]
    judge = [r for r in rows if r["judge"] or r["listed_not_fired"] or r["fired_no_items"]]
    if judge:
        L += ["", "### For a person to judge", "",
              "The script cannot judge these. Check each one before you approve an ID.", ""]
        for r in judge:
            if r["judge"]:
                L.append(f"- `{r['id']}` passed in {', '.join(r['judge'])}. Did the result change the assessment there?")
            if r["fired_no_items"]:
                L.append(f"- `{r['id']}` fired in {', '.join(r['fired_no_items'])}, but no plan item acts on its finding yet.")
            if r["listed_not_fired"]:
                L.append(f"- `{r['id']}` is listed in observed_in for {', '.join(r['listed_not_fired'])}, but it did not fire in the run now.")
    L += ["", "## Plan files", "",
          "Their rule: change the file when a second system shows a better rule. Use in a plan is not proof of a good rule.", "",
          table(["ID", "File", "Now", *systems, "Proposal"],
                [(f"`{r['id']}`", f"`{r['file']}`", state_cell(r["status"], r["observed_in"]),
                  *("no plan" if r["used"][s] is None else plural(r["used"][s], "item") for s in systems),
                  state_cell(r["proposal"]["status"], r["proposal"]["observed_in"]) if r["proposal"] else "-") for r in plan_rows])]
    ids = [r["id"] for r in rows + plan_rows if r["proposal"]]
    L += ["", f"IDs with a proposal: {', '.join(ids) or 'none'}."]
    return "\n".join(L) + "\n"


def main(argv: list[str]) -> int:
    root = Path(opt(argv, "--workspace")).resolve() if opt(argv, "--workspace") else None
    ids = csv_opt(argv, "--apply")
    skip = {i + 1 for i, a in enumerate(argv) if a in ("--workspace", "--apply")}
    systems = [a for i, a in enumerate(argv) if not a.startswith("--") and i not in skip]
    runs = load_runs(root, systems)
    if len(runs) < 2:
        raise SystemExit(f"Compare needs two or more runs. Found: {', '.join(runs) or 'none'}.")
    catalogue = yaml.safe_load(CATALOGUE.read_text(encoding="utf-8")) or {}
    rows, plan_rows = check_rows(catalogue, runs), plan_file_rows(runs)
    if ids:
        print("\n".join(["Written:"] + apply(ids, rows, plan_rows)))
        return 0
    print(json.dumps({"systems": list(runs), "checks": rows, "plan_files": plan_rows}, indent=2) if "--json" in argv
          else report(runs, rows, plan_rows))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
