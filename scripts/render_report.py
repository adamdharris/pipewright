#!/usr/bin/env python3
"""REPORT: write REPORT.md, one consolidated report from the ASSESS, MAP and PLAN artefacts.

usage: render_report.py <system> [--workspace <dir>]

Reads   run.json, model.json, coverage.json, checks.json, claims.json, claims.validation.json,
    topology.current.json, topology.target.json, plan.json, plan.validation.json,
    SCOPE.yml report_limitations and db_queries.log collection metadata
Writes  REPORT.md

The report does not rescan source evidence. It preserves configured limitations and recorded query metadata.
Other statements are counts, check results, claims, plan items or views from the artefacts, with their IDs. The topology views are part
of the report: a condensed current view, the target view and the map between them.
"""
from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_topology import mm_text  # noqa: E402
from pipewright.core import mask, phase_label, phase_name, run_scripts, target_repositories, workspace_from_args  # noqa: E402
from pipewright.run import NEEDS_AGREEMENT, READY, Run, record_report  # noqa: E402
from pipewright.questions import COLUMNS, NOT_NAMED  # noqa: E402

from render_assessment import table  # noqa: E402

SEVERITY = {"high": 0, "medium": 1, "low": 2}


def evidence_notes(run: dict, scope: dict, query_log: Path) -> list[str]:
    lines = ["## Evidence limitations", "",
             "This report supports assessment and planning. It does not prove deployment or migration success.", ""]
    failed = [x for x in run_scripts(run) if x.get("stderr")]
    if failed:
        lines += ["Warning: the recorded assessment contains diagnostic errors. Its successful exit status does not establish complete source reads.",
                  "A new assessment is required to resolve these historical errors. Rendering this report does not repair the evidence.", ""]
    dirty = [repo["name"] for repo in run.get("repositories", []) if repo.get("status") in ("dirty", "unknown")]
    if dirty:
        lines += ["Warning: source links show committed versions. Working-copy evidence can differ for: " + ", ".join(dirty) + ".", ""]
    if query_log.exists():
        raw = query_log.read_bytes()
        queries = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
        dates = sorted(str(query["at"]) for query in queries if query.get("at"))
        lines += ["Database query-log collection range: " + (f"{dates[0]} to {dates[-1]}." if dates else "unknown."),
                  "This range covers the recorded queries, not a single consistent database snapshot.",
                  f"Query-log SHA-256: `{hashlib.sha256(raw).hexdigest()}`.", ""]
        history = sorted({mask(query.get("sql"), 2000) for query in queries
                          if any(name in str(query.get("sql", "")).lower()
                                 for name in ("access_history", "load_history", "copy_history", "query_history"))})
        if history:
            lines += ["History windows use the recorded query predicates below, not the report generation date.", ""]
            lines += [f"- `{statement.replace('`', '')}`" for statement in history]
            lines.append("")
        else:
            lines += ["History-window boundaries: unknown. No history query is recorded in this log.", ""]
    else:
        lines += ["Database collection dates and history-window boundaries: unknown. No query log is available.", ""]
    for limitation in scope.get("report_limitations") or []:
        lines += [f"Warning: {limitation['text']}", f"Source: {limitation['source']}", ""]
    return lines


def short(text, n: int = 160) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 3] + "..."


def condensed(cur: dict) -> tuple[str, list[tuple]]:
    """The lineage view by group: a box for each group, in the layer of most of its nodes. MAP set the layer and the group."""
    groups, layer_of = {}, defaultdict(Counter)
    for n in cur["nodes"]:
        groups[n["id"]] = n["group"]
        layer_of[n["group"]][n["layer"]] += 1
    size = Counter(groups.values())
    agg = defaultdict(lambda: {"count": 0, "conf": set()})
    for ed in cur["edges"]:
        a, b = groups.get(ed["from"]), groups.get(ed["to"])
        if a and b and a != b:
            agg[(a, b)]["count"] += 1
            agg[(a, b)]["conf"].add(ed["confidence"])
    gid = {g: f"g{i}" for i, g in enumerate(sorted(size))}
    lines = ["graph LR"]
    for layer in cur["layers"]:
        gs = sorted(g for g in size if layer_of[g].most_common(1)[0][0] == layer)
        if gs:
            lines.append(f"  subgraph {layer}")
            lines += [f'    {gid[g]}["{mm_text(g)} ({size[g]})"]' for g in gs]
            lines.append("  end")
    for (a, b), v in sorted(agg.items()):
        arrow = "-->" if v["conf"] == {"observed"} else "-.->"
        lines.append(f"  {gid[a]} {arrow}|{v['count']}| {gid[b]}")
    rows = [(g, layer_of[g].most_common(1)[0][0], size[g]) for g in sorted(size, key=lambda g: (cur["layers"].index(layer_of[g].most_common(1)[0][0]), g))]
    return "\n".join(lines), rows


