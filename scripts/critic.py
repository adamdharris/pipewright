#!/usr/bin/env python3
"""Review the plan through data pipeline lenses and record findings.

usage: critic.py pack <system> [--workspace <dir>]
       critic.py record <system> [--workspace <dir>] [--findings <file.json>] [--verdicts <file.json>]
       critic.py decide <system> <CF-id> --verdict keep|drop|park|tracked --by "<name>" [--item T-...] [--note ...] [--workspace <dir>]
       critic.py render <system> [--workspace <dir>]

Subcommands:
  pack     run deterministic probes and output the evidence pack as JSON.
  record   add finder findings or apply refuter verdicts.
  decide   record a human decision for one finding.
  render   write the summary and findings to CRITIC.md.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import critic_findings as cf, critic_probes, trace  # noqa: E402
from pipewright import packs  # noqa: E402
from pipewright.core import opt, workspace_from_args  # noqa: E402
from pipewright.critic_findings import SEVERITY_ORDER, STATUS_GROUPS, finding_id  # noqa: E402,F401
from pipewright.graph import CURRENT_LAYERS  # noqa: E402
from pipewright.mapview import proposal_files  # noqa: E402
from pipewright.run import Run, input_hashes  # noqa: E402


def _load_routes(ws, scope: dict) -> tuple[list[dict], list[str]]:
    traces_dr = [t for t in (scope.get("traces") or []) if t.get("dry_run")]
    if not traces_dr:
        return [], []
    refs = [dr[k] for t in traces_dr for dr in (t.get("dry_run", {}),) for k in ("macro", "vars") if dr.get(k)]
    refs += [s for t in traces_dr for s in t.get("dry_run", {}).get("sources") or [] if s]
    files = proposal_files(scope, refs)
    lineage = Run(ws).read("topology.current.json")
    if not lineage or not lineage.get("layers"):
        lineage = {"layers": list(CURRENT_LAYERS), "nodes": (lineage or {}).get("nodes", []), "edges": (lineage or {}).get("edges", [])}
    try:
        walked = trace.traces(lineage, traces_dr, files)
        routes, route_errors = [], []
        for t, w in zip(traces_dr, walked):
            entry = {
                "trace": t.get("id"),
                "component": t.get("component") or (t.get("dry_run") or {}).get("component"),
                "routes": w.get("routes", []),
                "dry_run": t.get("dry_run"),
            }
            err = (w.get("walk") or {}).get("error") or w.get("error") if isinstance(w, dict) else None
            if err:
                tid = t.get("id")
                msg = f"{tid}: {err}" if tid is not None and str(tid) != "" else str(err)
                route_errors.append(msg)
                sys.stderr.write(f"Warning: route loading failed: {msg}\n")
                entry["error"] = err
            routes.append(entry)
        return routes, route_errors
    except Exception as exc:
        sys.stderr.write(f"Warning: route loading failed: {exc}\n")
        return [], [str(exc)]


def pack(ws, argv: list[str]) -> int:
    rn = Run(ws)
    plan = rn.plan
    scope = rn.scope
    target = rn.target
    records = {f"decisions/{p.name}": rn.read_text(p) for p in (ws.dir / "decisions").glob("*.md")} if (ws.dir / "decisions").is_dir() else {}
    res = _load_routes(ws, scope)
    routes, route_errors = res if isinstance(res, tuple) else (res, [])
    probes = critic_probes.run(plan, target, records, routes)
    merged = cf.refresh(rn.read("CRITIC.json").get("findings", []), probes, target)
    rn.write("CRITIC.json", {"system": ws.system, "inputs": {"files": input_hashes(ws, "critic")}, "findings": merged})
    lenses = packs.load("plan/critic.yml", scope, ws.root).get("lenses", [])
    pack_data = {"lenses": lenses, "plan_items": plan.get("items", []), "target_items": target.get("items", []),
                 "records": records, "routes": routes, "findings": merged}
    if route_errors:
        pack_data["route_errors"] = route_errors
    conformance = [{k: r[k] for k in ("check", "rules", "detail", "items")}
                   for r in rn.read("conformance.json").get("results", []) if r.get("status") == "fired"]
    if conformance:
        pack_data["conformance"] = conformance
    print(json.dumps(pack_data, indent=2, ensure_ascii=False, default=str))
    return 0


def record(ws, argv: list[str]) -> int:
    f_arg, v_arg = opt(argv, "--findings"), opt(argv, "--verdicts")
    if not f_arg and not v_arg:
        raise SystemExit("record requires --findings or --verdicts")
    rn = Run(ws)
    target = rn.target
    data = rn.read("CRITIC.json")
    if not data:
        data = {"system": ws.system, "inputs": {"files": input_hashes(ws, "critic")}, "findings": []}
    findings = data.get("findings", [])
    try:
        if f_arg:
            findings = cf.add(findings, json.loads(Path(f_arg).read_text(encoding="utf-8")), target)
        if v_arg:
            readiness = {i: it.get("readiness") for i, it in rn.items.items()} if rn.plan else None
            findings = cf.judge(findings, json.loads(Path(v_arg).read_text(encoding="utf-8")), readiness, target)
    except cf.LifecycleError as e:
        raise SystemExit(str(e)) from None
    data["findings"] = findings
    rn.write("CRITIC.json", data)
    return 0


def decide(ws, argv: list[str]) -> int:
    non_opt, i = [], 0
    while i < len(argv):
        if argv[i].startswith("--"):
            i += 2
        else:
            non_opt.append(argv[i])
            i += 1
    if len(non_opt) < 2:
        raise SystemExit("usage: critic.py decide <system> <CF-id> --verdict ... --by ...")
    cid, verdict, by, item, note = non_opt[1], opt(argv, "--verdict"), opt(argv, "--by"), opt(argv, "--item"), opt(argv, "--note")
    if not verdict or verdict not in cf.VERDICTS:
        raise SystemExit("verdict must be keep, drop, park or tracked")
    if not by:
        raise SystemExit("--by is required")
    if verdict == "tracked" and not item:
        raise SystemExit("--item is required when verdict is tracked")
    rn = Run(ws)
    data = rn.read("CRITIC.json")
    if not data:
        raise SystemExit("CRITIC.json not found: run pack first")
    try:
        data["findings"] = cf.decide(data.get("findings", []), cid, verdict, by,
                                     datetime.now(timezone.utc).strftime("%Y-%m-%d"), item, note)
    except cf.LifecycleError as e:
        raise SystemExit(str(e)) from None
    rn.write("CRITIC.json", data)
    return 0


def render(ws, argv: list[str]) -> int:
    rn = Run(ws)
    data = rn.read("CRITIC.json")
    if not data:
        raise SystemExit("CRITIC.json not found: run pack first")
    findings = data.get("findings", [])
    by_st = {st: [f for f in findings if f.get("status") == st] for st in STATUS_GROUPS}
    lines = [f"# Plan Critic: {ws.system}", "", "## Summary", "", "| Status | Count |", "|---|---|"]
    lines += [f"| {st} | {len(by_st[st])} |" for st in STATUS_GROUPS]
    lines += ["", "| Severity | Count |", "|---|---|"]
    lines += [f"| {sev} | {sum(1 for f in findings if f.get('severity') == sev)} |" for sev in SEVERITY_ORDER] + [""]
    for st in STATUS_GROUPS:
        if not by_st[st]:
            continue
        lines += [f"## {st.capitalize()} ({len(by_st[st])})", ""]
        for f in by_st[st]:
            lines += [f"### {f['id']} ({f.get('severity')})", "", f"- **Lens**: {f.get('lens')}",
                      f"- **Items**: {', '.join(f.get('items') or []) or 'None'}",
                      f"- **What**: {f.get('what', '')}", f"- **Where**: {f.get('where', '')}",
                      f"- **Why**: {f.get('why', '')}", f"- **Change**: {f.get('change', '')}"]
            if f.get("refuter") and f["refuter"].get("reason"):
                lines.append(f"- **Refuter reason**: {f['refuter']['reason']}")
            if f.get("decision"):
                d = f["decision"]
                dp = [f"{d['verdict']} by {d['by']} on {d['date']}"] + ([f"item {d['item']}"] if d.get("item") else []) + ([f"note: {d['note']}"] if d.get("note") else [])
                lines.append(f"- **Decision**: {'; '.join(dp)}")
            if f.get("tracked_by"):
                lines.append(f"- **Tracked by**: {f['tracked_by']}")
            lines.append("")
    kept = sorted(by_st["kept"], key=lambda x: (SEVERITY_ORDER.get(x.get("severity", "low"), 4), x["id"]))
    closing = f"If I could only change one thing, it would be {kept[0].get('change', '').rstrip('.')}." if kept else "No finding is kept."
    lines += [closing, ""]
    rn.write_text("CRITIC.md", "\n".join(lines))
    return 0


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    if not argv or argv[0] not in ("pack", "record", "decide", "render"):
        raise SystemExit(__doc__)
    sub, sub_args = argv[0], argv[1:]
    return {"pack": pack, "record": record, "decide": decide, "render": render}[sub](workspace_from_args(sub_args), sub_args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
