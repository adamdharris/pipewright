#!/usr/bin/env python3
"""MAP: render the current-state topology from the model. No interpretation of evidence.

usage: build_topology.py <system> [--workspace <dir>]

Reads   .modernise/analysis/<system>/data/model.json, claims.json, and the target file named in SCOPE.yml (TARGET.yml)
Writes  .modernise/analysis/<system>/data/topology.current.json   lineage view: data objects and operations
        .modernise/analysis/<system>/data/lineage.current.mmd     the same view as Mermaid
        .modernise/analysis/<system>/data/topology.target.json    target components, their flows, their status from the
                                                  target items, the map from current nodes to target nodes, and
                                                  "operations": the dbt models in the files of the components, and
                                                  "infrastructure": the Snowflake objects of their .tf files,
                                                  "display": the target page data, with all Show choices and layouts
        .modernise/analysis/<system>/data/lineage.target.mmd      the target view as Mermaid

This script reads no evidence file. If a view needs a fact that the model does not
hold, the fix belongs in build_model.py, not here. The target view draws only the
flows that TARGET.yml states with a source. It adds no flow of its own. It reads the
dbt model files that the components name in `files:`, for their ref() and source()
calls. pipewright/targetview.py owns the target view, including its dbt and Terraform readers and
its display. Each target operation is proposed until model.json has the same model.
"""
from __future__ import annotations

import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import read_target, workspace_from_args  # noqa: E402
from pipewright.graph import CURRENT_LAYERS  # noqa: E402
from pipewright.refsnap import describe  # noqa: E402
from pipewright.run import Run, input_hashes  # noqa: E402
from pipewright.targetview import target_view  # noqa: E402

VIEW_TYPES = {"external_location", "stage", "table", "view", "procedure", "external_system", "operation", "external_structure",
              "declared_object", "integration", "function"}


def mm_text(text: str) -> str:
    """Mermaid label text: quotes and angle brackets as Mermaid entity codes."""
    return str(text).replace('"', "#quot;").replace("<", "#lt;").replace(">", "#gt;")


def node_layers(nodes: list[dict], edges: list[dict]) -> dict[str, tuple[str, str | None]]:
    """The layer of each node of the lineage view, and its basis. A node keeps the layer of the model. An operation
    has no layer of its own: it takes the layer of most of the objects that it writes. Any other node is "other"."""
    layer = {n["id"]: n.get("layer") for n in nodes}
    basis = {n["id"]: n.get("layer_basis") for n in nodes}
    for n in nodes:
        if not layer[n["id"]]:
            out = Counter(layer[e["to"]] for e in edges if e["from"] == n["id"] and e["kind"] == "writes" and layer.get(e["to"]))
            layer[n["id"]] = out.most_common(1)[0][0] if out else None
            basis[n["id"]] = ("the layer of the objects that it writes" if out else
                              "an operation that writes no object with a layer" if n["type"] == "operation" else "no layer in the model")
    return {k: (v or "other", basis[k]) for k, v in layer.items()}


def group_of(n: dict, E: dict) -> str:
    """The group of a node of the lineage view: its schema, or the repository of its code."""
    e = E.get(n["id"], {})
    if n["type"] == "operation":
        repos = sorted({c.get("repo") for c in n.get("implemented_by") or [] if c.get("repo")})
        return f"{n.get('op_kind') or 'operation'} in {', '.join(repos) or 'the database'}"
    if n["type"] == "code_file":
        return f"consumer code in {e.get('attrs', {}).get('repo')}"
    if n["type"] in ("integration", "function"):
        return "integrations and secrets"
    fq = n.get("fq") or e.get("attrs", {}).get("fq")
    if fq and fq.count(".") >= 2:
        schema = ".".join(fq.split(".")[:2])
        if n["type"] == "declared_object":
            return f"{schema} (declared, not in database)"
        return f"{schema} stages" if n["type"] == "stage" else schema
    return n["name"]