ROLE_TEXT = {"primary": "primary: builds the pipeline", "supporting": "supporting: makes the platform objects"}


def target_repository_lines(repos: list[dict], nodes: list[dict]) -> list[str]:
    """The "Target repositories" part of section 5: each target repository, primary first, with the components
    that it builds. The "repository" of a component in TARGET.yml gives the main one first: a repository is the
    main builder of a component that lists it first, and is also needed by a component that lists it later."""
    if not repos:
        return []
    rows = []
    for r in repos:
        main = [n.get("label") or n["name"] for n in nodes if (n.get("repositories") or [None])[0] == r["name"]]
        also = [n.get("label") or n["name"] for n in nodes if r["name"] in (n.get("repositories") or [])[1:]]
        rows.append((ROLE_TEXT.get(r["role"], r["role"]), f"`{r['name']}`", r.get("style") or "-", f"`{r['ref']}`" if r.get("ref") else "-",
                     "; ".join(main) or "-", "; ".join(also) or "-"))
    out = ["### Target repositories", "",
           "From `target` in SCOPE.yml. The primary repository builds the pipeline. The supporting repository makes the platform "
           "objects that the pipeline needs. A component names the repositories that build it in TARGET.yml (`repository`), the main one first.", "",
           table(["Role", "Repository", "Style", "Ref", "Main builder of", "Also needed by"], rows), ""]
    none = [n.get("label") or n["name"] for n in nodes if not n.get("repositories")]
    if none:
        out += ["No target repository is named for: " + ", ".join(none) + ".", ""]
    return out


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    d = ws.dir
    rn = Run(ws)   # the artefacts and the status rules of the run
    rn.require("model.json", "coverage.json", "checks.json", "topology.current.json", "topology.target.json", "plan.json")
    run, model, cov, claims = rn.run_record, rn.model, rn.coverage, list(rn.claims.values())
    checks = {"results": list(rn.checks.values())}
    cval, pval, tgt, plan = rn.claims_validation, rn.plan_validation, rn.target_topology, rn.plan
    cur = rn.lineage
    if rn.map_stale:
        raise SystemExit(f"{rn.map_stale[0]}. The report needs the layer and the group that MAP sets.")
    scope = ws.scope()
    E = {e["id"]: e for e in model["entities"]}
    C = {c["id"]: c for c in claims}
    fired_checks = sorted((r for r in checks["results"] if r["status"] == "fired"), key=lambda r: (SEVERITY.get(r.get("severity"), 3), r["check"]))
    fired_ids = {c["id"] for c in rn.fired_findings}

    def worst(c: dict) -> dict:
        """The fired check of a Fired finding with the highest severity."""
        return min((rn.checks[k] for k in c.get("checks", []) if rn.checks.get(k, {}).get("status") == "fired"),
                   key=lambda r: (SEVERITY.get(r.get("severity"), 3), r["check"]))
    findings = sorted(((c, worst(c)) for c in rn.fired_findings), key=lambda x: (SEVERITY.get(x[1].get("severity"), 3), x[0]["id"]))
    items = rn.items
    pc, fc, rc, tc, s = plan["counts"], rn.finding_counts, rn.readiness_counts, tgt["counts"], cov["summary"]
    unknowns = [c for c in claims if c["class"] == "UNKNOWN"]
    assumptions = [c for c in claims if c["class"] == "ASSUMPTION"]
    blocked = rn.blocked_items
    first = rn.first_blocked
    first_phase = first.phase if first else None
    first_name = phase_name(first_phase, first.title if first else None)

    L = [f"# Modernisation report: {scope.get('title', ws.system)}", "",
         "For: the people who decide and plan the modernisation of this pipeline. You do not need to open the other files to read it.", "",
         f"Status: generated by the Database Modernisation plugin from the ASSESS, MAP and PLAN artefacts. "
         f"ASSESS ran on {run.get('finished_at')}. The target is {plan['inputs'].get('target_status')}, as of {plan['inputs'].get('target_as_of')}."
         + (f" Ticket `{scope['ticket']}`." if scope.get("ticket") else ""), "",
         "A claim has a class: FINDING (established by evidence), ASSUMPTION (rests on a stated basis) or UNKNOWN (not established). "
         "Each statement gives the ID of its claim, check or plan item.", ""]

    L += evidence_notes(run, scope, ws.file("db_queries.log"))

    # 1. executive summary
    repos = run.get("repositories", [])
    db = run.get("database") or {}
    high = [r for r in fired_checks if r.get("severity") == "high"]
    L += ["## 1. Executive summary", ""]
    if rn.plan_stale:
        L.append(f"- **Stale:** PLAN is stale ({'; '.join(rn.plan_stale)}). The plan numbers below are from the earlier run. "
                 f"Run `python scripts/modernise.py {ws.system} --stale`.")
    L.append(f"- **Assessed:** {len(repos)} repositories and {len(db.get('databases', []))} databases in account `{db.get('account')}`. "
             f"The model has {model['counts']['entities']} entities and {model['counts']['relations']} relations. "
             f"{model['counts']['in_pipeline']} entities are in the pipeline lineage.")
    L.append(f"- **Found:** {len(fired_checks)} checks fired, {len(high)} with high severity. "
             + (f"High: {'; '.join(r['title'] for r in high)}." if high else ""))
    L.append(f"- **Not established:** {len(unknowns)} UNKNOWNs and {len(assumptions)} ASSUMPTIONs. "
             f"{model['counts']['relations_by_confidence'].get('inferred', 0)} relations are inferred, not observed.")
    L.append(f"- **Target:** {pc['items']} items. Gap: {pc['by_gap']['create']} create, {pc['by_gap']['change']} change, "
             f"{pc['by_gap']['decide']} decide. The target topology has {tc['nodes']} components: "
             f"{tc['by_status']['decided']} decided, {tc['by_status']['proposed']} proposed, {tc['by_status']['open']} open.")
    L.append(f"- **Readiness:** ready {rc[READY]}, needs agreement {rc[NEEDS_AGREEMENT]}, "
             f"blocked {len(blocked)}. Fired findings: {fc['addressed']} of {fc['fired']} addressed by an item, "
             f"{fc['dispositioned']} with a reason for no action, {fc['unaddressed']} not addressed.")
    if first_phase is not None:
        L.append(f"- **Next:** close the decisions that block {first_name}. See section 15.")
    L.append("")

    # 2. status
    L += ["## 2. Assessment status", ""]
    scripts = {x["script"]: x["status"] for x in run_scripts(run)}
    L.append(table(["Step", "Result", "Detail"], [
        ("ASSESS", "ok" if run.get("ok") else "failed", ", ".join(f"{k} {v}" for k, v in scripts.items())),
        ("Coverage", "complete" if s["unaccounted"] == 0 else "INCOMPLETE",
         f"{s['relevant']} relevant records: {s['used']} used, {s['context']} context, {s['excluded']} excluded, {s['unresolved']} unresolved, {s['unaccounted']} unaccounted"),
        ("Claims", "valid" if cval.get("valid") else "NOT valid", ", ".join(f"{v} {k}" for k, v in (cval.get("counts") or {}).items())),
        ("MAP: current", f"{cur['counts']['nodes']} nodes", f"{cur['counts']['edges']} edges: " + ", ".join(f"{v} {k}" for k, v in cur["counts"]["edges_by_confidence"].items())),
        ("MAP: target", "valid" if not tgt.get("errors") else "NOT valid", f"{tc['nodes']} components, {tc['flows']} flows; {tc['current_placed']} of {tc['current_nodes']} current nodes placed"),
        ("PLAN", "valid" if pval.get("valid") else "NOT valid", f"{pc['items']} items in {len(plan['phases'])} phases"),
    ]))
    L.append("")
    L.append(f"Database evidence: {db.get('queries')} read-only statements, {db.get('errors')} failed, from {db.get('evidence_from')}. "
             f"Role `{db.get('role')}`, region `{db.get('region')}`.")
    L.append("")
    # a shared platform repository is current (ASSESS reads its branch) and the supporting target (its ref)
    supporting = {t["name"] for t in target_repositories(scope) if t["role"] == "supporting"}
    L.append(table(["Repository", "Role", "Commit", "Branch", "Working copy"],
                   [(r["name"], "current; supporting target" if r["name"] in supporting else "current", r.get("head") or "-", r.get("branch") or "-", r["status"])
                    for r in repos]))
    L.append("")

    # 3. key findings
    L += ["## 3. Key findings", ""]
    rows = []
    for c, r in findings:
        no_action = rn.disposition(c["id"])
        how = ", ".join(rn.addressed_by(c["id"])) or ("no action: " + no_action["status"] if no_action else "not addressed")
        rows.append((r.get("severity"), f"`{c['id']}`", r["title"], short(r.get("detail"), 180), how))
    L.append(table(["Severity", "Finding", "Title", "Detail", "Addressed by"], rows))
    L.append("")
    passed = [r for r in checks["results"] if r["status"] == "pass"]
    if passed:
        L.append("Checks that passed: " + "; ".join(f"{r['title']} ({short(r.get('detail'), 90)})" for r in passed) + ".")
        L.append("")

    # 4. current topology
    mmd, groups = condensed(cur)
    L += ["## 4. Current-state topology", "",
          f"A condensed view of the lineage in `topology.current.json`. A box is a schema or a group of operations, with its number of nodes. "
          f"A number on an arrow is the number of relations. A solid arrow has observed relations only. A dotted arrow has a resolved or inferred relation. "
          f"The full view, {cur['counts']['nodes']} nodes, is in `lineage.current.mmd`.", "", "```mermaid", mmd, "```", ""]
    L.append(table(["Group", "Layer", "Nodes"], groups))
    L.append("")

    # 5. target topology
    L += ["## 5. Proposed target-state topology", "",
          "From the `topology` section of the target. A flow is drawn only if a source states it. "
          "An open component has an open item or a conflict. A dashed box is not decided.", "", "```mermaid",
          ws.file("lineage.target.mmd").read_text(encoding="utf-8").rstrip(), "```", ""]
    L += target_repository_lines(tgt.get("repositories") or target_repositories(scope), tgt["nodes"])
    L.append(table(["Component", "Layer", "Status", "Built in", "Items", "Open items", "Replaces (current objects)"],
                   [(n["name"], n["layer"], n["status"], ", ".join(n.get("repositories") or []) or "-", ", ".join(n["items"]),
                     ", ".join(n["open_items"]) or "-", len(n["replaces"])) for n in tgt["nodes"]]))
    L.append("")
    if tgt.get("nodes_without_flow"):
        names = {n["id"]: n["name"] for n in tgt["nodes"]}
        L.append("No source states a flow for: " + ", ".join(names[x] for x in tgt["nodes_without_flow"]) + ".")
        L.append("")
    L += ["### Transition from the current state", ""]
    names = {n["id"]: n["name"] for n in tgt["nodes"]}
    by_target = defaultdict(Counter)
    for t in tgt["transition"]:
        by_target[" + ".join(names[x] for x in t["target"]) or "not placed"][t["type"]] += 1
    L.append(table(["Target component", "Current lineage nodes that move to it"],
                   [(k, ", ".join(f"{n} {ty}" for ty, n in v.most_common())) for k, v in sorted(by_target.items(), key=lambda kv: kv[0] == "not placed")]))
    L.append("")
    if tgt["unplaced"]:
        L.append("Current nodes that no target component replaces: " + ", ".join(f"`{u['name']}` ({u['type']})" for u in tgt["unplaced"]) + ".")
        L.append("")

    # 6. repositories and code
    L += ["## 6. Repository and code findings", ""]
    code_repo = {e["id"]: e["attrs"].get("repo") for e in model["entities"] if e["type"] in ("code_file", "dbt_model")}
    impl = defaultdict(set)
    for r in model["relations"]:
        if r["type"] == "implements" and r["from"] in code_repo:
            impl[code_repo[r["from"]]].add(r["to"])
    rows = []
    for rp in [e for e in model["entities"] if e["type"] == "repository"]:
        name = rp["name"]
        files = [x for x, rr in code_repo.items() if rr == name and E[x]["in_pipeline"]]
        ops = impl.get(name, set())
        touch = sorted({c["id"] for c in claims if c["id"] in fired_ids and set(c.get("entities", [])) & (ops | set(files))})
        hint = next((r.get("role_hint") for r in scope["repositories"] if r["name"] == name), "outside the scope")
        rows.append((name, hint, len(files), len(ops), ", ".join(f"`{t}`" for t in touch) or "-"))
    L.append(table(["Repository", "Role", "Files in the lineage", "Operations implemented", "Findings about its code"], rows))
    L.append("")

    # 7. database
    L += ["## 7. Database findings", ""]
    schemas = defaultdict(list)
    for e in model["entities"]:
        fq = e["attrs"].get("fq")
        if e["in_pipeline"] and fq and fq.count(".") >= 2 and e["type"] in ("table", "view", "stage", "procedure", "declared_object", "function"):
            schemas[".".join(fq.split(".")[:2])].append(e)
    rows = []
    for sc, es in sorted(schemas.items()):
        ids = {e["id"] for e in es}
        touch = sorted({c["id"] for c in claims if c["id"] in fired_ids and set(c.get("entities", [])) & ids})
        layers = Counter((e.get("layer") or {}).get("value") or "-" for e in es)
        rows.append((sc, ", ".join(f"{v} {k}" for k, v in Counter(e["type"] for e in es).most_common()),
                     ", ".join(f"{k}" for k, _ in layers.most_common()), ", ".join(f"`{t}`" for t in touch) or "-"))
    L.append(table(["Schema", "Objects in the lineage", "Layer", "Findings"], rows))
    L.append("")
    # the files in each stage, from LIST @stage (names, sizes and dates only)
    stages = sorted((e for e in model["entities"] if e["type"] == "stage" and e["in_pipeline"] and e["attrs"].get("landing")),
                    key=lambda e: e["attrs"].get("fq") or e["name"])
    if stages:
        names = {e["id"]: e["name"] for e in model["entities"]}
        loc = {r["from"]: names.get(r["to"], r["to"]) for r in model["relations"] if r["type"] == "points_to"}
        rows = []
        for e in stages:
            land = e["attrs"]["landing"]
            fs = land.get("folders") or []
            more = (land.get("folders_total") or len(fs)) - min(len(fs), 6)
            folders = ", ".join(f"{'top level' if f['folder'] == '.' else f['folder']} ({f.get('read_by_code', '?')})" for f in fs[:6]) + (f", and {more} more" if more > 0 else "")
            rows.append((f"`{e['attrs'].get('fq') or e['name']}`", f"`{loc.get(e['id'], '-')}`", f"{land.get('files', 0):,}",
                         f"{(land.get('bytes') or 0) / 1e6:,.1f} MB", f"{str(land.get('oldest') or '')[:10]} to {str(land.get('newest') or '')[:10]}",
                         str(land.get("days_with_files") or "-"), folders or "-"))
        L += ["### Landing", "",
              "The files in each stage, from `LIST @stage`: names, sizes and dates only. The dates are UTC. "
              "Each folder has a mark: *named* (a path in code names it), *maybe* (a reference gives no path, so it can read the folder) or *no*.", "",
              table(["Stage", "Location", "Files", "Size", "First to last", "Days with files", "Folders (read by code)"], rows), ""]

    # 8. dependencies
    L += ["## 8. Dependencies", ""]
    cons = defaultdict(set)
    for ed in cur["edges"]:
        t = E.get(ed["to"], {})
        if t.get("type") == "code_file" and t["attrs"].get("outside_scope"):
            cons[t["attrs"].get("repo")].add(E[ed["from"]]["name"])
    if cons:
        L.append(table(["Repository outside the scope", "Pipeline objects it uses"], [(k, ", ".join(sorted(v))) for k, v in sorted(cons.items())]))
        L.append("")
    acc = [(E[ed["from"]]["name"], ed["kind"], E[ed["to"]]["name"], ed["confidence"]) for ed in cur["edges"]
           if ed["kind"] in ("uses", "reached_via") and E[ed["to"]]["type"] in ("integration", "function")]
    if acc:
        L.append(table(["Object", "Relation", "Integration or secret", "Confidence"], sorted(set(acc))))
        L.append("")
    writer = defaultdict(set)
    for ed in cur["edges"]:
        if ed["kind"] == "writes":
            for c in next((n["implemented_by"] for n in cur["nodes"] if n["id"] == ed["from"]), []):
                writer[ed["to"]].add(c.get("repo"))
    cross = Counter()
    for ed in cur["edges"]:
        if ed["kind"] == "reads":
            for c in next((n["implemented_by"] for n in cur["nodes"] if n["id"] == ed["to"]), []):
                for w in writer.get(ed["from"], ()):
                    if w and c.get("repo") and w != c.get("repo"):
                        cross[(w, c.get("repo"))] += 1
    if cross:
        L.append(table(["Producer repository", "Consumer repository", "Read relations"], [(a, b, n) for (a, b), n in cross.most_common()]))
        L.append("")

    # 9. issues
    L += ["## 9. Issues and technical debt", "",
          "All checks are candidates: each was first observed in one system. The check catalogue is `checks/catalogue.yml` in the plugin.", ""]
    question = rn.check_questions
    L.append(table(["Check", "Severity", "Objects", "Question it answers"],
                   [(r["check"], r.get("severity"), len(r.get("subjects") or []), short(question.get(r["check"]) or r["title"], 160)) for r in fired_checks]))
    L.append("")

    # 10. risks
    L += ["## 10. Risks", ""]
    rows = [(f"`{a['id']}`", short(a["statement"], 140), short(a.get("if_wrong"), 160)) for a in assumptions]
    L.append(table(["Assumption", "Statement", "If wrong"], rows) if rows else "No assumptions.")
    L.append("")
    kinds = Counter(b["kind"] for i in blocked for b in i["blockers"] if b["kind"] != "agreement")
    L.append(f"{len(blocked)} plan items are blocked. Blockers by kind: " + ", ".join(f"{k} {v}" for k, v in kinds.most_common()) + ". "
             f"{rc[NEEDS_AGREEMENT]} items rest on proposals that the team has not agreed.")
    L.append("")
    if plan["constraints"]:
        L.append("Constraints on the change: " + " ".join(f"{c['id']}: {c['rule']}" for c in plan["constraints"]))
        L.append("")

    # 11. assumptions and unknowns
    L += ["## 11. Assumptions and unknowns", ""]
    for a in assumptions:
        L.append(f"- **{a['id']}** (ASSUMPTION). {short(a['statement'], 220)} Basis: {short(a.get('basis'), 160)}")
    for u in unknowns:
        its = [i["id"] for i in plan["items"] if any(x["claim"] == u["id"] for x in i["unknowns"])]
        L.append(f"- **{u['id']}** (UNKNOWN). {short(u['statement'], 220)} Resolve by: {short(u.get('resolve_by'), 160)}"
                 + (f" Blocks: {', '.join(its)}." if its else ""))
    L.append("")

    # 12. plan
    L += ["## 12. Modernisation plan", "", "The full plan, with each item, is in `PLAN.md`.", ""]
    rows = []
    for w in plan["phases"]:
        its = [items[x] for x in w["items"]]
        rd = Counter(i["readiness"] for i in its)
        rows.append((w["phase"], w["title"], len(its), ", ".join(f"{v} {k}" for k, v in rd.most_common()), short(w["basis"], 120)))
    L.append(table(["Phase", "Title", "Items", "Readiness", "Order basis"], rows))
    L.append("")
    L += ["### Engineering approach for BUILD", "",
          f"From the decision tree in `plan/approach.yml` (status: {plan['approach']['status']}). Each item in `PLAN.md` gives the facts for its answers.", ""]
    L.append(table(["Area", "Phase", "Items", "Approaches (items)"],
                   [(a, phase_label(v), v["items"], ", ".join(f"{x['approach']} ({x['items']})" for x in v["approaches"]) or "none indicated")
                    for a, v in sorted(plan["approach"]["by_area"].items(), key=lambda kv: (kv[1]["phase"], kv[0]))]))
    L.append("")

    # 13. open questions: the board, one table for each column
    L += ["## 13. Open questions", ""]
    cards = plan.get("questions") or []
    by_col = {k: [c for c in cards if c["column"] == k] for k in COLUMNS}
    L.append(f"{len(cards)} questions: " + ", ".join(f"{len(v)} {k}" for k, v in by_col.items()) + ". "
             f"{sum(1 for c in cards if c['blocks'])} block a plan item. The other open questions do not stop the build: "
             "build on the proposal, and record the confirmation in the pull request review.")
    L.append("")
    L.append("Open: no answer yet. Proposed: a source proposes an answer, and no decision record names it. "
             "Awaiting owner: a decision record proposes the answer, and the owner must confirm it. Closed: decided.")
    L.append("")
    for k, cs in by_col.items():
        L += [f"### {k.capitalize()} ({len(cs)})", ""]
        L.append(table(["ID", "Kind", "Owner", "Items", "Phase", "Record", "Question"],
                       [(f"`{c['id']}`" + (" (blocks)" if c["blocks"] else ""), ", ".join(c["kinds"]), ", ".join(c["owners"]) or NOT_NAMED, ", ".join(c["items"]) or "none",
                         phase_label(c) if c["phase"] is not None else "", ", ".join(c["records"]), short(c["text"], 200)) for c in cs])
                 if cs else "None.")
        L.append("")

    # 14. evidence
    L += ["## 14. Evidence and references", ""]
    bk = cov.get("by_kind") or {}
    if bk:
        top = sorted(bk.items(), key=lambda kv: -sum(v for v in kv[1].values() if isinstance(v, int)))[:12]
        L.append("Evidence records by kind (the 12 largest), from `coverage.json`:")
        L.append("")
        L.append(table(["Kind", "Records by status"], [(k, ", ".join(f"{n} {st}" for st, n in v.items())) for k, v in top]))
        L.append("")
    L.append(table(["Ref", "Source document", "Status"], [(k, f"`{v['doc']}`", v.get("status", "")) for k, v in plan["inputs"]["sources"].items()]))
    L.append("")
    L.append(table(["File", "Holds"], [
        ("`SCOPE.yml`, `TARGET.yml`", "the scope and the target"), ("`run.json`", "the run manifest: commits, account, tool versions"),
        ("`evidence/*.jsonl`", "every observation, with its location"), ("`model.json`, `coverage.json`", "the current-state model and the status of each evidence record"),
        ("`checks.json`, `claims.json`", "the check results and the claims"), ("`ASSESSMENT.md`", "the assessment"),
        ("`topology.current.json`, `topology.target.json`", "the current and target views, and the transition map"),
        ("`plan.json`, `PLAN.md`", "the plan")]))
    L.append("")
    L.append(f"Plugin: `{run.get('tools', {}).get('plugin_git')}` for ASSESS, `{plan['inputs'].get('plan_plugin_git')}` for PLAN. "
             f"Target file hash `{plan['inputs'].get('target_sha256')}`.")
    L.append("")

    # 15. next action
    L += ["## 15. Recommended next action", ""]
    if rn.problems:
        L += ["The run is not valid. Do not use this report until you fix these problems:", ""]
        L += [f"{n}. {p}" for n, p in enumerate(rn.problems, 1)]
    elif first_phase is not None:
        n = 1
        for x in first.decisions:
            fix = f" Resolve by: {short(C[x['claim']].get('resolve_by'), 160)}" if x.get("claim") in C else ""
            L.append(f"{n}. {x['item']} ({x['kind']}): {short(x['text'], 200)}{fix}")
            n += 1
        phase_agree = [i["id"] for i in plan["items"] if i["phase"] == first_phase and any(b["kind"] == "agreement" for b in i["blockers"])]
        if phase_agree:
            L.append(f"{n}. Agree the proposed items of {first_name}: {', '.join(phase_agree)}.")
            n += 1
        L.append(f"{n}. Record each decision in `TARGET.yml` (status `decided`, with a `record`). Then run PLAN and REPORT again.")
    else:
        ready = [i["id"] for i in rn.items_with(READY)]
        L.append(f"1. Start BUILD with the ready items: {', '.join(ready)}.")
    L.append("")
    ws.path("REPORT.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    record_report(ws, "REPORT.md")
    print(f"wrote {d / 'REPORT.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
