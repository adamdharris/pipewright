"""The target view: the target components of TARGET.yml, their objects, flows and Show choices.

    target_view(target, model, current, scope) -> (artefact, errors)   MAP: topology.target.json
    page_view(artefact, scope, model) -> dict                          the target part of the page data

One module owns the whole target view: validation of the topology of TARGET.yml, the placement of current
nodes, the target repositories at their git refs, the dbt operations and the Terraform objects of the files
of each component (proposed or built), the flows between them and the Show filter. pipewright/layout.py places
each view (layout). Callers do not assemble its parts or know the geometry of the target display. MAP writes the artefact with its display;
the page reads the display, or prepares an older artefact through the same rules.

The sections below are internal: the view, the dbt operations (target operations), and the Terraform
objects (target infrastructure objects). pipewright/hcleval.py evaluates Terraform expressions for the last.
"""
from __future__ import annotations

import copy
import itertools
import re
from pathlib import Path

import yaml

from .core import repo_paths, target_repositories
from .graph import TARGET_LAYERS, Graph
from .hcleval import UNKNOWN, Scope, raw_text
from .layout import layout
from .refsnap import at_refs
from .sqlscan import MATERIALIZED_RE, REF_RE, SOURCE_RE, strip_comments


def target_view(target: dict, model: dict, current: dict, scope: dict | None = None) -> tuple[dict, list[str]]:
    """Build the MAP artefact, its display and validation errors from TARGET.yml.

    A node can give "repository": the target repository that builds it, or a list, the main one first.
    Each name must be a target repository of SCOPE.yml (target.repository or target.infrastructure).
    Target files are read at that scope's ref. An invalid target keeps its errors but has no display.
    """
    tp = target.get("topology") or {}
    targets = [r["name"] for r in target_repositories(scope)] if scope is not None else None
    items = {t["id"]: t for t in target.get("items") or []}
    sources = target.get("sources") or {}
    g = Graph(model)
    errs, nodes, owner = [], [], {}
    for n in tp.get("nodes") or []:
        its = []
        for i in n.get("items") or []:
            if i in items:
                its.append(items[i])
            else:
                errs.append(f"target node {n.get('id')}: item {i} is not in the target items")
        for x in n.get("replaces") or []:
            if x not in g.E:
                errs.append(f"target node {n.get('id')}: replaced entity {x} is not in model.json")
        if n.get("layer") not in TARGET_LAYERS:
            errs.append(f"target node {n.get('id')}: layer {n.get('layer')} is not one of {list(TARGET_LAYERS)}")
        files = n.get("files") or []          # files that show the proposal, as "<folder>:<path>"; the map opens them in tabs
        if not isinstance(files, list) or not all(isinstance(f, str) and ":" in f for f in files):
            errs.append(f"target node {n.get('id')}: files must be a list of \"<folder>:<path>\"")
            files = []
        built_in = n.get("repository") or []
        built_in = [built_in] if isinstance(built_in, str) else built_in
        if not isinstance(built_in, list) or not all(isinstance(r, str) for r in built_in):
            errs.append(f"target node {n.get('id')}: repository must be a name or a list of names")
            built_in = []
        for r in built_in:
            if targets is not None and r not in targets:
                errs.append(f"target node {n.get('id')}: repository {r} is not a target repository of SCOPE.yml ({', '.join(targets) or 'none'})")
        st = {t["status"] for t in its}
        status = "open" if "open" in st or any(t.get("conflict") for t in its) else "proposed" if "proposed" in st else "decided" if st else "open"
        listed = list(dict.fromkeys([x for x in n.get("replaces") or [] if x in g.E] + [x for t in its for x in t.get("current") or [] if x in g.E]))
        for x in g.scope(listed):
            owner.setdefault(x, []).append(n["id"])
        nodes.append({"id": n["id"], "name": n["name"], "label": n.get("label"), "layer": n["layer"], "status": status, "items": [t["id"] for t in its],
                      "open_items": [t["id"] for t in its if t["status"] == "open" or t.get("conflict")],
                      "replaces": [{"id": x, "type": g.E[x]["type"], "name": g.E[x]["name"]} for x in listed], "files": files,
                      "repositories": built_in})
    ids = {n["id"] for n in nodes}
    flows = []
    for f in tp.get("flows") or []:
        if f.get("from") not in ids or f.get("to") not in ids:
            errs.append(f"target flow {f.get('from')} -> {f.get('to')}: a node is not in the target topology")
            continue
        if not f.get("source") or str(f["source"]).split("#", 1)[0] not in sources:
            errs.append(f"target flow {f['from']} -> {f['to']}: needs a 'source' from 'sources'")
        flows.append({"from": f["from"], "to": f["to"], "kind": f.get("kind", "flow"), "source": f.get("source")})
    named = []
    for pth in target.get("paths") or []:
        if pth.get("ends_at") not in ids or not pth.get("name"):
            errs.append(f"target path {pth.get('name')}: needs a 'name' and an 'ends_at' that is a target node")
            continue
        for src in pth.get("source") or []:
            if str(src).split("#", 1)[0] not in sources:
                errs.append(f"target path {pth['name']}: source {src} names no entry in 'sources'")
        named.append({"ends_at": pth["ends_at"], "name": pth["name"], "why": pth.get("why"), "source": pth.get("source") or []})
    transition = []
    for cn in current["nodes"]:
        transition.append({"current": cn["id"], "name": cn["name"], "type": cn["type"], "layer": cn.get("layer"),
                           "target": sorted(set(owner.get(cn["id"], [])))})
    unplaced = [t for t in transition if not t["target"]]
    unreached = [n["id"] for n in nodes if n["id"] not in {f["from"] for f in flows} | {f["to"] for f in flows}]
    out = {"system": model["system"], "view": "target", "layers": list(TARGET_LAYERS), "nodes": nodes, "flows": flows,
           "transition": transition, "unplaced": unplaced, "nodes_without_flow": unreached, "paths": named,
           "counts": {"nodes": len(nodes), "flows": len(flows), "by_status": {k: sum(1 for n in nodes if n["status"] == k) for k in ("decided", "proposed", "open")},
                      "current_nodes": len(transition), "current_placed": len(transition) - len(unplaced), "current_unplaced": len(unplaced)}}
    out["repositories"] = target_repositories(scope)
    tscope, read = at_refs(scope)
    out["read_at"] = read
    objects = _objects(out, tscope, model)
    out["operations"] = {k: v for k, v in objects.items() if k != "infrastructure"}
    if objects["infrastructure"] is not None:
        out["infrastructure"] = objects["infrastructure"]
    out["errors"] = errs
    if not errs:
        out["display"] = _page(out, objects)
    return out, errs


