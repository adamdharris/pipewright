"""A trace: one real object followed through the pipeline (see GLOSSARY.md).

SCOPE.yml lists the traces of a run. Each trace has these keys:
  - id: the unique identifier of the trace.
  - name: the display name of the trace.
  - tables: fully qualified names of the raw tables that hold the rows of the object.
  - target: the target component for the raw layer.
  - test: reference to the dbt test file for the object.
  - runs: recorded runs of the test (against, date, result, failed, query_id, approved_by).
  - rows: filter expressions for the rows of the object in each raw table.
  - source: file and line of the object in the current source.
  - through: layer to follow the route through (default: transform).
  - next_batch: the batch identifier of the object (optional).
  - dry_run: the dry run of the proposed load:
      - component: the target component of the load.
      - macro: reference to the load macro file.
      - vars: reference to the vars file or dbt_project.yml.
      - sources: references to the dbt source files.
      - call: the macro call expression.
      - landing: landing URL.
      - stop_at: target layer to stop at (default: transform).
      - now: fixed timestamp for the clock.
      - landing_paths: list of paths relative to the landing to check routing.
      - tables_exist: boolean flag whether raw tables exist (default: true).
      - manifest: mock manifest rows for the load.
      - fail: list of landing paths that fail during load.

Example of an append load with no batch folder:
```yaml
traces:
  - id: inforce-version
    name: A new version of an act in force
    tables: [RAW_DB.LEGISLATION.ACTS]
    target: tn-raw
    dry_run:
      component: tn-load
      macro: legislation-pipeline:macros/load_raw.sql
      vars: legislation-pipeline:dbt_project.yml
      sources: [legislation-pipeline:models/source/legislation/_legislation__sources.yml]
      call: load_raw()
      landing: s3://example-legislation-landing/raw/
      stop_at: raw
      now: 2026-10-27T14:30:00+10:00
      landing_paths:
        - qld/act-1992-026.xml
        - qld/2026-10-27/act-1992-026.xml
        - rss/epub/epub_20261027_011000.xml
        - act-1994-001/2026-10-27/act-1994-001.xml
```

traces() gives the route, the checks, the queries and the target walk of each trace. It reads no file
and sends nothing to a database: the map draws a trace, and a person runs its queries.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from . import dryrun
from .contentpaths import reach
from .graph import TARGET_LAYERS


TRACE_FLOW = ("reads", "writes", "lands_in")   # data flow; the access relations are not on a trace


# The query of a trace table: a person copies it and runs it in Snowsight with their own role. The map runs nothing.
# The filter comes from SCOPE.yml (traces: rows). It must be one condition on the columns of the table: no statement
# separator, no comment and no word that changes data. The *_USER and *_USER_ID columns (staff user IDs) are left out.
USER_COL = re.compile(r"(^|_)USER(_ID)?$", re.I)   # OBJ_USER, MODEL_CR_USER_ID: staff user IDs
FILTER_WORDS = {"AND", "OR", "NOT", "IS", "NULL", "IN", "LIKE", "ILIKE", "BETWEEN", "TRIM", "UPPER", "LOWER", "TRUE", "FALSE"}
FILTER_BAD = re.compile(r";|--|/\*|\b(insert|update|delete|merge|drop|create|alter|truncate|grant|revoke|call|execute|use|copy|put|remove|select)\b", re.I)


def _query(trace: str, node: dict, filt: str, limit: int = 100) -> dict:
    """{"filter", "sql", "left_out"}, or {"filter", "error"} when the map cannot make a safe query."""
    cols = [c for c in node.get("columns") or [] if isinstance(c, str)]
    if not cols:
        return {"filter": filt, "error": "The columns of the table are not known, so the map cannot leave out the *_USER columns."}
    if FILTER_BAD.search(filt) or not re.fullmatch(r"[\w\s.=<>!(),'-]+", filt):
        return {"filter": filt, "error": "The filter is not one read-only condition. Check traces: rows in SCOPE.yml."}
    names = {c.upper() for c in cols}
    unknown = sorted({w for w in re.findall(r"(?<!')\b[A-Za-z_]\w*\b(?!')", re.sub(r"'[^']*'", "''", filt)) if w.upper() not in FILTER_WORDS and w.upper() not in names})
    if unknown:
        return {"filter": filt, "error": f"The filter names columns that the table does not have: {', '.join(unknown)}."}
    keep, out = [c for c in cols if not USER_COL.search(c)], [c for c in cols if USER_COL.search(c)]
    lines = [", ".join(keep[i:i + 6]) for i in range(0, len(keep), 6)]
    sql = (f"-- {trace}: the rows of {node['name']}. Read only. Left out: {', '.join(out) or 'no column'}.\n"
           f"select {(',' + chr(10) + '       ').join(lines)}\nfrom {node['fq']}\nwhere {filt}\nlimit {limit};\n")
    return {"filter": filt, "sql": sql, "left_out": out}


def _roles(route: set, edges: list[dict]) -> dict:
    """For each node of the route: the route nodes that the data of the object comes from, and the ones it goes to."""
    r = {i: {"from": [], "to": []} for i in route}
    for e in edges:
        if e["kind"] in TRACE_FLOW and e["from"] in route and e["to"] in route:
            r[e["to"]]["from"].append([e["from"], e["kind"]])
            r[e["from"]]["to"].append([e["to"], e["kind"]])
    return r


def _walk(t: dict, files: dict, nodes: list[dict], route: list[str], names: list[str]) -> dict:
    """What the object becomes in the target components, from a dry run of the proposed load (pipewright/dryrun.py).

    SCOPE.yml gives the batch of the object (next_batch) and the load to render (dry_run: component, macro,
    vars, sources, call, landing). vars is a vars file or a dbt_project.yml (its vars). sources is an optional
    list of dbt sources files: the macro reads them as graph.sources. The role of each target component on the
    route: "load" (the dry run), "raw" (where the test runs next), "landing" and "stage" (where the files of the
    batch are), or "route" (the others).
    """
    dr = t.get("dry_run") or {}
    if not dr:
        return {}
    batch = str(t.get("next_batch") or "")
    stop_at = dr.get("stop_at") or "transform"
    by = {n["id"]: n for n in nodes}
    votes = defaultdict(Counter)   # a component takes the role of most of its route nodes
    for i in route:
        for c in by[i].get("moves") or []:
            votes[c][{"external_location": "landing", "stage": "stage"}.get(by[i]["type"], "route")] += 1
    roles = {c: v.most_common(1)[0][0] for c, v in votes.items()}
    roles.update({dr.get("component"): "load", t.get("target"): "raw"})
    out = {"landing": dr.get("landing"), "roles": {k: v for k, v in roles.items() if k}, "tables": {}, "raw": {}, "stop_at": stop_at}
    if batch:
        out["batch"] = batch
    if stop_at not in TARGET_LAYERS:
        return {**out, "error": f"The stop_at layer '{stop_at}' is not a target layer. Valid layers: {', '.join(TARGET_LAYERS)}."}
    src, srcs = (files.get(dr.get("macro")) or {}), (files.get(dr.get("vars")) or {})
    sources = [files.get(r) or {"ref": r} for r in dr.get("sources") or []]
    bad = [f.get("ref") or "?" for f in (src, srcs, *sources) if not f.get("text") or f.get("truncated")]
    if bad:
        return {**out, "error": f"The proposal file is not found or is too long: {', '.join(bad)}."}
    call = str(dr.get("call") or "")
    if batch:
        call = call.replace("{batch}", batch)
    scenario = dryrun.Scenario(landing=dr.get("landing"), landing_paths=dr.get("landing_paths"),
                               tables_exist=dr.get("tables_exist", True), manifest=dr.get("manifest"),
                               fail=dr.get("fail"), now=dr.get("now"))
    try:
        graph = dryrun.sources_graph([yaml.safe_load(f["text"]) for f in sources])
        statements = dryrun.run_macro(src["text"], dryrun.project_vars(yaml.safe_load(srcs["text"])),
                                      call, scenario=scenario, graph=graph)
    except (dryrun.DryRunError, yaml.YAMLError) as e:
        return {**out, "error": f"The dry run failed: {e}"}
    if scenario.warnings:
        out["warnings"] = scenario.warnings
    if scenario.logs:
        out["logs"] = scenario.logs
    file_tables = defaultdict(list)
    for s in statements:
        c = dryrun.copy_columns(s)
        if not c:
            continue
        tbl = c["table"].upper().rsplit(".", 1)[-1]
        for f in c.get("files", []):
            if tbl not in file_tables[f]:
                file_tables[f].append(tbl)
    routes = []
    for p in dr.get("landing_paths") or []:
        tbls = file_tables.get(p, [])
        res = "routed" if len(tbls) == 1 else "unrouted" if len(tbls) == 0 else "ambiguous"
        routes.append({"path": p, "tables": tbls, "result": res})
    out["routes"] = routes
    if batch:
        folder = batch.replace("-", "/")
        source = str((t.get("source") or {}).get("file") or "")
        wanted = {x.upper().rsplit(".", 1)[-1] for x in names}
        filters = {str(k).upper().rsplit(".", 1)[-1]: str(v) for k, v in (t.get("rows") or {}).items()}
        for s in statements:
            c = dryrun.copy_columns(s)
            if not c or c["table"].upper().rsplit(".", 1)[-1] not in wanted:
                continue
            name = c["table"].upper().rsplit(".", 1)[-1]
            c_files = c.get("files") or [c["path"].split("/", 1)[1] if "/" in c["path"] else c["path"]]
            for rel in c_files:
                inbatch = rel[len(folder) + 1:] if rel.startswith(folder + "/") else rel
                here = bool(source) and source.endswith("/" + inbatch)
                line = (t.get("source") or {}).get("line")
                value = {"metadata$filename": rel, "metadata$file_row_number": (f"{line} (the line in the current file, if the file is copied unchanged)"
                         if here and line else "the line of the row in the file"), "metadata$file_content_key": "the hash of the file"}
                added = {k: v.strip("'") if re.fullmatch(r"'[^']*'", v) else value.get(v, v) for k, v in c["added"].items()}
                related = [x for x in statements if c["path"] in x or f"'{rel}'" in x or x is s]
                out["tables"].setdefault(name, []).append({"table": c["table"], "path": c["path"], "rel": rel, "inbatch": inbatch,
                                                           "object_file": here, "added": added, "statements": related})
                batch_col = next((k for k, v in c["added"].items() if v == f"'{batch}'"), None)
                if name in filters and name not in out["raw"]:
                    out["raw"][name] = {"table": c["table"], "filter": f"({filters[name]})" + (f" and {batch_col} = '{batch}'" if batch_col else "")}
        obj = next((f["inbatch"] for fs in out["tables"].values() for f in fs if f["object_file"]), None)
        out["object_folder"] = obj.rsplit("/", 1)[0] if obj and "/" in obj else None
    if TARGET_LAYERS.index(stop_at) > TARGET_LAYERS.index("raw") and batch:
        test = (files.get(t.get("test") or "") or {}).get("text") or ""
        if "var('batch_id'" in test:
            out["test_command"] = f'dbt test --select {Path(str(t.get("test")).split(":", 1)[-1]).stem} --vars "{{batch_id: {batch}}}"'
    return out


def traces(lineage: dict, entries: list | None, files: dict, columns: dict | None = None, moves: dict | None = None) -> list[dict]:
    """The traces of SCOPE.yml (entries) on the lineage view: the route of one real object, and the runs of its test.

    lineage is the lineage view (Run.lineage). files gives the text of the test and proposal files, by ref (the map
    reads them). columns gives the columns of a node, for the query of its rows; moves the target components of a
    node (the transition of the target view), for the target walk.

    The route: the raw tables that the trace names, everything upstream of them along the data flow,
    then the dbt builds after them and the tables that the builds write, up to the layer "through".
    The route is in layer order; the map orders it by its layout. The checks come from the expected
    values of the test file, so the list has one source. Each check gets the node of the raw table
    that it reads, from the FROM of its line in the test.
    """
    layers = list(lineage.get("layers") or [])
    nodes = [{**n, "columns": (columns or {}).get(n["id"]) or [], "moves": (moves or {}).get(n["id"]) or []} for n in lineage.get("nodes") or []]
    edges = lineage.get("edges") or []
    by = {n["id"]: n for n in nodes}
    fq = {str(n.get("fq") or "").upper(): n["id"] for n in nodes}
    out, inn = defaultdict(set), defaultdict(set)
    for e in edges:
        if e["kind"] in TRACE_FLOW:
            out[e["from"]].add(e["to"])
            inn[e["to"]].add(e["from"])
    res = []
    for t in entries or []:
        names = [str(x) for x in t.get("tables") or []]
        tables = [fq[x.upper()] for x in names if x.upper() in fq]
        through = t.get("through") if t.get("through") in layers else "transform"
        last = layers.index(through)
        up = reach(tables, inn)
        down = reach(tables, out, lambda m: layers.index(by[m]["layer"]) <= last and (by[m]["type"] != "operation" or by[m].get("op_kind") == "dbt_build"))
        route = sorted(up | down, key=lambda i: (layers.index(by[i]["layer"]), i))
        groups = {"Source and stage": [i for i in route if i in up and i not in tables and by[i]["type"] != "operation"],
                  "Raw loads": [i for i in route if i in up and i not in tables and by[i]["type"] == "operation"],
                  "Raw tables": [i for i in route if i in tables],
                  "dbt builds": [i for i in route if i in down and i not in tables and by[i]["type"] == "operation"],
                  "dbt tables": [i for i in route if i in down and i not in tables and by[i]["type"] != "operation"]}
        text = (files.get(t.get("test") or "") or {}).get("text") or ""
        block = text[text.find("expected ("):text.find("actual (")] if "expected (" in text and "actual (" in text else ""
        # the table that each check reads: "from <cte>" (a step that reads one source table) or "from {{ source(...) }}"
        ctes = dict(re.findall(r"^(\w+) as \(\s*select .*?\bfrom \{\{ source\('\w+', '(\w+)'\) \}\}", text, re.M | re.S))
        actual = text[text.find("actual ("):] if "actual (" in text else ""
        reads = {c: (src or ctes.get(cte) or "").upper() for c, src, cte in
                 re.findall(r"select '([^']+)',.*?\bfrom (?:\{\{ source\('\w+', '(\w+)'\) \}\}|(\w+))", actual)}
        node_of = {x.upper().rsplit(".", 1)[-1]: fq[x.upper()] for x in names if x.upper() in fq}
        runs = t.get("runs") or []
        queries = {fq[str(k).upper()]: _query(f"Trace {t.get('name')}", by[fq[str(k).upper()]], str(v))
                   for k, v in (t.get("rows") or {}).items() if str(k).upper() in fq}
        walk = _walk(t, files, nodes, route, names)
        res.append({"id": t.get("id"), "name": t.get("name"), "object": t.get("object") or {}, "source": t.get("source") or {},
                    "missing": [x for x in names if x.upper() not in fq], "test": t.get("test"), "target": t.get("target"), "route": route,
                    "checks": [(c, e, node_of.get(reads.get(c, ""))) for c, e in re.findall(r"\(\s*'([^']*)',\s*'([^']*)'\s*\)", block)],
                    "runs": runs, "through": through, "groups": groups, "queries": queries, "roles": _roles(set(route), edges),
                    "walk": walk, "routes": walk.get("routes", [])})
    return res
