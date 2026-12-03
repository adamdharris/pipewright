"""The lineage view and the Files tab of MAP's page, with no HTML.

It finds the paths of the lineage view and names them for business readers, and reads the
proposal files and the dbt project of the Files tab. map_page.py joins its results with the run
into the page data. pipewright/targetview.py owns the target view; pipewright/layout.py places both views
in the three Map layouts.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from .core import repo_paths
from .targetview import DBT_PATHS, dbt_base, dbt_project


def paths(nodes: list[dict], edges: list[dict]) -> list[dict]:
    """The longest observed-or-better path from a node with no input to each sink of the serve or consume layer."""
    ids = {n["id"]: n for n in nodes}
    out = defaultdict(list)
    for e in edges:
        if e["kind"] in ("reads", "writes", "lands_in"):
            out[e["from"]].append(e["to"])
    has_in = {e["to"] for e in edges if e["kind"] in ("reads", "writes", "lands_in")}
    roots = [i for i in ids if i not in has_in and out.get(i)]
    best: dict[str, list[str]] = {}

    def longest(n, seen):
        if n in best:
            return best[n]
        tails = [longest(m, seen | {n}) for m in out.get(n, []) if m not in seen]
        best[n] = [n] + (max(tails, key=len) if tails else [])
        return best[n]
    res = []
    sinks = [i for i, n in ids.items() if n["layer"] in ("serve", "consume") and not out.get(i)]
    for s in sinks:
        cand = []
        for r in roots:
            p = longest(r, frozenset())
            if s in p:
                cand.append(p[: p.index(s) + 1])
        if not cand:   # the sink is not on a longest path: walk back from it
            back = defaultdict(list)
            for a, bs in out.items():
                for b in bs:
                    back[b].append(a)
            p, cur = [s], s
            while back.get(cur) and len(p) < 40:
                cur = sorted(back[cur])[0]
                if cur in p:
                    break
                p.insert(0, cur)
            cand = [p]
        p = max(cand, key=len)
        if len(p) >= 2:
            res.append(p)
    return res


def plain_name(n: dict, comps: dict[str, dict]) -> str:
    """A business name: the label of the target component that replaces the node, else a name from its type."""
    labelled = [comps[t] for t in n.get("moves", []) if comps.get(t, {}).get("label")]
    same = [c for c in labelled if c["layer"] == n["layer"]]
    if same or labelled:
        return (same or labelled)[0]["label"]
    repo = (n.get("code") or [{}])[0].get("repo")
    return {"external_location": f"files in {n['name'].rstrip('/').split('/')[-1]}", "code_file": f"code in {repo}",
            "procedure": f"{n['name']} procedure"}.get(n["type"], n["name"])


def the(x: str) -> str:
    return x if x.lower().startswith(("the ", "code in ", "files in ")) else "the " + x


def and_list(xs: list[str]) -> str:
    xs = list(dict.fromkeys(xs))
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def describe(steps: list[str], ids: dict, comps: dict) -> str:
    """One short sentence for each layer that the path passes, in STE."""
    out = []
    for layer in dict.fromkeys(ids[i]["layer"] for i in steps):
        ns = [ids[i] for i in steps if ids[i]["layer"] == layer]
        kinds = {n.get("op_kind") for n in ns if n["type"] == "operation"}
        schemas = and_list([n["fq"].split(".")[1] for n in ns if n.get("fq") and n["fq"].count(".") >= 2 and n["type"] != "stage"] or ["-"])
        types = {n["type"] for n in ns}
        if layer == "ingestion" and "stage" in types:
            out.append("A stage reads the files.")
        elif layer == "raw":
            out.append(f"A load writes the raw tables in {schemas}." if "load" in kinds else f"The raw tables are in {schemas}.")
        elif layer == "transform":
            out.append(f"dbt builds the models in {schemas}." if "dbt_build" in kinds else f"Code builds the tables in {schemas}.")
        elif layer == "serve":
            sysn = [n for n in ns if n["type"] == "external_system"]
            if sysn:
                out.append(f"A build loads {the(plain_name(sysn[0], comps))}.")
            elif "view" in types:
                out.append(f"Views in {schemas} read the models.")
        elif layer == "consume":
            for n in ns:
                if n["type"] == "procedure":
                    out.append(f"The {n['name']} procedure reads the views.")
                elif n["type"] == "code_file":
                    out.append(f"{plain_name(n, {}).capitalize()} uses the result.")
    return " ".join(dict.fromkeys(out))


def name_paths(raw: list[list[str]], nodes: list[dict], tnodes: list[dict], named: list[dict]) -> list[dict]:
    """Merge the paths that end at the same place, and give each a name and a description for business readers."""
    ids = {n["id"]: n for n in nodes}
    comps = {t["id"]: t for t in tnodes}
    groups: dict[str, list[list[str]]] = defaultdict(list)
    for p in raw:
        groups[plain_name(ids[p[-1]], comps)].append(p)
    out = []
    for end_name, ps in groups.items():
        main = max(ps, key=len)
        end = ids[main[-1]]
        entry = next((x for x in named if x["ends_at"] in end.get("moves", [])), None)
        name = entry["name"] if entry else f"From {the(plain_name(ids[main[0]], comps))} to {the(end_name)}"
        ends = list(dict.fromkeys(p[-1] for p in ps))
        out.append({"name": name, "why": (entry or {}).get("why"), "named_in_target": bool(entry),
                    "description": describe(main, ids, comps), "steps": main, "ends": ends,
                    "nodes": list(dict.fromkeys(i for p in ps for i in p)),
                    "label": f"{name} ({len(ends)} ends, up to {max(len(p) for p in ps)} steps)" if len(ends) > 1 else f"{name} ({len(main)} steps)"})
    return sorted(out, key=lambda r: -len(r["nodes"]))


def profile_rows(evidence) -> dict:
    """Exact row counts from the data profile (profile_db.py), if it ran. A sampled count is not exact, so it is left out."""
    return {e["subject"].upper(): e["attrs"].get("rows") for e in evidence
            if e.get("kind") == "profile_table" and not (e.get("attrs") or {}).get("sampled")}


def table_schemas(evidence) -> dict:
    """The basic schema of each table and view, from the database evidence. It stays out of model.json."""
    out = {}
    for e in evidence:
        if e.get("kind") in ("db_table", "db_view", "db_dynamic_table") and e.get("relevant"):
            a = e.get("attrs") or {}
            out[e["subject"].upper()] = {"columns": a.get("columns") or [], "details": a.get("column_details") or {},
                                         "table_type": a.get("table_type"), "transient": str(a.get("is_transient") or "").upper() == "YES",
                                         "retention_days": a.get("retention_time"), "clustering_key": a.get("clustering_key"),
                                         "comment": a.get("comment")}
    return out


MAX_FILE = 200_000   # characters of one file in the page


def proposal_files(scope: dict, refs: list[str]) -> dict:
    """The files that target components name, as "<folder>:<path>", for the file tabs of the map.

    The folder is a repository of SCOPE.yml (current or target), or a folder under one of its search_roots.
    A path that leaves its folder (for example with "..") is not read. A file that is not found is marked missing.
    """
    repos = repo_paths(scope)
    search = [Path(x) for x in (scope or {}).get("search_roots") or []]
    out = {}
    for ref in dict.fromkeys(refs):
        folder, _, rel = ref.partition(":")
        entry = {"ref": ref, "name": Path(rel).name, "folder": folder, "dir": Path(rel).parent.as_posix()}
        bases = [repos[folder]] if folder in repos else [b / folder for b in search]
        f = next((b / rel for b in bases if (b / rel).is_file() and (b / rel).resolve().is_relative_to(b.resolve())), None)
        if not folder or not rel or f is None:
            out[ref] = {**entry, "missing": True}
            continue
        text = f.read_text(encoding="utf-8", errors="replace")
        out[ref] = {**entry, "text": text[:MAX_FILE], "truncated": len(text) > MAX_FILE, "lines": text.count("\n") + (not text.endswith("\n"))}
    return out


# The dbt project of the Files tab: what dbt reads. The resource paths come from dbt_project.yml, with the dbt defaults (DBT_PATHS).
DBT_TOP = ["dbt_project.yml", "packages.yml", "dependencies.yml", "selectors.yml", "profiles.yml.example"]
DBT_EXT = {".sql", ".yml", ".yaml", ".csv", ".py", ".md", ".jinja"}
DBT_SKIP = {"target", "dbt_packages", "logs", "__pycache__"}   # build output, installed packages and logs
MAX_DBT_FILES = 500   # files of one dbt project in the page


def dbt_project_files(scope: dict, refs: list[str]) -> tuple[list[str], list[str]]:
    """The dbt project of each folder that has a proposal file and a dbt_project.yml at its top.

    Returns (files, dirs), each as "<folder>:<path>": the files that dbt reads (the top files and the files
    under the resource paths), and every folder under the resource paths, so that an empty layer folder shows.
    The page reads the files with proposal_files(), so the same path checks apply. A folder is a current or a
    target repository of SCOPE.yml (repo_paths), or a folder under a search root.
    """
    files, dirs = [], []
    for folder in dict.fromkeys(r.partition(":")[0] for r in refs):
        base = dbt_base(scope, folder)
        if base is None:
            continue
        project = dbt_project(base)
        roots = [p for key, default in DBT_PATHS.items() for p in (project.get(key) or default) if isinstance(p, str)]
        found = [n for n in DBT_TOP if (base / n).is_file()]
        for root in dict.fromkeys(roots):
            top = (base / root).resolve()
            if not top.is_dir() or not top.is_relative_to(base.resolve()):
                continue
            for p in sorted(top.rglob("*")):
                rel = p.relative_to(base.resolve()).as_posix()
                if any(part in DBT_SKIP or part.startswith(".") for part in Path(rel).parts):
                    continue
                if p.is_dir():
                    dirs.append(f"{folder}:{rel}")
                elif p.suffix.lower() in DBT_EXT:
                    found.append(rel)
            dirs.append(f"{folder}:{Path(root).as_posix()}")
        files += [f"{folder}:{rel}" for rel in found[:MAX_DBT_FILES]]
    return files, list(dict.fromkeys(dirs))


def trace_paths(found: list[dict], nodes: list[dict], home: str | None = None) -> list[dict]:
    """The traces of the run (pipewright/trace.py) as paths of the map: each route in the order of the layout."""
    pos = {n["id"]: (n["x"], n["y"]) for n in nodes}
    res = []
    for t in found:
        def order(ids):
            return sorted(ids, key=lambda i: pos[i])
        runs = t["runs"]
        res.append({"label": f"Trace: {t['name']} ({runs[-1].get('result') if runs else 'not run'})", "name": f"Trace: {t['name']}",
                    "nodes": order(t["route"]),
                    "trace": {**{k: v for k, v in t.items() if k not in ("name", "route")},
                              "groups": {g: order(ids) for g, ids in t["groups"].items()}, "home": home}})
    return res