def page_view(tgt: dict, scope: dict | None, model: dict | None, *, read_at: list[dict] | None = None) -> dict:
    """The target page data. New MAP artefacts already hold it; older ones use their stored
    objects, reading target files at the scope's ref only when those objects are missing.
    Pass read_at with an already resolved scope to share the Files tab's exact snapshot."""
    if "display" in tgt:
        return copy.deepcopy(tgt["display"])
    tscope, read = at_refs(scope) if read_at is None else (scope, read_at)
    return _page({**tgt, "read_at": read}, _objects(tgt, tscope, model))


def _objects(tgt: dict, scope: dict | None, model: dict | None) -> dict:
    comps = tgt.get("nodes", [])
    tops = tgt.get("operations") or target_operations(comps, scope, model, tgt["layers"])
    tinf = tgt["infrastructure"] if "infrastructure" in tgt else target_infrastructure(
        comps, scope, model, tgt.get("flows", []), [o for o in tops["nodes"] if o["type"] == "operation"])
    return {**tops, "infrastructure": tinf}


def _page(tgt: dict, objects: dict) -> dict:
    return {**layout(_target_map(tgt, objects)),
            "unplaced": [u["current"] for u in tgt.get("unplaced", [])],
            "counts": {**tgt.get("counts", {}), "operations": objects["counts"]["operations"], "built": objects["counts"]["built"]},
            **_infra_data(objects["infrastructure"]),
            "repositories": tgt.get("repositories") or [],
            "read_at": tgt.get("read_at") or [],
            "variants": _target_variants(tgt, objects)}


SHOW = ("terraform", "dbt")   # the kinds of target objects that the Show filter of the map can turn off


def _target_map(tgt: dict, objects: dict, show: tuple[str, ...] = SHOW) -> dict:
    """The target view of the map, for layout (pipewright/layout.py): the components, and the dbt operations of their
    files with the models that they build. A component with operations leads its group (the group has its name).
    The stated flows stay between the components.

    show: the kinds of objects to draw ("terraform", "dbt"). Without a kind, its objects leave the view: a component
    with no other object is a box again, and a relation to a hidden object goes to its component, so the flow stays
    connected (the Show filter of the map, which draws the view of each choice).
    """
    comps = tgt.get("nodes", [])
    tops = objects
    tinf = objects["infrastructure"] or {"nodes": [], "edges": [], "objects": [], "notes": [], "counts": {}}
    hidden = ([n for n in tops["nodes"]] if "dbt" not in show else []) + ([n for n in tinf["nodes"]] if "terraform" not in show else [])
    gone = {n["id"]: n.get("component") for n in hidden}
    shown_ops = [n for n in tops["nodes"] if n["id"] not in gone]
    shown_inf = [n for n in tinf["nodes"] if n["id"] not in gone]
    owner = {o["component"] for o in shown_ops + shown_inf if o["type"] == "operation" or o.get("tool") == "terraform"}
    tnodes = [{"id": n["id"], "name": n["name"], "label": n.get("label"), "type": "component", "status": n["status"], "layer": n["layer"],
               "group": n["name"] if n["id"] in owner else n["layer"], "head": n["id"] in owner,
               "items": n["items"], "open_items": n["open_items"], "replaces": [r["id"] for r in n["replaces"]],
               "moves_from": [t["current"] for t in tgt.get("transition", []) if n["id"] in t["target"]], "files": n.get("files") or [],
               "repositories": n.get("repositories") or []} for n in comps]
    tnodes += [dict(o) for o in shown_ops] + [dict(o) for o in shown_inf]
    tflows = [{"from": f["from"], "to": f["to"], "kind": f.get("kind", "flow"), "confidence": "stated", "source": f.get("source")} for f in tgt.get("flows", [])]
    seen = {(f["from"], f["to"], f["kind"]) for f in tflows}
    for e in tops["edges"] + tinf["edges"]:
        a, b = gone.get(e["from"], e["from"]) if e["from"] in gone else e["from"], gone.get(e["to"], e["to"]) if e["to"] in gone else e["to"]
        if not a or not b or a == b or (a, b, e["kind"]) in seen:
            continue   # an object with no component, a relation inside one component, or a relation drawn already
        seen.add((a, b, e["kind"]))
        tflows.append({"from": a, "to": b, "kind": e["kind"], "confidence": "stated", "basis": e.get("basis")})
    return {"view": "target", "layers": tgt["layers"], "nodes": tnodes, "edges": tflows, "flows": tgt.get("flows", [])}


def _target_variants(tgt: dict, tops: dict) -> dict:
    """The target view for each choice of the Show filter that hides objects. The key is the kinds that stay, in the
    order of SHOW, joined by "|": "terraform", "dbt" or "" (none). Only the kinds that the run has; the full view is
    the target view itself. Each: nodes, edges, groups, heads and layouts."""
    present = [k for k, has in (("terraform", (tops["infrastructure"] or {}).get("nodes")), ("dbt", tops["nodes"])) if has]
    subsets = [tuple(k for k, bit in zip(present, bits) if bit) for bits in itertools.product((1, 0), repeat=len(present))][1:]
    out = {}
    for keep in subsets:
        out["|".join(keep)] = layout(_target_map(tgt, tops, keep + tuple(k for k in SHOW if k not in present)))
    return out


def _infra_data(tinf: dict | None) -> dict:
    """The Terraform part of the target page data: none for a run with no .tf file. The roles and warehouses have no
    box: the inspect panel of the objects names them (infra.objects)."""
    if not tinf or not (tinf["nodes"] or tinf["objects"] or tinf["notes"]):
        return {}
    return {"infra": {"counts": tinf["counts"], "notes": tinf["notes"],
                      "objects": {o["name"]: {k: o.get(k) for k in ("type", "status", "file", "line", "address", "attrs", "privileges")}
                                  for o in tinf["objects"]}}}


