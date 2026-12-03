"""The pipeline map page: the data of html/pipeline-map.html, from one Run.

    page(run) -> dict

The one interface of the page. It reads the run (the lineage view and the target view that MAP wrote,
the model, claims, checks and plan, the evidence, and the target files at the ref of SCOPE.yml) and
returns the JSON-ready data that the page draws: the nodes of each view with their cards, links,
stories and layouts, the paths and traces, the plan items, the fired findings and the Files tab.
render_topology_html.py only turns the data into HTML. The rules (fired, readiness, Stale step) stay
in pipewright/run.py; this module only looks them up.

It stops (SystemExit) when MAP has not run, or when the lineage view is from an older MAP.
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import trace  # noqa: E402
from pipewright.contentpaths import content_paths  # noqa: E402
from pipewright.core import layout_path  # noqa: E402
from pipewright.graph import LAYERS  # noqa: E402
from pipewright.layout import layout  # noqa: E402
from pipewright.links import Linker, snowsight_home  # noqa: E402
from pipewright.mapview import (dbt_project_files, name_paths, paths,  # noqa: E402
                           profile_rows, proposal_files, table_schemas, trace_paths)
from pipewright.refsnap import at_refs  # noqa: E402
from pipewright.steps import Stories  # noqa: E402
from pipewright.targetview import page_view  # noqa: E402
from explain import CardRun, page_cards  # noqa: E402

SEVERITY = {"high": 0, "medium": 1, "low": 2}


def page(r: CardRun) -> dict:
    """The page data of the pipeline map of a run. The artefacts are read once, for the map and for its cards."""
    r.require("topology.current.json")
    cur, tgt = r.lineage, r.target_topology   # MAP set the layer and the group of each node of the lineage view
    if r.map_stale:
        raise SystemExit(f"{r.map_stale[0]}. The map needs the layer and the group that MAP sets.")
    model, claims, plan, scope = r.model, list(r.claims.values()), r.plan, r.scope
    moves = {t["current"]: t["target"] for t in tgt.get("transition", [])}
    # links to the source of each node: GitHub at the scanned commit, the AWS console and Snowsight
    linker = Linker(r.dir, model, r.run_record, scope, r.read("repo_inventory.json"))   # it reads the evidence once, for the views below
    schemas = table_schemas(linker.ev.values())
    nodes = _current_nodes(r, cur, claims, moves, linker, schemas)
    edges = [{"from": e["from"], "to": e["to"], "kind": e["kind"], "confidence": e["confidence"]} for e in cur["edges"]]
    current = layout({"view": "lineage", "layers": cur["layers"], "nodes": nodes, "edges": edges})
    nodes = current["nodes"]
    # the target reads its files at the ref of SCOPE.yml (pipewright/refsnap.py); the current view keeps the scanned copies
    tscope, read = at_refs(scope)
    target = page_view(tgt, tscope, model, read_at=read)
    files, dbt_dirs = _files(tgt, scope, tscope, read)
    return {"system": r.dir.name, "title": f"Pipeline map: {plan.get('system', r.dir.name)}", "generated": r.run_record.get("finished_at"), "layers": list(LAYERS),
            "current": {**current,
                        # content paths (SCOPE.yml content_paths) first, then the paths to the serve and consume layers
                        "paths": trace_paths(trace.traces(cur, (scope or {}).get("traces"), files, {n["id"]: n["columns"] for n in nodes}, moves),
                                             nodes, snowsight_home(linker.ctx))
                                 + content_paths(nodes, edges, schemas, (scope or {}).get("content_paths"))
                                 + name_paths(paths(nodes, edges), nodes, target["nodes"], tgt.get("paths") or []),
                        "counts": cur["counts"]},
            "target": target,
            "items": _items(plan), "observations": _observations(r, claims), "cards": page_cards(r),
            "claims": {c["id"]: {"class": c["class"], "statement": c["statement"]} for c in claims},
            "files": files, "dirs": dbt_dirs}


def _current_nodes(r: CardRun, cur: dict, claims: list[dict], moves: dict, linker: Linker, schemas: dict) -> list[dict]:
    """The nodes of the lineage view with what the inspect panel shows of each: facts, findings, items, columns, links and story."""
    E = {e["id"]: e for e in r.model["entities"]}
    findings = defaultdict(list)
    for c in claims:
        if r.fired(c):
            for x in c.get("entities", []):
                findings[x].append(c["id"])
    rows = r.plan.get("coverage", {}).get("rows", [])
    items_of = {x["id"]: x["items"] for x in rows}
    cover_of = {x["id"]: x["status"] for x in rows}   # listed, contained, affected or untargeted
    stories = Stories(linker)                # "What it does": the summary and the steps of each operation
    counted = profile_rows(linker.ev.values())
    description = _descriptions(r.dir, schemas)
    nodes = []
    for n in cur["nodes"]:
        e = E.get(n["id"], {})
        a = e.get("attrs", {})
        fq = str(a.get("fq") or "").upper()
        nodes.append({"id": n["id"], "name": n["name"], "type": n["type"], "status": n["status"], "layer": n["layer"],
                      "group": n["group"], "fq": n.get("fq"), "op_kind": n.get("op_kind"), "mode": n.get("mode"),
                      "layer_basis": n.get("layer_basis"), "code": n.get("implemented_by") or ([{"repo": a.get("repo"), "path": a.get("path")}] if n["type"] == "code_file" else []),
                      "evidence": len(n.get("evidence") or []), "claims": n.get("open_claims") or [], "findings": findings.get(n["id"], []),
                      "items": items_of.get(n["id"], []), "cover": cover_of.get(n["id"]), "moves": moves.get(n["id"], []),
                      "rows": counted.get(fq, a.get("rows")), "last_altered": a.get("last_altered"),
                      "rows_basis": "profile" if fq in counted else "metadata" if a.get("rows") is not None else None,
                      "reads_90d": a.get("reads_90d"), "last_read": a.get("last_read"), "created": a.get("created"),
                      # the Columns tab: the basic schema from db.jsonl, or the column names in the model for older evidence
                      "columns": (schemas.get(fq) or {}).get("columns") or a.get("columns") or [],
                      "schema": schemas.get(fq),
                      "landing": a.get("landing") if n["type"] == "stage" else None,
                      "links": linker.links(n), "story": stories.of(n), "description": description(a.get("fq"))})
    # each Code row links to the file on GitHub at the scanned commit
    node_ev = {n["id"]: n.get("evidence") or [] for n in cur["nodes"]}
    for x in nodes:
        for c in x["code"]:
            repo = (c.get("repo") or "") + (f"@{c['branch']}" if c.get("branch") else "")
            ref = linker.code(repo, c.get("path") or "", node_ev.get(x["id"], []))
            c["url"] = ref and ref["url"]
    return nodes


def _descriptions(d: Path, schemas: dict):
    """The description of an object: the Snowflake comment first; else the agent's generated text, which a person still reviews."""
    gen = d / layout_path("descriptions.generated.yml")
    gen = (yaml.safe_load(gen.read_text(encoding="utf-8")) or {}) if gen.exists() else {}

    def description(fq):
        c = (schemas.get(str(fq or "").upper()) or {}).get("comment")
        if c:
            return {"text": c, "source": "Snowflake comment"}
        g = (gen.get("objects") or {}).get(str(fq or "").upper())
        return g and {"text": g["description"], "source": f"Generated by the agent · {gen.get('status', 'unreviewed')}", "basis": g.get("basis") or []}
    return description


