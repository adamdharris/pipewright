#!/usr/bin/env python3
"""ASSESS: run the relational checks in checks/catalogue.yml against the current-state model.

usage: run_checks.py <system> [--workspace <dir>]

Reads   model.json, coverage.json, evidence/*.jsonl
Writes  checks.json   one result for each check: fired, pass or not_applicable

A result lists the entities it is about and the evidence that supports it.
A check reads the model. It may read an evidence record that a model relation cites
(for example DDL columns). The access, secret and convention checks also read code evidence
directly: a convention applies to all the code of a repository, not only to the relevant records.
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import packs  # noqa: E402
from pipewright.core import PLUGIN_ROOT, grant_entity, read_evidence, workspace_from_args  # noqa: E402
from pipewright.roles import WRITE_PRIVILEGES  # noqa: E402
from pipewright.sources import LABEL  # noqa: E402
from pipewright.run import Run  # noqa: E402


DATA = {"table", "view", "dynamic_table", "stream"}
PRODUCING = {"writes", "defines"}


class Ctx:
    def __init__(self, model: dict, evidence: list[dict], pipeline_roles: dict | None = None):
        self.E = {e["id"]: e for e in model["entities"]}
        self.R = model["relations"]
        self.context = model.get("context") or {}     # the connection: account, role
        # the other roles of the pipeline that SCOPE.yml names, for example a loader role: {role: why}
        self.pipeline_roles = {k.upper(): v for k, v in (pipeline_roles or {}).items()}
        self.ev = {e["id"]: e for e in evidence}
        # the sources that the probe of the run could not read; an offline replay records no probe
        self.unreadable = defaultdict(list)
        for e in evidence:
            a = e.get("attrs") or {}
            if e["kind"] == "db_source" and not a.get("readable"):
                self.unreadable[a.get("source")].append(e["id"])
        self.inn, self.out = defaultdict(list), defaultdict(list)
        for r in self.R:
            self.out[r["from"]].append(r)
            self.inn[r["to"]].append(r)

    def searched(self, what: str) -> list[dict]:
        return [e for e in self.ev.values() if e["kind"] == "searched_none" and (e.get("attrs") or {}).get("what") == what]

    def op_kind(self, eid: str) -> str | None:
        return self.E.get(eid, {}).get("attrs", {}).get("op_kind")

    def repo_of(self, eid: str) -> str | None:
        e = self.E.get(eid, {})
        if e.get("type") in ("code_file", "dbt_model", "application"):
            return e["attrs"].get("repo")
        for r in self.inn[eid]:
            if r["type"] == "implements":
                return self.repo_of(r["from"])
        return None


def not_readable(c: Ctx, requires: list[str]):
    """The result of a check that cannot run, because the role could not read a source that it needs."""
    missing = [s for s in requires if s in c.unreadable]
    if not missing:
        return None
    return result("not_applicable", evidence=[x for s in missing for x in c.unreadable[s]],
                  detail=f"the role could not read: {', '.join(LABEL[s] for s in missing)}", unreadable=missing)


def result(status, subjects=None, evidence=None, detail="", **extra):
    return {"status": status, "subjects": sorted(set(subjects or [])), "evidence": sorted(set(evidence or [])), "detail": detail, **extra}


# ------------------------------------------------------------------ checks

def declared_not_in_database(c: Ctx):
    subs, evs, items = [], [], []
    for e in c.E.values():
        if e["status"] != "not_in_database":
            continue
        prod = [r for r in c.inn[e["id"]] if r["type"] in PRODUCING | {"reads"}]
        if not prod:
            continue
        subs.append(e["id"])
        for r in prod:
            evs += r["evidence"]
            items.append({"object": e["attrs"].get("fq") or e["name"], "by": r["from"], "relation": r["type"]})
    return result("fired" if subs else "pass", subs, evs, f"{len(subs)} objects named by code are not in the scanned databases", items=items)


def object_without_producer(c: Ctx):
    """A producer counts only if it is code or defined in the database. A write found only in
    the query history is not a producer in the code: it is reported, and the check still fires."""
    subs, evs, hist = [], [], 0
    for e in c.E.values():
        if e["type"] not in DATA or e["status"] != "exists":
            continue
        prods = [r for r in c.inn[e["id"]] if r["type"] in PRODUCING]
        if any(c.E[r["from"]]["attrs"].get("op_kind") != "database_write" for r in prods):
            continue
        subs.append(e["id"])
        evs += e["evidence"]
        if prods:
            hist += 1
            evs += [x for r in prods for x in r["evidence"]]
    return result("fired" if subs else "pass", subs, evs,
                  f"{len(subs)} data objects have no load, build or definition in the scanned code; "
                  f"the query history shows the writer of {hist} of them")


def column_parity(c: Ctx):
    rows, subs, evs, mism = [], [], [], 0
    for r in c.R:
        if r["type"] != "defines" or c.E.get(r["to"], {}).get("type") != "table":
            continue
        dbcols = c.E[r["to"]]["attrs"].get("columns") or []
        for eid in r["evidence"]:
            cols = (c.ev.get(eid, {}).get("attrs") or {}).get("columns")
            if not cols or not dbcols:
                continue
            same = set(cols) == set(dbcols)
            rows.append({"object": c.E[r["to"]]["attrs"].get("fq"), "code": r["from"], "match": same,
                         "only_in_code": sorted(set(cols) - set(dbcols))[:10], "only_in_database": sorted(set(dbcols) - set(cols))[:10]})
            subs.append(r["to"])
            evs += [eid] + c.E[r["to"]]["evidence"]
            mism += 0 if same else 1
    if not rows:
        return result("not_applicable", detail="no table definition in code has a column list")
    status = "fired" if mism else "pass"
    return result(status, subs, evs, f"{len(rows) - mism} of {len(rows)} code definitions match the database columns", items=rows)


def transform_sources_not_loaded_by_pipeline(c: Ctx):
    items, subs, evs = [], [], []
    for p in [e for e in c.E.values() if e["type"] == "dbt_project"]:
        repo = p["attrs"].get("repo")
        sources = [r for r in c.out[p["id"]] if r["type"] == "declares_source"]
        own_loads = [o for o in c.E if c.op_kind(o) == "load" and c.repo_of(o) == repo]
        own_targets = {r["to"] for o in own_loads for r in c.out[o] if r["type"] == "writes"}
        for s in sources:
            obj = s["to"]
            producers = [r["from"] for r in c.inn[obj] if r["type"] == "writes" and c.op_kind(r["from"]) == "load"]
            prod_repos = sorted({c.repo_of(x) for x in producers} - {None})
            if obj in own_targets:
                continue
            items.append({"source": c.E[obj]["attrs"].get("fq"), "loaded_by_repos": prod_repos or ["none found"],
                          "project_load_targets": sorted(c.E[t]["attrs"].get("fq") or c.E[t]["name"] for t in own_targets)[:10]})
            subs += [obj, p["id"]]
            evs += s["evidence"] + [e for x in producers for r in c.inn[obj] if r["from"] == x for e in r["evidence"]]
    if not items:
        return result("pass", detail="each transformation source is loaded by the same code base")
    return result("fired", subs, evs, f"{len(items)} sources of the transformation code are not loaded by it", items=items)


def stale_raw_layer(c: Ctx, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    raw = [e for e in c.E.values() if (e.get("layer") or {}).get("value") == "raw" and e["status"] == "exists"]
    if not raw:
        return result("not_applicable", detail="no raw-layer objects")
    no_hist = [e for e in c.ev.values() if e["kind"] == "db_load_history_none"]
    loaded = [e for e in raw if e["attrs"].get("last_load")]
    landing = []
    for st in [e for e in c.E.values() if e["type"] == "stage" and e["in_pipeline"]]:
        l = st["attrs"].get("landing") or {}
        if l.get("newest"):
            landing.append({"stage": st["attrs"].get("fq"), "files": l.get("files"), "newest_file": l.get("newest")})
    altered = sorted(str(e["attrs"].get("last_altered")) for e in raw if e["attrs"].get("last_altered"))
    fired = bool(no_hist) and not loaded
    return result("fired" if fired else "pass", [e["id"] for e in raw], [x["id"] for x in no_hist] + [ev for e in raw for ev in e["evidence"]],
                  f"no COPY loads in the load-history window into {len(raw)} raw objects" if fired else f"{len(loaded)} raw objects loaded recently",
                  landing=landing, raw_last_altered_latest=altered[-1] if altered else None)


def no_orchestration(c: Ctx):
    ops = [e for e in c.E.values() if e["type"] == "operation" and e["attrs"].get("op_kind") in ("load", "dbt_build")]
    if not ops:
        return result("not_applicable", detail="no load or build operations")
    # only a run of a load or build counts: a schedule that runs a file export does not run the pipeline
    runners = [r for r in c.R if r["type"] == "runs" and r["to"] in {o["id"] for o in ops}]
    tasks = [e for e in c.E.values() if e["type"] in ("task", "pipe")]
    absent = c.searched("orchestration") + c.searched("tasks") + c.searched("pipes")
    if runners or tasks:
        return result("pass", detail=f"{len(runners)} run relations, {len(tasks)} tasks or pipes")
    return result("fired", [e["id"] for e in ops], [x["id"] for x in absent],
                  f"{len(ops)} load and build operations, and no task, pipe, CI workflow or scheduler runs them",
                  searched=[x["subject"] for x in absent])


def no_data_quality_controls(c: Ctx):
    projects = [e for e in c.E.values() if e["type"] == "dbt_project"]
    if not projects:
        return result("not_applicable", detail="no transformation project")
    tests, fresh = c.searched("dbt tests"), c.searched("dbt source freshness")
    if not tests and not fresh:
        return result("pass", detail="tests or freshness checks found")
    return result("fired", [p["id"] for p in projects], [x["id"] for x in tests + fresh],
                  "; ".join(x["excerpt"] for x in tests + fresh))


def single_environment(c: Ctx):
    envs = [e for e in c.E.values() if e["type"] == "environment"]
    targets = {r["to"] for e in envs for r in c.out[e["id"]] if r["type"] == "targets"}
    if len(targets) < 2:
        return result("not_applicable", detail="fewer than two target databases")
    data = [e for e in c.E.values() if e["type"] in DATA and e["in_pipeline"] and e["status"] == "exists"]
    present = defaultdict(int)
    for e in data:
        present[f"db:{e['attrs'].get('database')}"] += 1
    missing = sorted(t for t in targets if present.get(t, 0) == 0)
    if not missing:
        return result("pass", detail="pipeline objects exist in every target database")
    return result("fired", missing + [e["id"] for e in envs], [ev for e in envs for ev in e["evidence"]],
                  f"pipeline objects exist in {sorted(k for k in present)}; none in {missing}",
                  objects_by_database=dict(present))


def consumers_outside_scope(c: Ctx):
    items, subs, evs = [], [], []
    for r in c.R:
        src = c.E.get(r["from"], {})
        if src.get("attrs", {}).get("outside_scope") and r["type"] in ("reads", "defines"):
            items.append({"repo": src["attrs"].get("repo"), "file": src["attrs"].get("path"), "relation": r["type"], "object": r["to"]})
            subs += [r["from"], r["to"]]
            evs += r["evidence"]
    if not items:
        return result("pass", detail="no code outside the scope uses pipeline objects")
    repos = sorted({i["repo"] for i in items})
    return result("fired", subs, evs, f"{len(items)} uses from {len(repos)} repositories outside the scope: {', '.join(repos)}", items=items)


def non_incremental_operations(c: Ctx):
    items, subs, evs = [], [], []
    for e in c.E.values():
        if e["type"] != "operation":
            continue
        mode = str(e["attrs"].get("mode") or "")
        if mode.startswith("replace"):
            items.append({"operation": e["id"], "kind": e["attrs"].get("op_kind"), "how": mode})
            subs.append(e["id"])
            evs += e["evidence"]
        for r in c.out[e["id"]]:
            if r["type"] == "writes" and r["attrs"].get("full_reload"):
                items.append({"operation": e["id"], "kind": "publish", "how": "all target data deleted before write"})
                subs.append(e["id"])
                evs += r["evidence"]
    if not items:
        return result("pass", detail="no operation replaces all of its target")
    return result("fired", subs, evs, f"{len(items)} operations replace all of their target on each run", items=items)


def unread_objects(c: Ctx):
    access = [e for e in c.ev.values() if e["kind"] == "db_access_summary"]
    if not access:
        return result("not_applicable", detail="no access history available")
    scoped = {e["name"] for e in c.E.values() if e["type"] == "schema" and e["evidence"]}
    cands = [e for e in c.E.values() if e["type"] in DATA and e["status"] == "exists"
             and f"{e['attrs'].get('database')}.{e['attrs'].get('schema')}" in scoped and not e["attrs"].get("reads_90d")]
    if not cands:
        return result("pass", detail="every object in the scoped schemas was read")
    return result("fired", [e["id"] for e in cands], [ev for e in cands for ev in e["evidence"]],
                  f"{len(cands)} objects in the scoped schemas have no reads in the 90-day access history")


# ------------------------------------------------------------------ access and secrets

# object types a GRANT can name before the object, longest first; a name with no type is a table
GRANT_TYPES = ("external table", "dynamic table", "materialized view", "file format", "network rule", "database", "schema", "table",
               "view", "stage", "integration", "procedure", "function", "warehouse", "sequence", "task", "stream", "pipe", "agent",
               "streamlit", "secret", "role", "account")


def grant_target(on: str, c: Ctx) -> tuple[str | None, str]:
    """The model entity that a code GRANT names, and the reason when it cannot be compared."""
    low = on.strip().lower()
    if low.startswith(("all ", "future ")):
        return None, "all or future grants"
    typ = next((t for t in GRANT_TYPES if low.startswith(t + " ")), "")
    tid = grant_entity(typ, on.strip()[len(typ):].strip(), c.E)
    return (tid, "") if tid else (None, f"{typ or 'object'} not in the database model")


def grants_in_code_vs_database(c: Ctx):
    """A code grant is compared only where the scan read the grants: all grants of a role that it
    read with SHOW GRANTS TO ROLE, or the grants on a schema that it read with SHOW GRANTS ON SCHEMA."""
    granted = {(r["from"], (r.get("attrs") or {}).get("privilege", "").upper(), r["to"]) for r in c.R if r["type"] == "granted"}
    roles_read = {e["id"] for e in c.E.values() if e["type"] == "role"
                  and any(c.ev.get(x, {}).get("kind") == "db_role" for x in e["evidence"])}
    schemas_read = {r["to"] for r in c.R if r["type"] == "granted" and r["to"].startswith("schema:")
                    and any(c.ev.get(x, {}).get("kind") == "db_grant" for x in r["evidence"])}
    missing, matched, skipped, evs, subs = [], 0, defaultdict(int), [], []
    for e in c.ev.values():
        if e["kind"] != "grant" or not e.get("relevant"):
            continue
        a = e.get("attrs") or {}
        tid, why = grant_target(a.get("on", ""), c)
        role = f"role:{e['subject'].upper()}"
        if tid and not (role in roles_read or tid in schemas_read):
            why = "grants of the role or the object not read"
        if not tid or why:
            skipped[why] += 1
            continue
        for p in (x.strip().upper() for x in a.get("privileges", "").split(",") if x.strip()):
            if p in ("ALL", "ALL PRIVILEGES"):
                skipped["all privileges"] += 1
            elif (role, p, tid) in granted:
                matched += 1
            else:
                missing.append({"role": role[5:], "privilege": p, "object": c.E[tid]["name"], "at": e["location"]})
                evs.append(e["id"])
                subs += [role, tid]
    if not missing and not matched:
        return result("not_applicable", detail="no code grant could be compared with the database: "
                                               + (", ".join(f"{k} {n}" for k, n in sorted(skipped.items())) or "no grants in code"))
    detail = (f"privileges granted in code but not in the database: {len(missing)}; matching: {matched}; "
              f"not compared: {', '.join(f'{k} {n}' for k, n in sorted(skipped.items())) or 'none'}")
    return result("fired" if missing else "pass", subs, evs, detail, items=missing)


def write_access_outside_pipeline_roles(c: Ctx):
    """The pipeline roles are the connection role, the roles of the dbt profiles and deployment targets, and the
    roles that SCOPE.yml names in databases[].pipeline_roles, for example the loader role of a raw database.
    The scan reads object grants only for the pipeline roles, so another role shows here only on a schema."""
    own = {r.upper() for r in [c.context.get("role")]
           + [e["attrs"].get("role") for e in c.E.values() if e["type"] in ("environment", "deployment_target")] if r}
    own |= set(c.pipeline_roles)
    if not own:
        return result("not_applicable", detail="no pipeline role is known: no connection role, dbt profile, deployment target "
                                               "or pipeline_roles in SCOPE.yml")
    rows, subs, evs = [], [], []
    for r in c.R:
        p = ((r.get("attrs") or {}).get("privilege") or "").upper()
        if r["type"] != "granted" or not p.startswith(WRITE_PRIVILEGES) or r["from"][5:] in own:
            continue
        rows.append({"role": r["from"][5:], "privilege": p, "object": c.E[r["to"]]["name"], "type": c.E[r["to"]]["type"]})
        subs += [r["from"], r["to"]]
        evs += r["evidence"]
    named = {"named_in_scope": c.pipeline_roles} if c.pipeline_roles else {}
    if not rows:
        return result("pass", detail=f"only the pipeline roles ({', '.join(sorted(own))}) own or can change the objects in scope", **named)
    return result("fired", subs, evs, f"ownership or write grants to roles outside the pipeline roles ({', '.join(sorted(own))}): "
                                      f"{len(rows)}, to {', '.join(sorted({x['role'] for x in rows}))}", items=rows, **named)


def scope_pipeline_roles(scope: dict) -> dict:
    """databases[].pipeline_roles of SCOPE.yml: a role name, or {role, why}. The result is {ROLE: why}."""
    out = {}
    for d in scope.get("databases") or []:
        for r in d.get("pipeline_roles") or []:
            role, why = (r.get("role"), r.get("why")) if isinstance(r, dict) else (r, None)
            if role:
                out[str(role).upper()] = why or "named in SCOPE.yml"
    return out


def secret_file_in_git(c: Ctx):
    """Values are never read. A secret-type file that git does not track is reported only as a count."""
    files = [e for e in c.ev.values() if e["kind"] == "secret_file" and e.get("relevant")]
    tracked = [e for e in files if (e.get("attrs") or {}).get("tracked")]
    if not tracked:
        return result("pass", detail=f"git tracks no secret-type file; untracked secret-type files in the working copies: {len(files)}"
                      if files else "no secret-type file in the scanned repositories")
    items = [{"repository": e["location"].split(":", 1)[0], "path": e["subject"], "keys": len(e["attrs"].get("key_names") or [])} for e in tracked]
    subs = [f"repo:{x['repository']}" for x in items if f"repo:{x['repository']}" in c.E]
    return result("fired", subs, [e["id"] for e in tracked],
                  f"secret-type files that git tracks: {len(tracked)} ({', '.join(x['repository'] + ':' + x['path'] for x in items)})", items=items)


def external_structure_vs_raw(c: Ctx):
    """Compare a structure defined for another system (for example the source) with the raw table of the same name."""
    raw = {}
    for e in c.E.values():
        if (e.get("layer") or {}).get("value") == "raw" and e["type"] == "table" and e["status"] == "exists":
            raw.setdefault(e["name"].upper(), []).append(e)
    rows, subs, evs = [], [], []
    for r in c.R:
        x = c.E.get(r["to"], {})
        if r["type"] != "defines" or x.get("type") != "external_structure":
            continue
        for eid in r["evidence"]:
            cols = set((c.ev.get(eid, {}).get("attrs") or {}).get("columns") or [])
            for t in raw.get(x["name"].upper(), []):
                tcols = set(t["attrs"].get("columns") or [])
                if not cols or not tcols:
                    continue
                # Columns that the load itself adds (INCLUDE_METADATA) are not a difference from the source.
                load_cols = set()
                for w in c.inn[t["id"]]:
                    if w["type"] == "writes" and c.op_kind(w["from"]) == "load":
                        meta = ((c.E[w["from"]]["attrs"].get("options") or {}).get("include_metadata") or "")
                        load_cols |= {n.upper() for n in re.findall(r"(\w+)\s*=\s*METADATA\$", meta, re.I)}
                rows.append({"structure": x["attrs"].get("fq"), "defined_in": c.E[r["from"]]["attrs"].get("path"), "raw": t["attrs"].get("fq"),
                             "common": len(cols & tcols), "added_by_load": sorted(tcols & load_cols),
                             "only_in_structure": sorted(cols - tcols)[:10], "only_in_raw": sorted(tcols - cols - load_cols)[:10]})
                subs += [x["id"], t["id"]]
                evs += [eid] + t["evidence"]
    if not rows:
        return result("not_applicable", detail="no external structure has a raw table of the same name")
    differ = [x for x in rows if x["only_in_structure"] or x["only_in_raw"]]
    return result("fired" if differ else "pass", subs, evs,
                  f"{len(rows)} structure-to-raw pairs; {len(differ)} differ in columns", items=rows)


# ------------------------------------------------------------------ platform conventions (platform decision papers)
# These checks test the code against a team convention, so they read all the code evidence of the current
# branch of each scanned repository, not only the records that a seed keyword marks as relevant.

def at(e: dict) -> tuple[str, str, int]:
    """The repository, path and line of an evidence location "repo:path:line"."""
    repo, rest = e["location"].split(":", 1)
    path, _, line = rest.rpartition(":")
    return repo, path, int(line) if line.isdigit() else 0


def code_ev(c: Ctx, kind: str) -> list[dict]:
    """The code evidence of one kind, on the current branch of each repository (not a branch scan)."""
    return [e for e in c.ev.values() if e["kind"] == kind and e.get("source") != "db" and "@" not in e["location"].split(":", 1)[0]
            and not (e.get("attrs") or {}).get("outside_scope")]


def macro_loads(c: Ctx) -> dict:
    """{(repo, macro): [COPY INTO evidence]}: the loads in the body of each dbt macro."""
    defs = defaultdict(list)
    for e in code_ev(c, "dbt_macro_def"):
        repo, path, line = at(e)
        defs[(repo, path)].append((line, e["subject"]))
    out = defaultdict(list)
    for e in code_ev(c, "copy_into"):
        repo, path, line = at(e)
        owner = [name for ln, name in sorted(defs.get((repo, path), [])) if ln <= line]
        if owner:
            out[(repo, owner[-1])].append(e)
    return out


def load_in_model_hook(c: Ctx):
    """A hook runs only when its model runs, and a misspelt hook key runs nothing. A load is an operation, not a model."""
    hooks = [e for e in code_ev(c, "dbt_hook") if (e.get("attrs") or {}).get("file_kind") == "dbt_model_sql"]
    if not hooks and not any(e["type"] == "dbt_project" for e in c.E.values()):
        return result("not_applicable", detail="no transformation project")
    loads = macro_loads(c)
    items, subs, evs = [], [], []
    for h in hooks:
        a, (repo, path, _) = h["attrs"], at(h)
        found = [(m, x) for m in a.get("macros") or [] for x in loads.get((repo, m), [])]
        if not found and "copy into" not in (a.get("value") or "").lower():
            continue
        for m, x in found or [(None, None)]:
            items.append({"model": f"{repo}:{path}", "key": a["key"], "runs": a["runs"], "macro": m,
                          "load": x["subject"] if x else "COPY INTO in the hook", "load_at": x["location"] if x else h["location"]})
            evs += [h["id"]] + ([x["id"]] if x else [])
            subs += [s for s in (f"file:{repo}:{path}", f"op:load:{x['id']}" if x else None) if s in c.E]
    if not items:
        return result("pass", detail=f"no model hook runs a load; model hooks: {len(hooks)}")
    dead = sorted({i["model"] for i in items if not i["runs"]})
    return result("fired", subs, evs, f"{len(items)} loads run in model hooks, in {len({i['model'] for i in items})} models"
                  + (f"; the hook key is misspelt, so the load never runs, in: {', '.join(dead)}" if dead else ""), items=items)


def source_model_select_star(c: Ctx):
    """A source model is a dbt model (a file under models/, not a test) that reads a source() directly.
    The convention: list the columns."""
    models = defaultdict(list)
    for e in code_ev(c, "dbt_source"):
        if (e.get("attrs") or {}).get("file_kind") == "dbt_model_sql" and re.search(r"(^|/)models/", at(e)[1]):
            models[at(e)[:2]].append(e)
    if not models:
        return result("not_applicable", detail="no dbt model reads a source()")
    stars = defaultdict(list)
    for e in code_ev(c, "select_star"):
        if at(e)[:2] in models:
            stars[at(e)[:2]].append(e)
    items = [{"model": f"{repo}:{path}", "select_star": len(xs), "from": sorted({str((x.get("attrs") or {}).get("from")) for x in xs}),
              "from_source": any("source(" in str((x.get("attrs") or {}).get("from")) for x in xs)}
             for (repo, path), xs in sorted(stars.items())]
    if not items:
        return result("pass", detail=f"no source model uses SELECT *; source models: {len(models)}")
    subs = [f"file:{r}:{p}" for r, p in stars if f"file:{r}:{p}" in c.E]
    return result("fired", subs, [x["id"] for xs in stars.values() for x in xs],
                  f"{len(items)} of {len(models)} source models use SELECT *; "
                  f"{sum(i['from_source'] for i in items)} of them select straight from source()", items=items)


# an IAM action that can add, change or delete an object: a load needs none of them
S3_CHANGE = re.compile(r"(?i)^(\*|s3:\*|s3:put\w*\*?|s3:delete\w*\*?|s3:\*object\w*)$")


def landing_integration_writable(c: Ctx):
    """The landing location must be read-only for the loader. Snowflake metadata names the IAM role of a storage
    integration, but not what the role can do. The check reads the Terraform policies that the scanned code attaches
    to a role of the same name. It does not read IAM in AWS, so a role or a policy that the code does not show is a gap."""
    landing = {r["to"] for r in c.R if r["type"] == "reads" and c.op_kind(r["from"]) == "load" and c.E.get(r["to"], {}).get("type") == "stage"}
    if not landing:
        return result("not_applicable", detail="no load reads a stage")
    items, gaps, subs, evs, checked = [], [], [], [], 0
    by_int = defaultdict(list)
    for s in sorted(landing):
        ints = [r["to"] for r in c.out[s] if r["type"] == "uses" and c.E.get(r["to"], {}).get("type") == "integration"]
        for i in ints:
            by_int[i].append(s)
        if not ints:
            gaps.append({"stage": c.E[s]["attrs"].get("fq") or c.E[s]["name"], "gap": "the model shows no storage integration for this stage"})
    for i, stages in sorted(by_int.items()):
        ia = c.E[i]["attrs"]
        names = sorted(c.E[s]["attrs"].get("fq") or c.E[s]["name"] for s in stages)
        roles = [r for r in c.inn[i] if r["type"] == "trusts"]
        if not roles:
            gaps.append({"integration": c.E[i]["name"], "stages": names, "aws_role": ia.get("storage_aws_role_arn"),
                         "gap": "no scanned Terraform defines the IAM role of the integration; its policy was not read"})
            continue
        for r in roles:
            role = c.E[r["from"]]
            pols = role["attrs"].get("policies") or []
            if not pols:
                gaps.append({"integration": c.E[i]["name"], "stages": names, "role_resource": role["name"],
                             "gap": "the repository of the role attaches no policy with actions to it"})
                continue
            checked += 1
            change = sorted({a for p in pols for a in p["actions"] if S3_CHANGE.match(a)})
            if change:
                items.append({"integration": c.E[i]["name"], "stages": names, "allowed_locations": ia.get("storage_allowed_locations"),
                              "aws_role": ia.get("storage_aws_role_arn"), "role_resource": f"{role['attrs'].get('repo')}:{role['attrs'].get('path')}",
                              "policies": [p["policy"] for p in pols], "write_or_delete": change, "confidence": r["confidence"],
                              "note": (r.get("attrs") or {}).get("note")})
                subs += [i, role["id"], *stages]
                evs += role["evidence"] + c.E[i]["evidence"]
    for o in [o for o in c.E if c.op_kind(o) == "load" and str((c.E[o]["attrs"].get("options") or {}).get("purge") or "").lower() == "true"]:
        items.append({"operation": o, "write_or_delete": ["PURGE = TRUE: the load deletes the landing files"], "confidence": "observed"})
        subs.append(o)
        evs += c.E[o]["evidence"]
    gap_text = f"; not shown by the evidence: {len(gaps)}" if gaps else ""
    if items:
        return result("fired", subs, evs, f"{len(items)} landing integrations or loads can write or delete landing files{gap_text}. "
                      "The policy is from Terraform in the scanned code, matched by role name; IAM in AWS was not read", items=items, gaps=gaps)
    if not checked:
        return result("not_applicable", detail=f"the evidence does not show what the landing integrations can do: {len(gaps)} gaps", gaps=gaps)
    return result("pass", detail=f"the Terraform policies of {checked} landing integration roles give no write or delete action{gap_text}", gaps=gaps)


# Terraform resource type to the object type of a DCM DEFINE, longest prefix first
TF_SNOWFLAKE_TYPES = (("snowflake_storage_integration", "storage integration"), ("snowflake_database_role", "database role"),
                      ("snowflake_account_role", "role"), ("snowflake_role", "role"), ("snowflake_database", "database"),
                      ("snowflake_schema", "schema"), ("snowflake_warehouse", "warehouse"), ("snowflake_stage", "stage"),
                      ("snowflake_file_format", "file format"), ("snowflake_network_rule", "network rule"), ("snowflake_secret", "secret"),
                      ("snowflake_dynamic_table", "dynamic table"), ("snowflake_table", "table"), ("snowflake_view", "view"),
                      ("snowflake_task", "task"), ("snowflake_procedure", "procedure"), ("snowflake_function", "function"),
                      ("snowflake_tag", "tag"), ("snowflake_pipe", "pipe"), ("snowflake_stream", "stream"))
TEMPLATE_RE = re.compile(r"\{\{.*?\}\}|\$\{.*?\}")


def name_pattern(name: str) -> re.Pattern:
    """A name with template parts ({{ x }} or ${x}) as a pattern: each template part can be any name text."""
    parts = TEMPLATE_RE.split(name.replace('"', "").upper())
    return re.compile(r"[\w$]*".join(re.escape(p) for p in parts) + r"\Z")


def two_tools_one_object(c: Ctx):
    """DCM objects are the DEFINE statements under the folder of a DCM manifest. Terraform objects are the snowflake_*
    resources with a name. A template part can stand for any text, so a match with a template is a possible match."""
    roots = {(at(e)[0], at(e)[1].rpartition("/")[0]) for e in code_ev(c, "dcm_target")}
    dcm = [e for e in code_ev(c, "ddl") if (e.get("attrs") or {}).get("verb") == "define"
           and any(at(e)[0] == r and (not d or at(e)[1].startswith(d + "/")) for r, d in roots)]
    tf = []
    for e in code_ev(c, "tf_resource"):
        a = e.get("attrs") or {}
        typ = next((t for p, t in TF_SNOWFLAKE_TYPES if a.get("type", "").startswith(p)), None)
        o = a.get("object") or {}
        if typ and o.get("name"):
            tf.append((typ, ".".join(o[k] for k in ("database", "schema", "name") if o.get(k)), e))
    if not dcm or not tf:
        return result("not_applicable", detail=f"DCM definitions: {len(dcm)}; Terraform resources for named Snowflake objects: {len(tf)}. "
                                               "The scanned repositories use one tool or neither")
    items, evs = [], []
    for d in dcm:
        dtyp, dname = d["attrs"]["object_type"], d["subject"].replace('"', "")
        for ttyp, tname, t in tf:
            tname = tname.replace('"', "")
            if dtyp != ttyp and {dtyp, ttyp} != {"storage integration", "integration"}:
                continue
            if name_pattern(dname).match(tname.upper()) or name_pattern(tname).match(dname.upper()):
                templated = bool(TEMPLATE_RE.search(dname) or TEMPLATE_RE.search(tname))
                items.append({"object_type": dtyp, "dcm": dname, "dcm_at": d["location"], "terraform": tname, "terraform_at": t["location"],
                              "match": "possible: a template part can give this name" if templated else "same name"})
                evs += [d["id"], t["id"]]
    if not items:
        return result("pass", detail=f"no object is in both tools: {len(dcm)} DCM definitions, {len(tf)} Terraform resources")
    return result("fired", [], evs, f"{len(items)} objects that DCM and Terraform both define "
                  f"({sum(i['match'] == 'same name' for i in items)} with the same name)", items=items)


LAYER_OTHER = ("stage", "function", "procedure")


def layer_schema_holds_other_objects(c: Ctx):
    """A schema where dbt builds models holds only models. The scan does not read Streamlit apps, so they are not counted."""
    built = {(c.E[r["to"]]["attrs"].get("database"), c.E[r["to"]]["attrs"].get("schema")) for r in c.R
             if r["type"] in PRODUCING and c.op_kind(r["from"]) == "dbt_build" and c.E.get(r["to"], {}).get("type") in DATA}
    built = {(d, s) for d, s in built if d and s}
    if not built:
        return result("not_applicable", detail="no object that the dbt build makes is in the scanned databases")
    dbs = {d for d, _ in built} | {r["to"][3:] for e in c.E.values() if e["type"] == "environment" for r in c.out[e["id"]] if r["type"] == "targets"}
    names = {s.upper() for _, s in built}
    other = defaultdict(list)
    for e in c.E.values():
        a = e["attrs"]
        if e["type"] in LAYER_OTHER and e["status"] == "exists" and a.get("database") in dbs and str(a.get("schema") or "").upper() in names:
            other[(a["database"], a["schema"])].append(e)
    if not other:
        return result("pass", detail=f"the model schemas ({', '.join(sorted(names))}) hold no stage, function or procedure", not_read=["Streamlit apps"])
    items = [{"schema": f"{d}.{s}", "models_built_here": (d, s) in built,
              **{t: sorted(e["name"] for e in xs if e["type"] == t) for t in LAYER_OTHER}} for (d, s), xs in sorted(other.items())]
    es = [e for xs in other.values() for e in xs]
    return result("fired", [f"schema:{i['schema']}" for i in items if f"schema:{i['schema']}" in c.E] + [e["id"] for e in es],
                  [x for e in es for x in e["evidence"]],
                  f"{len(items)} model schemas also hold stages, functions or procedures: {', '.join(i['schema'] for i in items)}. "
                  "Streamlit apps are not read", items=items, not_read=["Streamlit apps"])


FUNCTIONS = {f.__name__: f for f in (external_structure_vs_raw, declared_not_in_database, object_without_producer, column_parity, transform_sources_not_loaded_by_pipeline,
                                      stale_raw_layer, no_orchestration, no_data_quality_controls, single_environment,
                                      consumers_outside_scope, non_incremental_operations, unread_objects,
                                      grants_in_code_vs_database, write_access_outside_pipeline_roles, secret_file_in_git,
                                      load_in_model_hook, source_model_select_star, landing_integration_writable,
                                      two_tools_one_object, layer_schema_holds_other_objects)}


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    rn = Run(ws)
    rn.require("model.json")
    model = rn.read("model.json")
    scope = ws.scope()
    cat = packs.load("checks/catalogue.yml", scope, ws.root)["checks"]
    c = Ctx(model, read_evidence(ws), scope_pipeline_roles(scope))
    results = []
    for chk in cat:
        fn = FUNCTIONS.get(chk["function"])
        if not fn:
            results.append({"check": chk["id"], "status": "error", "detail": f"no function {chk['function']}"})
            continue
        r = not_readable(c, chk.get("requires") or []) or fn(c)
        results.append({"check": chk["id"], "title": chk["title"], "severity": chk["severity"], "check_status": chk["status"], **r})
        print(f"{r['status']:>14}  {chk['id']}: {r['detail'][:110]}")
    rn.write("checks.json", {"catalogue": str(PLUGIN_ROOT / "checks" / "catalogue.yml"),
                             "packs": [str(f) for f in packs.files("checks/catalogue.yml", scope, ws.root)[1:]], "results": results})
    return 1 if any(r["status"] == "error" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