# ---------------------------------------------------------------- dbt operations (glossary: Target operation)
# Target operations: the dbt models that the target components name in `files:`, as operations of the target view.
#
# A component of TARGET.yml can give `files: ["<folder>:<path>", ...]`. Each file that is a dbt model (a .sql or
# a .py file under a model path of the dbt project of its folder) gives one operation, "build <model>", and the
# model that it builds. The ref() and source() calls of the file give the lineage between the operations.
#
# An operation is proposed until ASSESS finds the same model in the same repository: then it is built. MAP writes the
# operations to topology.target.json (key "operations"), and the pipeline map draws them. No ASSESS run is needed.
# A file that is not found gives no operation: it is listed in "missing".

# The resource paths of a dbt project, from dbt_project.yml, with the dbt defaults
DBT_PATHS = {"model-paths": ["models"], "macro-paths": ["macros"], "seed-paths": ["seeds"], "test-paths": ["tests"],
             "snapshot-paths": ["snapshots"], "analysis-paths": ["analyses"], "docs-paths": []}
MODEL_EXT = {".sql", ".py"}
PY_COMMENT_RE = re.compile(r"(?m)#.*$")


def dbt_base(scope: dict | None, folder: str) -> Path | None:
    """The folder of a "<folder>:<path>" reference that has a dbt_project.yml at its top: a repository of SCOPE.yml
    (current or target), or a folder under a search root. None when there is no dbt project."""
    repos = repo_paths(scope)
    bases = [repos[folder]] if folder in repos else [Path(s) / folder for s in (scope or {}).get("search_roots") or []]
    return next((b for b in bases if (b / "dbt_project.yml").is_file()), None)