def _items(plan: dict) -> dict[str, dict]:
    return {i["id"]: {"target": i["target"], "readiness": i["readiness"], "gap": i["gap"], "status": i["target_status"], "phase": i["phase"], "phase_title": i.get("phase_title"),
                      "approach": i["approach"]["label"]} for i in plan.get("items", [])}


def _observations(r: CardRun, claims: list[dict]) -> list[list[str]]:
    """The fired findings, one row for each linked check that exists: [severity, claim, statement], the most severe first."""
    rows = [[r.checks[k]["severity"], c["id"], c["statement"]] for c in claims if r.fired(c) for k in c.get("checks", []) if k in r.checks]
    return sorted(rows, key=lambda x: (SEVERITY.get(x[0], 3), x[1]))


def _files(tgt: dict, scope: dict, tscope: dict, read: list[dict]) -> tuple[dict, list[str]]:
    """The Files tab: the proposal files of the target components, the test files of the traces, and the dbt project around them."""
    files = proposal_files(tscope, [f for n in tgt.get("nodes", []) for f in n.get("files") or []]
                           + [t["test"] for t in (scope or {}).get("traces") or [] if t.get("test")])
    # "extra": in the dbt project, but not named by the proposal
    dbt_files, dbt_dirs = dbt_project_files(tscope, [p for p, f in files.items() if not f.get("missing")])
    files.update({p: {**f, "extra": True} for p, f in proposal_files(tscope, [p for p in dbt_files if p not in files]).items() if not f.get("missing")})
    # where each file was read: "<ref> (<commit>)" from git, or "working copy"
    at = {x["name"]: (f"{x['resolved']} ({x['commit']})" if x["read"] == "git" else "working copy") for x in read}
    for f in files.values():
        if f.get("folder") in at:
            f["at"] = at[f["folder"]]
    return files, dbt_dirs