def lineage(model: dict, claims: list[dict]) -> dict:
    E = {e["id"]: e for e in model["entities"]}
    nodes, edges = {}, []
    implemented_by = defaultdict(list)
    for r in model["relations"]:
        if r["type"] == "implements":
            implemented_by[r["to"]].append(E[r["from"]])
    for e in model["entities"]:
        consumer_code = e["type"] == "code_file" and e["attrs"].get("outside_scope")
        if not e["in_pipeline"] or (e["type"] not in VIEW_TYPES and not consumer_code):
            continue
        code = [{"repo": f["attrs"].get("repo"), "path": f["attrs"].get("path"), "branch": f["attrs"].get("branch")} for f in implemented_by.get(e["id"], [])]
        nodes[e["id"]] = {"id": e["id"], "type": e["type"], "name": e["name"], "status": e["status"],
                          "layer": (e.get("layer") or {}).get("value"), "layer_basis": (e.get("layer") or {}).get("basis"),
                          "fq": e["attrs"].get("fq"), "op_kind": e["attrs"].get("op_kind"), "mode": e["attrs"].get("mode"),
                          "implemented_by": code, "evidence": e["evidence"]}
    # data-flow direction: source -> operation -> target
    for r in model["relations"]:
        f, t, k = r["from"], r["to"], r["type"]
        if k == "reads" and f in nodes and t in nodes:
            edges.append({"from": t, "to": f, "kind": "reads", "confidence": r["confidence"], "relation": r["id"]})
        elif k == "writes" and f in nodes and t in nodes:
            edges.append({"from": f, "to": t, "kind": "writes", "confidence": r["confidence"], "relation": r["id"]})
        elif k == "points_to" and f in nodes and t in nodes:
            edges.append({"from": t, "to": f, "kind": "lands_in", "confidence": r["confidence"], "relation": r["id"]})
        elif k in ("uses", "reached_via") and f in nodes and t in nodes:
            edges.append({"from": f, "to": t, "kind": k, "confidence": r["confidence"], "relation": r["id"]})
        elif k == "defines" and t in nodes and E[t]["type"] == "external_structure":
            # a source structure has no flow relation; show the raw table with the same name beside it
            pass
    # the layer and the group of each node: MAP sets them, and the readers only read them
    for i, (layer, basis) in node_layers(list(nodes.values()), edges).items():
        nodes[i].update(layer=layer, layer_basis=basis)
    for n in nodes.values():
        n["group"] = group_of(n, E)
    # unknowns attached to the nodes they are about
    unknowns = defaultdict(list)
    for c in claims:
        if c["class"] in ("UNKNOWN", "ASSUMPTION"):
            for x in c.get("entities", []):
                if x in nodes:
                    unknowns[x].append({"id": c["id"], "class": c["class"], "statement": c["statement"]})
    for x, us in unknowns.items():
        nodes[x]["open_claims"] = us
    return {"system": model["system"], "view": "lineage", "layers": list(CURRENT_LAYERS), "nodes": list(nodes.values()), "edges": edges,
            "counts": {"nodes": len(nodes), "edges": len(edges),
                       "edges_by_confidence": {c: sum(1 for e in edges if e["confidence"] == c) for c in ("observed", "resolved", "inferred")}}}


def mermaid(top: dict) -> str:
    ids = {n["id"]: f"n{i}" for i, n in enumerate(top["nodes"])}
    by_layer = defaultdict(list)
    for n in top["nodes"]:
        by_layer[n["layer"] or "other"].append(n)
    lines = ["graph LR"]
    for layer in top["layers"]:
        if not by_layer.get(layer):
            continue
        lines.append(f"  subgraph {layer}")
        for n in by_layer[layer]:
            shape = ('(["', '"])') if n["type"] == "operation" else ('["', '"]')
            label = mm_text(n["name"][:40]) + (" ?" if n.get("open_claims") else "")
            lines.append(f"    {ids[n['id']]}{shape[0]}{label}{shape[1]}")
        lines.append("  end")
    for e in top["edges"]:
        arrow = "-->" if e["confidence"] == "observed" else "-.->"
        lines.append(f"  {ids[e['from']]} {arrow} {ids[e['to']]}")
    return "\n".join(lines) + "\n"


def mermaid_target(top: dict) -> str:
    ids = {n["id"]: f"t{i}" for i, n in enumerate(top["nodes"])}
    lines = ["graph LR"]
    for layer in top["layers"]:
        ns = [n for n in top["nodes"] if n["layer"] == layer]
        if not ns:
            continue
        lines.append(f"  subgraph {layer}")
        for n in ns:
            label = mm_text(n["name"][:60]) + ("" if n["status"] == "decided" else f" ({n['status']})")
            lines.append(f'    {ids[n["id"]]}["{label}"]:::{n["status"]}')
        lines.append("  end")
    for f in top["flows"]:
        arrow = "-.->|runs|" if f["kind"] == "runs" else "-->"
        lines.append(f"  {ids[f['from']]} {arrow} {ids[f['to']]}")
    lines += ["  classDef decided stroke-width:2px", "  classDef proposed stroke-dasharray:4 2", "  classDef open stroke-dasharray:2 2,fill:#fff4e5"]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    rn = Run(ws)
    rn.require("model.json")
    model = rn.read("model.json")
    claims = rn.read("claims.json").get("claims", [])
    top = lineage(model, claims)
    rn.write("topology.current.json", top)
    ws.path("lineage.current.mmd").write_text(mermaid(top), encoding="utf-8")
    print(f"lineage view: {top['counts']}")
    scope = ws.scope()
    tfile = ws.target_file(scope)
    if not tfile.exists():
        print(f"no {tfile.name}: target view not written")
        return 0
    target = read_target(tfile)
    tv, errs = target_view(target, model, top, scope)
    tv["inputs"] = {"files": input_hashes(ws, "map")}   # what this MAP read: Run.stale("map") compares it
    rn.write("topology.target.json", tv)
    ws.path("lineage.target.mmd").write_text(mermaid_target(tv), encoding="utf-8")
    print(f"target view: {tv['counts']}")
    for line in describe(tv["read_at"]):
        print(f"target files: {line}")
    oc = tv["operations"]["counts"]
    print(f"target operations: {oc['operations']} dbt models ({oc['built']} built, {oc['proposed']} proposed), {oc['edges']} edges, "
          f"{len(tv['operations']['missing'])} model files not found")
    infra = tv.get("infrastructure")
    if infra is not None:
        ic = infra["counts"]
        print(f"target infrastructure: {ic['objects']} Terraform objects ({ic['built']} built, {ic['proposed']} proposed), {ic['other']} roles and "
              f"warehouses, {ic['edges']} edges, {ic['grants']} grants ({ic['attached']} attached), {len(infra['missing'])} .tf files not found")
        for n in infra["notes"]:
            print("  NOTE", n)
    for e in errs:
        print("  ERROR", e)
    return 0 if not errs else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