def dbt_project(base: Path) -> dict:
    try:
        return yaml.safe_load((base / "dbt_project.yml").read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return {}


def model_roots(project: dict) -> list[str]:
    """The model paths of a dbt project, without a trailing slash."""
    return [p.strip("/") for p in project.get("model-paths") or DBT_PATHS["model-paths"] if isinstance(p, str)]


def model_root(rel: str, roots: list[str]) -> str | None:
    """The model path that holds a file, when the file is a dbt model (.sql or .py). Macros, tests, seeds and YAML give None."""
    if Path(rel).suffix.lower() not in MODEL_EXT:
        return None
    return next((r for r in roots if rel.startswith(r + "/")), None)


def refs_of(text: str, python: bool = False) -> tuple[list[str], list[str]]:
    """The models that a model refers to, and its sources as "<source>.<table>", in the order of the file.

    SQL: {{ ref('x') }}, {{ ref("package", "x") }} and {{ source('a', 'b') }}. Python: dbt.ref("x") and dbt.source("a", "b").
    The two-argument ref gives the model of another package: the model name is the second argument. Comments are skipped.
    """
    text = PY_COMMENT_RE.sub("", text) if python else strip_comments(text)
    refs = [m.group(2) or m.group(1) for m in REF_RE.finditer(text)]
    sources = [f"{m.group(1)}.{m.group(2)}" for m in SOURCE_RE.finditer(text)]
    return list(dict.fromkeys(refs)), list(dict.fromkeys(sources))


def materialized(text: str, project: dict, rel: str, root: str) -> str:
    """The materialisation of a model: its config() first, then the +materialized of its folder in dbt_project.yml.
    The dbt default is a view for SQL and a table for Python."""
    m = MATERIALIZED_RE.search(text)
    if m:
        return m.group(1)
    cfg = (project.get("models") or {}).get(project.get("name")) or {}
    found = "table" if rel.endswith(".py") else "view"
    for part in [""] + rel[len(root) + 1:].split("/")[:-1]:
        cfg = cfg.get(part) if part else cfg
        if not isinstance(cfg, dict):
            break
        found = cfg.get("+materialized") or cfg.get("materialized") or found
    return str(found)


GENERATE_SCHEMA_RE = re.compile(r"\{%-?\s*macro\s+generate_schema_name\s*\(")


def overrides_schema_name(base: Path | None, project: dict) -> bool:
    """Whether a dbt project defines its own generate_schema_name macro in its macro paths. Without one, dbt builds a
    model with +schema <custom> into "<target schema>_<custom>", not into <custom>."""
    if not base:
        return False
    for mp in project.get("macro-paths") or DBT_PATHS["macro-paths"]:
        d = base / str(mp).strip("/")
        for f in sorted(d.rglob("*.sql")) if d.is_dir() else []:
            if GENERATE_SCHEMA_RE.search(f.read_text(encoding="utf-8", errors="replace")):
                return True
    return False


def target_schema(base: Path | None, project: dict) -> str | None:
    """The schema of the default target of the project's profile, from a profiles.yml in the project folder. Upper case."""
    f = base / "profiles.yml" if base else None
    if not f or not f.is_file():
        return None
    try:
        prof = (yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get(project.get("profile")) or {}
    except (yaml.YAMLError, AttributeError):
        return None
    out = (prof.get("outputs") or {}).get(prof.get("target")) if isinstance(prof, dict) else None
    schema = out.get("schema") if isinstance(out, dict) else None
    return str(schema).upper() if schema and "{" not in str(schema) else None


def deployed_schemas(base: Path | None, project: dict, custom: str | None) -> list[str]:
    """The schemas that the model of a folder with +schema <custom> can be deployed in: <custom> as it is, which a
    project with its own generate_schema_name gives, and, for a project with dbt's default macro whose profile names
    the target schema, "<target schema>_<custom>". A schema with another prefix (a CI build) is not one of them."""
    if not custom:
        return []
    out = [custom]
    default = None if overrides_schema_name(base, project) else target_schema(base, project)
    return out + [f"{default}_{custom}"] if default else out


def model_schema(project: dict, rel: str, root: str) -> str | None:
    """The +schema of the folder of a model in dbt_project.yml (the deepest folder that sets it), upper case. None when no
    folder sets one. It is the custom schema name: a project with its own generate_schema_name builds into it as it is,
    dbt's default builds into "<target schema>_<custom>" (overrides_schema_name, built_by)."""
    cfg = (project.get("models") or {}).get(project.get("name")) or {}
    found = None
    for part in [""] + rel[len(root) + 1:].split("/")[:-1]:
        cfg = cfg.get(part) if part else cfg
        if not isinstance(cfg, dict):
            break
        found = cfg.get("+schema") or cfg.get("schema") or found
    return str(found).upper() if found else None


DEPLOYED = {"view", "table", "dynamic_table", "materialized_view"}


def built_by(model: dict | None, repo: str, name: str, schema: str | list[str] | None = None) -> list[str]:
    """The entities of model.json that show that ASSESS found the dbt model <name> in <repo>: the operation
    op:build:<repo>:<name>, a dbt_model file entity of the same repository and name, or (with schema) the deployed
    relation: a view or a table named <name> in the schema <schema> (or one of a list, deployed_schemas) of any
    database that ASSESS scanned.

    A relation that a dbt model of another repository could have made is not this model: for example the table of the
    same name that the current pipeline builds. When model.json has a dbt model of the same name in another repository,
    or another repository writes the relation, no deployed relation counts. Then the model is built only when its
    own repository is scanned, or after the other model is gone (retired)."""
    entities = (model or {}).get("entities") or []
    others = {r["to"] for r in (model or {}).get("relations") or []
              if r.get("type") == "writes" and str(r.get("from", "")).startswith("op:build:")
              and not str(r["from"]).startswith(f"op:build:{repo}:")}
    claimed = any(str(e["id"]).startswith("op:build:") and not str(e["id"]).startswith(f"op:build:{repo}:")
                  and str(e["id"]).rsplit(":", 1)[-1].lower() == name.lower() for e in entities)
    out = []
    for e in entities:
        a = e.get("attrs") or {}
        if e["id"] == f"op:build:{repo}:{name}":
            out.append(e["id"])
        elif e.get("type") == "dbt_model" and a.get("repo") == repo and Path(str(a.get("path") or "")).stem == name:
            out.append(e["id"])
        elif (schema and not claimed and e.get("type") in DEPLOYED and str(e.get("name") or "").upper() == name.upper()
              and e["id"] not in others):
            parts = str(a.get("fq") or "").upper().split(".")
            if len(parts) == 3 and parts[1] in ([schema] if isinstance(schema, str) else schema):
                out.append(e["id"])
    return out


def target_operations(nodes: list[dict], scope: dict | None, model: dict | None, layers: list[str]) -> dict:
    """The dbt operations of the target components (the "nodes" of the target view), their models and the lineage.

    Returns {"nodes": [...], "edges": [...], "missing": [...], "counts": {...}}. A node is an operation (id "top:build:<folder>:<model>"),
    the model that it builds (type table or view, id "tobj:<folder>:<model>"), or an input that no component lists (type "dbt_input":
    a source, id "tin:source:<source>.<table>", a seed that a component lists, id "tin:seed:<seed>", or a model, id "tin:ref:<model>").
    An edge reads (model or input -> operation) or
    writes (operation -> model). A model listed by two components belongs to the first one.
    """
    projects: dict[str, tuple[Path | None, dict]] = {}
    ops, outs, missing, seeds = [], {}, [], {}
    schemas: dict[tuple, list[str]] = {}
    for comp in nodes:
        for ref in comp.get("files") or []:
            folder, _, rel = ref.partition(":")
            if folder not in projects:
                base = dbt_base(scope, folder)
                projects[folder] = (base, dbt_project(base) if base else {})
            base, project = projects[folder]
            if base and rel.endswith(".csv") and any(rel.startswith(p.strip("/") + "/") for p in project.get("seed-paths") or DBT_PATHS["seed-paths"]):
                seeds.setdefault(Path(rel).stem, comp)   # a ref() can read a seed
            root = model_root(rel, model_roots(project)) if base else None
            if root is None:
                continue
            f = base / rel
            if not f.is_file() or not f.resolve().is_relative_to(base.resolve()):
                missing.append(ref)
                continue
            name = Path(rel).stem
            if name in outs:
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            refs, sources = refs_of(text, rel.endswith(".py"))
            custom = model_schema(project, rel, root)
            if (folder, custom) not in schemas:
                schemas[(folder, custom)] = deployed_schemas(base, project, custom)
            found = built_by(model, folder, name, schemas[(folder, custom)])
            status = "built" if found else "proposed"
            op = {"id": f"top:build:{folder}:{name}", "type": "operation", "op_kind": "dbt_build", "name": f"build {name}", "model": name,
                  "component": comp["id"], "layer": comp["layer"], "group": comp["name"], "status": status, "built_by": found,
                  "file": ref, "repo": folder, "refs": refs, "sources": sources}
            mat = materialized(text, project, rel, root)
            outs[name] = {"id": f"tobj:{folder}:{name}", "type": "view" if mat == "view" else "table", "name": name, "materialized": mat,
                          "component": comp["id"], "layer": comp["layer"], "group": comp["name"], "status": status, "built_by": found,
                          "file": ref, "repo": folder}
            ops.append(op)
    inputs, edges = {}, []
    for op in ops:
        edges.append({"from": op["id"], "to": outs[op["model"]]["id"], "kind": "writes"})
        for r in op["refs"]:
            if r in outs:
                edges.append({"from": outs[r]["id"], "to": op["id"], "kind": "reads", "basis": f"ref('{r}')"})
                continue
            if r in seeds:   # a seed that a component lists: in the group of that component
                s = seeds[r]
                inputs.setdefault(f"tin:seed:{r}", {"id": f"tin:seed:{r}", "type": "dbt_input", "input_kind": "seed", "name": r, "layer": s["layer"],
                                                    "group": s["name"], "component": s["id"], "status": "input"})
                edges.append({"from": f"tin:seed:{r}", "to": op["id"], "kind": "reads", "basis": f"ref('{r}')"})
                continue
            inputs.setdefault(f"tin:ref:{r}", {"id": f"tin:ref:{r}", "type": "dbt_input", "input_kind": "ref", "name": r, "layer": op["layer"],
                                               "group": "models that no component lists", "status": "input"})
            edges.append({"from": f"tin:ref:{r}", "to": op["id"], "kind": "reads", "basis": f"ref('{r}')"})
        for s in op["sources"]:
            # a dbt source is a raw table: it goes to the raw layer of the target
            inputs.setdefault(f"tin:source:{s}", {"id": f"tin:source:{s}", "type": "dbt_input", "input_kind": "source", "name": s,
                                                  "layer": "raw" if "raw" in layers else op["layer"], "group": "dbt sources", "status": "input"})
            edges.append({"from": f"tin:source:{s}", "to": op["id"], "kind": "reads", "basis": "source('{}', '{}')".format(*s.split(".", 1))})
    out_nodes = ops + list(outs.values()) + list(inputs.values())
    built = sum(1 for o in ops if o["status"] == "built")
    return {"nodes": out_nodes, "edges": edges, "missing": missing,
            "counts": {"operations": len(ops), "built": built, "proposed": len(ops) - built, "inputs": len(inputs), "edges": len(edges),
                       "by_component": {c["id"]: sum(1 for o in ops if o["component"] == c["id"]) for c in nodes if any(o["component"] == c["id"] for o in ops)}}}


# ---------------------------------------------------------------- Terraform objects (glossary: Target infrastructure object)
# Target infrastructure: the Snowflake objects that the Terraform files (.tf) of the target components make.
#
# A component of TARGET.yml can name .tf files in `files:`. python-hcl2 parses them (pinned: HCL2_PIN), and
# pipewright/hcleval.py evaluates the literal part of each expression: a name such as "GEN_${each.key}_PIPELINE_ROLE" with
# for_each over a literal local map, or local.env[terraform.workspace] when the map has one workspace. Each resource
# of a box kind (KIND) gives one object for each instance, with its full name, file and line. A module call with a
# local source gives the objects of the module. A grant gives no box: it is attached to the object that it grants on.
# Roles and warehouses are not boxes either: the inspect panel shows them on the objects (grants, warehouse of a task).
#
# Edges: a stage uses its storage integration, a stage is read by the next component of the stated flows, a task runs
# the tasks that come after it, and a task with EXECUTE DBT PROJECT runs the components whose dbt operations it builds.
# An object is proposed until model.json has the same object (type and full name, case-insensitive) or the same
# Terraform resource: then it is built. Without python-hcl2 there are no objects, only a note. Nothing runs terraform.

HCL2_PIN = "python-hcl2==8.1.4"

# The resource types that give a box, by box kind. Roles and warehouses give an object without a box.
KIND = [("snowflake_database", "database"), ("snowflake_schema", "schema"), ("snowflake_stage", "stage"),
        ("snowflake_file_format", "file_format"), ("snowflake_task", "task"), ("snowflake_service_user", "user"),
        ("snowflake_legacy_service_user", "user"), ("snowflake_user", "user"), ("snowflake_warehouse", "warehouse"),
        ("snowflake_account_role", "role"), ("snowflake_role", "role")]
BOXES = ["integration", "database", "schema", "file_format", "stage", "user", "task"]   # the order in a group
SCHEMA_LEVEL = {"stage", "file_format", "task"}
OBJECT_TYPE = {"DATABASE": "database", "SCHEMA": "schema", "STAGE": "stage", "FILE FORMAT": "file_format", "TASK": "task",
               "WAREHOUSE": "warehouse", "INTEGRATION": "integration", "USER": "user", "ROLE": "role"}
MODEL_TYPES = {"user": {"user", "service_user"}}
SHOWN = ["comment", "url", "storage_integration", "storage_provider", "storage_allowed_locations", "warehouse", "schedule",
         "started", "sql_statement", "default_role", "default_warehouse", "warehouse_size", "auto_suspend", "enabled",
         "with_managed_access", "data_retention_time_in_days"]
BLOCK_RE = re.compile(r'^\s*(resource|module)\s+"([^"]+)"(?:\s+"([^"]+)")?')
DBT_RE = re.compile(r"EXECUTE\s+DBT\s+PROJECT\s+(\S+)(?:\s+ARGS\s*=\s*'([^']*)')?", re.I)


def kind_of(rtype: str) -> str | None:
    if not rtype.startswith("snowflake_"):
        return None
    if rtype.startswith("snowflake_grant_"):
        return "grant"
    if "_integration" in rtype:
        return "integration"
    return next((k for p, k in KIND if rtype == p or rtype.startswith(p + "_")), None)


def norm(name) -> str:
    return str(name).replace('"', "").upper()


def load_hcl2():
    try:
        import hcl2
        return hcl2
    except ImportError:
        return None


class NS:
    """A namespace for a reference: local.x, var.x or <resource type>.x."""

    def __init__(self, fn):
        self.fn = fn

    def attr(self, key):
        return self.fn(key)


class Instance:
    """One instance of a resource: its attributes are evaluated when they are read."""

    def __init__(self, rtype: str, body: dict, scope: Scope):
        self.rtype, self.body, self.scope, self.memo = rtype, body, scope, {}

    def attr(self, a):
        if a not in self.memo:
            self.memo[a] = UNKNOWN
            if a == "fully_qualified_name":
                parts = [self.attr(x) for x in ("database", "schema", "name") if x in self.body]
                ok = parts and UNKNOWN not in parts and all(isinstance(p, str) for p in parts)
                self.memo[a] = ".".join(f'"{p}"' for p in parts) if ok else UNKNOWN
            elif a in self.body:
                self.memo[a] = self.scope.eval(self.body[a])
        return self.memo[a]


class Module:
    """The .tf files of one folder: its locals, variables, resources and module calls. A child module gets its
    arguments from the scope of the caller."""

    def __init__(self, folder: Path, hcl2, notes: list, args: dict | None = None, caller: "Module | None" = None, prefix: str = ""):
        self.dir, self.args, self.caller, self.prefix = folder, args, caller, prefix
        self.locals, self.defaults, self.resources, self.calls, self.memo = {}, {}, {}, {}, {}
        for f in sorted(folder.glob("*.tf")):
            try:
                with f.open(encoding="utf-8") as fh:
                    data = hcl2.load(fh)
            except Exception as e:   # noqa: BLE001 - python-hcl2 raises its own parse errors
                notes.append(f"{f.name}: python-hcl2 could not parse it ({type(e).__name__})")
                continue
            lines = {}
            for k, line in enumerate(f.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                m = BLOCK_RE.match(line)
                if m:
                    lines.setdefault(m.groups(), k)
            for blk in data.get("locals") or []:
                self.locals.update({k: v for k, v in blk.items() if not k.startswith("__")})
            for blk in data.get("variable") or []:
                for n, body in blk.items():
                    if not n.startswith("__"):
                        self.defaults[unq(n)] = body.get("default")
            for blk in data.get("resource") or []:
                for t, named in blk.items():
                    for n, body in named.items():
                        if not n.startswith("__"):
                            t_, n_ = unq(t), unq(n)
                            self.resources[(t_, n_)] = {"body": body, "file": f, "line": lines.get(("resource", t_, n_))}
            for blk in data.get("module") or []:
                for n, body in blk.items():
                    if not n.startswith("__"):
                        self.calls[unq(n)] = {"body": body, "file": f, "line": lines.get(("module", unq(n), None))}
        self.scope = Scope(self.root)

    def root(self, name):
        if name == "local":
            return NS(self.local)
        if name == "var":
            return NS(self.var)
        if name == "terraform":
            return {"workspace": UNKNOWN}   # the only key of a map indexed by it is taken (hcleval.get)
        if any(t == name for t, _ in self.resources):
            return NS(lambda n: self.value(name, n))
        return UNKNOWN

    def _once(self, key, fn):
        if key not in self.memo:
            self.memo[key] = UNKNOWN   # a cycle gives UNKNOWN
            self.memo[key] = fn()
        return self.memo[key]

    def local(self, n):
        return self._once(("local", n), lambda: self.scope.eval(self.locals[n]) if n in self.locals else UNKNOWN)

    def var(self, n):
        if self.args is not None and n in self.args:
            return self._once(("var", n), lambda: self.caller.scope.eval(self.args[n]))
        return self._once(("var", n), lambda: self.scope.eval(self.defaults[n]) if n in self.defaults else UNKNOWN)

    def instances(self, t: str, n: str):
        """[(key, Instance)], or None when for_each or count is not known."""
        def make():
            body = self.resources[(t, n)]["body"]
            if "for_each" in body:
                fe = self.scope.eval(body["for_each"])
                pairs = list(fe.items()) if isinstance(fe, dict) else [(x, x) for x in fe] if isinstance(fe, list) else None
                return None if pairs is None else [(str(k), Instance(t, body, self.scope.child(each={"key": str(k), "value": v}))) for k, v in pairs]
            if "count" in body:
                c = self.scope.eval(body["count"])
                return [(str(i), Instance(t, body, self.scope.child(count={"index": i}))) for i in range(c)] if isinstance(c, int) else None
            return [(None, Instance(t, body, self.scope))]
        return self._once(("inst", t, n), make)

    def value(self, t, n):
        if (t, n) not in self.resources:
            return UNKNOWN
        insts = self.instances(t, n)
        if insts is None:
            return UNKNOWN
        body = self.resources[(t, n)]["body"]
        if "for_each" in body:
            return {k: i for k, i in insts}
        return [i for _, i in insts] if "count" in body else insts[0][1]


def unq(s: str) -> str:
    return s[1:-1] if len(s) > 1 and s[0] == s[-1] == '"' else s


def text(v) -> str | None:
    if v is UNKNOWN or v is None or isinstance(v, dict):
        return None
    if isinstance(v, list):
        return ", ".join(str(x) for x in v if x is not UNKNOWN)
    return str(v).lower() if isinstance(v, bool) else str(v)


def grant_of(rtype: str, b: dict) -> dict | None:
    """The role, privileges and target of a grant: {"role", "text", "on": (TYPE, name) or None, "to_role"}."""
    first = lambda k: (b.get(k) or [{}])[0] if isinstance(b.get(k), list) else {}   # noqa: E731
    if rtype == "snowflake_grant_account_role":
        role = b.get("role_name")
        if b.get("user_name") not in (None, UNKNOWN):
            return {"role": role, "on": ("USER", b["user_name"]), "text": f"role: {text(role) or '?'}"}
        return {"role": role, "on": ("ROLE", b.get("parent_role_name")), "text": f"has role: {text(role) or '?'}"}
    role = b.get("account_role_name") or b.get("database_role_name")
    privs = "owner" if rtype == "snowflake_grant_ownership" else "ALL" if b.get("all_privileges") is True else text(b.get("privileges")) or "?"
    on, scope_txt = None, ""
    if b.get("on_account") is True:
        on = ("ACCOUNT", None)
    for blk in ("on_account_object", "on", "on_schema_object"):
        o = first(blk)
        if o.get("object_name") not in (None, UNKNOWN):
            on = (str(o.get("object_type")).upper(), o["object_name"])
        for fa in ("future", "all"):
            sub = (o.get(fa) or [{}])[0] if isinstance(o.get(fa), list) else {}
            if sub:
                where = ("SCHEMA", sub.get("in_schema")) if sub.get("in_schema") not in (None, UNKNOWN) else ("DATABASE", sub.get("in_database"))
                on, scope_txt = where, f" on {fa} {text(sub.get('object_type_plural')) or 'objects'}"
    s = first("on_schema")
    if s:
        on = ("SCHEMA", s["schema_name"]) if s.get("schema_name") not in (None, UNKNOWN) else on
        for k in ("all_schemas_in_database", "future_schemas_in_database"):
            if s.get(k) not in (None, UNKNOWN):
                on, scope_txt = ("DATABASE", s[k]), f" on {k.split('_')[0]} schemas"
    if on and on[1] is UNKNOWN:
        on = None
    return {"role": role, "on": on, "text": f"{privs}{scope_txt}: {text(role) or '?'}" if privs != "owner" else f"owner: {text(role) or '?'}"}


def model_index(model: dict | None) -> dict:
    idx: dict = {}
    for e in (model or {}).get("entities") or []:
        a = e.get("attrs") or {}
        for key in {e.get("name"), a.get("fq"), str(e["id"]).split(":", 1)[-1]}:
            if key:
                idx.setdefault((e.get("type"), norm(key)), []).append(e["id"])
        idx.setdefault(("tf", e["id"]), []).append(e["id"])
    return idx


def model_tags(scope: dict | None, ops: list[dict]) -> dict[str, set]:
    """The tags of each dbt model: config(tags=...) in its file, and tags or config.tags in the YAML files of its folder."""
    out: dict[str, set] = {}
    paths = repo_paths(scope)
    for o in ops:
        folder, _, rel = o["file"].partition(":")
        f = paths.get(folder, Path("-")) / rel
        tags = set()
        if f.is_file():
            m = re.search(r"tags\s*=\s*\[([^\]]*)\]|tags\s*=\s*['\"](\w+)['\"]", f.read_text(encoding="utf-8", errors="replace"))
            if m:
                tags |= set(re.findall(r"\w+", m.group(1) or m.group(2)))
            for y in f.parent.glob("*.yml"):
                try:
                    doc = yaml.safe_load(y.read_text(encoding="utf-8")) or {}
                except yaml.YAMLError:
                    continue
                for mdl in doc.get("models") or [] if isinstance(doc, dict) else []:
                    if isinstance(mdl, dict) and mdl.get("name") == o["model"]:
                        t = mdl.get("tags") or (mdl.get("config") or {}).get("tags") or []
                        tags |= set([t] if isinstance(t, str) else t)
        out[o["id"]] = tags
    return out


def runs_of(args: str | None, comps: list[dict], ops: list[dict], tags: dict) -> tuple[list[str], str | None]:
    """The components that one EXECUTE DBT PROJECT runs, and a note when the ARGS were not read."""
    by_comp = [c["id"] for c in comps if any(o["component"] == c["id"] for o in ops)]
    words = (args or "").split()
    if not words:
        return by_comp, None if args is None else "no ARGS: all dbt operations"
    if words[0] == "run-operation" and len(words) > 1:
        return [c["id"] for c in comps if any(Path(f.partition(":")[2]).stem == words[1] and "macros/" in f for f in c.get("files") or [])], None
    sel, flag = {"--select": [], "--exclude": []}, None
    for w in words[1:]:
        flag = {"-s": "--select", "--models": "--select", "-m": "--select"}.get(w, w) if w.startswith("-") else flag
        if not w.startswith("-") and flag in sel:
            sel[flag].append(w)
    other = [w for ws in sel.values() for w in ws if not w.startswith("tag:")]
    if other:
        return by_comp, f"selector not read: {' '.join(other)}"

    def keep(o):
        t = tags.get(o["id"], set())
        return (not sel["--select"] or any(w[4:] in t for w in sel["--select"])) and not any(w[4:] in t for w in sel["--exclude"])
    return [c for c in by_comp if any(keep(o) for o in ops if o["component"] == c)], None


def target_infrastructure(nodes: list[dict], scope: dict | None, model: dict | None, flows: list[dict], ops: list[dict]) -> dict | None:
    """The Terraform objects of the target components. None when no component names a .tf file.

    Returns {"nodes": the objects with a box, "objects": roles and warehouses, "edges", "grants", "missing", "notes", "counts"}.
    A .tf file that two components name belongs to the component whose first repository is the folder of the file,
    else to the first one. A module source that a listed module call reads gives its objects through that call.
    """
    listed = {}
    for c in nodes:
        for ref in c.get("files") or []:
            if ref.lower().endswith(".tf"):
                listed.setdefault(ref, []).append(c)
    if not listed:
        return None
    out = {"nodes": [], "objects": [], "edges": [], "grants": [], "missing": [], "notes": []}
    hcl2 = load_hcl2()
    if hcl2 is None:
        out["notes"].append(f"python-hcl2 is not installed: no Terraform objects. Run: python -m pip install {HCL2_PIN}")
        out["counts"] = counts(out, nodes)
        return out
    paths = repo_paths(scope)
    modules: dict[Path, Module] = {}
    files = []
    for ref, cs in listed.items():
        folder, _, rel = ref.partition(":")
        base = paths.get(folder) or next((Path(s) / folder for s in (scope or {}).get("search_roots") or [] if (Path(s) / folder).is_dir()), None)
        f = base / rel if base else None
        if not f or not f.is_file():
            out["missing"].append(ref)
            continue
        comp = next((c for c in cs if (c.get("repositories") or [None])[0] == folder), cs[0])
        files.append((ref, folder, base, f.resolve(), comp))
    for _, _, _, f, _ in files:
        if f.parent not in modules:
            modules[f.parent] = Module(f.parent, hcl2, out["notes"])
    def source(mod: Module, call: dict) -> str | None:
        src = text(mod.scope.eval(call["body"].get("source")))
        return src if src and src.startswith(".") else None   # only a local module is read
    covered = {(f.parent / source(modules[f.parent], c)).resolve() for _, _, _, f, _ in files
               for c in modules[f.parent].calls.values() if c["file"] == f and source(modules[f.parent], c)}
    records, grants = [], []

    def emit(mod: Module, t: str, n: str, comp: dict, folder: str, base: Path):
        r = mod.resources[(t, n)]
        kind = kind_of(t)
        if kind is None:
            return
        fileref = f"{folder}:{r['file'].resolve().relative_to(base.resolve()).as_posix()}"
        addr = f"{mod.prefix}{t}.{n}"
        insts = mod.instances(t, n)
        common = {"component": comp["id"], "layer": comp["layer"], "group": comp["name"], "file": fileref, "line": r["line"], "repo": folder}
        if insts is None:
            per = raw_text(r["body"].get("for_each") or r["body"].get("count")) or "?"
            insts, unresolved = [(None, Instance(t, r["body"], mod.scope))], f" (one per {per})"
        else:
            unresolved = ""
        for key, inst in insts:
            a = addr + (f'["{key}"]' if key is not None else "")
            if kind == "grant":
                g = grant_of(t, {k: inst.attr(k) for k in r["body"] if not k.startswith("__")})
                grants.append({**g, "address": a + unresolved, **common})
                continue
            name, fq = text(inst.attr("name")), inst.attr("fully_qualified_name")
            fq = norm(fq) if isinstance(fq, str) else name if kind not in SCHEMA_LEVEL | {"schema"} else None
            rec = {"id": f"tinf:{folder}:{addr}" + (f":{key}" if key is not None else ""), "type": kind, "name": name or (addr + unresolved),
                   "fq": fq, "address": a + unresolved, "resource_type": t, "resolved": bool(name and not unresolved), "tool": "terraform",
                   **common, "attrs": {k: v for k in SHOWN if k in r["body"] and (v := text(inst.attr(k))) is not None}, "grants": [],
                   "_inst": inst}
            records.append(rec)
    for ref, folder, base, f, comp in files:
        mod = modules[f.parent]
        if f.parent in covered and not any(c["file"] == f for c in mod.calls.values()):
            continue   # the source of a listed module call: its objects come through the call
        for (t, n), r in mod.resources.items():
            if r["file"] == f:
                emit(mod, t, n, comp, folder, base)
        for name, call in mod.calls.items():
            src = source(mod, call)
            if call["file"] != f or not src:
                continue
            d = (f.parent / src).resolve()
            if not d.is_dir():
                out["notes"].append(f"module.{name}: source {src} not found")
                continue
            args = {k: v for k, v in call["body"].items() if not k.startswith("__") and k not in ("source", "version", "providers", "for_each", "count", "depends_on")}
            child = Module(d, hcl2, out["notes"], args, mod, f"{mod.prefix}module.{name}.")
            for (t, n) in child.resources:
                emit(child, t, n, comp, folder, base)
    # status, then the boxes, the objects without a box, the grants and the edges
    idx = model_index(model)
    by_name = {}
    for rec in records:
        types = MODEL_TYPES.get(rec["type"], {rec["type"]})
        found = [i for t in types for i in idx.get((t, norm(rec["fq"])), [])] if rec["fq"] else []
        found += idx.get(("tf", f"tf:{rec['repo']}:{rec['address'].split('[')[0].split(' (')[0]}"), [])
        rec.update(status="built" if found else "proposed", built_by=sorted(set(found)))
        if rec["fq"]:
            by_name.setdefault((rec["type"], norm(rec["fq"])), rec)
    for g in grants:
        on = g.pop("on")
        target = by_name.get((OBJECT_TYPE.get(on[0]), norm(on[1]))) if on and on[1] is not None else None
        g.update(role=text(g["role"]), on_type=on[0] if on else None, on_name=text(on[1]) if on else None, attached_to=target["id"] if target else None)
        if target:
            target["grants"].append({"text": g["text"], "address": g["address"], "file": g["file"], "line": g["line"]})
    out["grants"] = grants
    for r in records:   # a Terraform role: what it can do, for the inspect panel of the objects that name it
        if r["type"] == "role":
            r["privileges"] = [f"{g['text'].rsplit(':', 1)[0]} on {(g['on_type'] or '?').lower()} {g['on_name'] or ''}".strip()
                               for g in grants if g["role"] and norm(g["role"]) == norm(r["name"]) and g["on_type"] != "USER"]
    for u in (r for r in records if r["type"] == "user"):   # a user runs a task when one of its roles has OPERATE on it
        roles = {norm(g["role"]) for g in grants if g["attached_to"] == u["id"] and g["role"]}
        for g in grants:
            if g["role"] and norm(g["role"]) in roles and "OPERATE" in g["text"].split(":")[0] and g["on_type"] == "TASK" and g["attached_to"]:
                out["edges"].append({"from": u["id"], "to": g["attached_to"], "kind": "runs", "basis": f"OPERATE through the role {g['role']}"})
    edges = out["edges"]
    tasks = {norm(r["fq"]): r for r in records if r["type"] == "task" and r["fq"]}
    comps = {c["id"]: c for c in nodes}
    tags = model_tags(scope, ops) if any(DBT_RE.search(r["attrs"].get("sql_statement") or "") for r in records) else {}
    for r in records:
        inst = r.pop("_inst")
        if r["type"] == "stage":
            si = text(inst.attr("storage_integration"))
            if si and ("integration", norm(si)) in by_name:
                edges.append({"from": r["id"], "to": by_name[("integration", norm(si))]["id"], "kind": "uses", "basis": "storage_integration"})
            for f in flows:
                if f.get("from") == r["component"] and f.get("kind", "flow") != "runs" and f.get("to") in comps:
                    edges.append({"from": r["id"], "to": f["to"], "kind": "reads", "basis": f"the stated flow {f['from']} -> {f['to']}"})
        if r["type"] == "task":
            after = inst.attr("after")
            for a in after if isinstance(after, list) else []:
                if isinstance(a, str) and norm(a) in tasks:
                    edges.append({"from": tasks[norm(a)]["id"], "to": r["id"], "kind": "runs", "basis": "after"})
            m = DBT_RE.search(r["attrs"].get("sql_statement") or "")
            if m:
                runs, note = runs_of(m.group(2), nodes, ops, tags)
                r["runs_dbt"] = {"project": m.group(1), "args": m.group(2), "note": note}
                edges += [{"from": r["id"], "to": c, "kind": "runs", "basis": f"EXECUTE DBT PROJECT {m.group(1)}" + (f" ARGS '{m.group(2)}'" if m.group(2) else "")}
                          for c in runs if c != r["component"]]
    before = {e["to"]: e["from"] for e in edges if e.get("basis") == "after"}
    for r in records:
        box = r["type"] in BOXES
        if box:   # the order in the group: by kind, a task after the tasks before it
            d, cur = 0, r["id"]
            while cur in before and d < len(records):
                d, cur = d + 1, before[cur]
            r["seq"] = BOXES.index(r["type"]) * 100 + d
        (out["nodes"] if box else out["objects"]).append(r)
    out["counts"] = counts(out, nodes)
    return out


def counts(out: dict, nodes: list[dict]) -> dict:
    ns = out["nodes"]
    built = sum(1 for n in ns if n["status"] == "built")
    by = {}
    for c in nodes:
        ids = {n["id"] for n in ns if n["component"] == c["id"]}
        k = {"objects": len(ids), "other": sum(1 for o in out["objects"] if o["component"] == c["id"]),
             "edges": sum(1 for e in out["edges"] if e["from"] in ids), "grants": sum(1 for g in out["grants"] if g["component"] == c["id"])}
        if any(k.values()):
            by[c["id"]] = k
    return {"objects": len(ns), "built": built, "proposed": len(ns) - built, "other": len(out["objects"]), "edges": len(out["edges"]),
            "grants": len(out["grants"]), "attached": sum(1 for g in out["grants"] if g.get("attached_to")), "by_component": by}
