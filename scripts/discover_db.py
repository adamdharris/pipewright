#!/usr/bin/env python3
"""ASSESS, part 2: read database metadata for the databases in SCOPE.yml.

usage: discover_db.py <system> [--workspace <dir>] [--offline <inventory.json>]

Writes:
  .modernise/analysis/<system>/raw/evidence/db.jsonl     one evidence record per object or fact
  .modernise/analysis/<system>/raw/db_inventory.json     the metadata, by connection
  .modernise/analysis/<system>/raw/db_queries.log        every statement sent, and its result size

Only metadata is read, through a database session (pipewright/session.py). Errors, for example a missing
privilege, are recorded as facts, not hidden: they become UNKNOWNs later.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
from email.utils import parsedate_to_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import Evidence, EvidenceLog, Relevance, folder_of, q_ident, read_evidence, workspace_from_args, write_json  # noqa: E402
from pipewright import session, sources  # noqa: E402


# The column metadata that the evidence keeps: the basic schema of each table, for the map and the target design
COLUMN_FIELDS = "data_type, is_nullable, character_maximum_length, numeric_precision, numeric_scale, column_default, comment"
TEXT_MAX = 16777216          # the default size of a Snowflake VARCHAR, and the smallest maximum


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def type_label(c: dict) -> str:
    """The type with its size, for example TEXT(32) or NUMBER(10,0). TEXT with the default size has no size."""
    t = str(c.get("data_type") or "").upper()
    n, p, s = _int(c.get("character_maximum_length")), _int(c.get("numeric_precision")), _int(c.get("numeric_scale"))
    if t == "TEXT" and n and n < TEXT_MAX:
        return f"TEXT({n})"
    if t == "NUMBER" and p is not None:
        return f"NUMBER({p},{s or 0})"
    return t


def no_columns() -> dict:
    return {"columns": [], "column_types": {}, "column_details": {}}


def add_column(c: dict, colmap: dict) -> None:
    """Add a column to the column attrs of its table: (schema, table) -> columns, column_types, column_details."""
    m = colmap.setdefault((c["table_schema"], c["table_name"]), no_columns())
    m["columns"].append(c["column_name"])
    m["column_types"][c["column_name"]] = c.get("data_type")
    d = {"type": type_label(c), "nullable": str(c.get("is_nullable") or "").upper() != "NO"}
    if c.get("column_default") not in (None, ""):
        d["default"] = str(c["column_default"])
    if c.get("comment") not in (None, ""):
        d["comment"] = str(c["comment"])
    m["column_details"][c["column_name"]] = d


def file_time(v) -> str:
    """LIST gives a date as text, for example 'Wed, 8 Jul 2026 07:46:33 GMT'. Sort it as a time (UTC), not as text."""
    try:
        return parsedate_to_datetime(str(v)).astimezone(dt.timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, IndexError):
        return str(v)


def folder_stats(rows: list[dict], url: str | None, depth: int = 2, limit: int = 50) -> tuple[list[dict], int]:
    """For each folder below the stage URL, at most two levels down: the files, bytes, first and last file,
    and the days (UTC) with a new file. This is what an S3 listing gives, through the stage."""
    base = (url or "").rstrip("/") + "/"
    out: dict = {}
    for r in rows:
        name = str(r.get("name") or "")
        rel = name[len(base):] if len(base) > 1 and name.startswith(base) else name.split("://", 1)[-1].split("/", 1)[-1]
        folder = folder_of(rel, depth)
        f = out.setdefault(folder, {"folder": folder, "files": 0, "bytes": 0, "first": None, "last": None, "days": set()})
        f["files"] += 1
        f["bytes"] += int(r.get("size") or 0)
        if r.get("last_modified"):
            t = file_time(r["last_modified"])
            f["first"], f["last"] = min(f["first"] or t, t), max(f["last"] or t, t)
            f["days"].add(t[:10])
    top = sorted(out.values(), key=lambda f: (-f["files"], f["folder"]))[:limit]
    return [{**f, "days": len(f["days"])} for f in top], len(out)


def referenced_names(ws) -> set[str]:
    """Object names that the repos refer to: they expand the scope beyond keywords."""
    names = set()
    for e in read_evidence(ws):
        if e["source"] != "repo" or not e.get("relevant"):
            continue
        if e["kind"] in ("stage_ref", "copy_into", "ddl", "dml_write", "reads", "table_read", "dbt_source_def"):
            subj = e["subject"].lstrip("@")
            if "{" in subj:
                continue
            names.add(subj.split(".")[-1].strip('"').upper())
            if e["kind"] == "dbt_source_def":
                t = (e.get("attrs") or {}).get("identifier") or (e.get("attrs") or {}).get("table")
                if t:
                    names.add(str(t).upper())
        if e["kind"] == "config_ref" and (e.get("attrs") or {}).get("ref_type") in ("integration", "secret", "function", "role", "warehouse"):
            names.add(e["subject"].split(".")[-1].upper())
    return names


def config_refs(ws) -> dict[str, set[str]]:
    """Names in pipeline configuration, by type. Discovery follows them where access permits."""
    out: dict[str, set[str]] = {}
    for e in read_evidence(ws):
        if e["kind"] == "config_ref":
            out.setdefault((e.get("attrs") or {}).get("ref_type", "other"), set()).add(e["subject"].upper())
    return out


class DBScanner:
    def __init__(self, cfg: dict, db: session.Session, rel: Relevance, log: EvidenceLog, ref_names: set[str], cfg_refs: dict | None = None):
        self.cfg = cfg
        self.cfg_refs = cfg_refs or {}
        self.a = db
        self.rel = rel
        self.log = log
        self.refs = ref_names
        self.conn = cfg.get("connection", "offline")
        self.role = "unknown"          # the session role; run() reads it
        self.inv: dict = {"connection": self.conn, "engine": db.engine, "errors": [], "databases": {}}

    def ev(self, kind, subject, excerpt="", attrs=None, relevant=None):
        if relevant is None:
            relevant = self.rel(subject) or subject.split(".")[-1].upper() in self.refs
        return self.log.add(Evidence("db", kind, subject, f"{self.conn}:{subject}", excerpt, attrs or {}, relevant))

    def q(self, sql: str, what: str):
        rows, err = self.a.query(sql)
        if err:
            self.inv["errors"].append({"what": what, "error": err})
            self.ev("db_query_error", what, err, {"sql": " ".join(sql.split())[:200]}, relevant=True)
        return rows

    def run(self) -> dict:
        ctx = [self.a.context] if self.a.context else self.q(      # the role check read the context, unless offline
            "select current_account() as account, current_region() as region, current_role() as role, current_version() as version", "context")
        if ctx:
            self.inv["context"] = ctx[0]
            self.ev("db_context", self.conn, " ".join(f"{k}={v}" for k, v in ctx[0].items()), ctx[0], relevant=True)
        self.role = str((ctx[0] if ctx else {}).get("role") or "unknown").upper()
        if self.a.engine != "offline":
            # an offline replay answers no probe, so it records none, and the checks then do not use "requires"
            for r in sources.probe(self.a, self.cfg.get("databases", [])):
                self.ev("db_source", f"{r['source']} {r['database'] or 'account'}",
                        f"{r['label']} in {r['database'] or 'the account'}: {'readable' if r['readable'] else 'not readable: ' + r['error'][:120]}",
                        {**r, "role": self.role}, relevant=True)
        for db in self.cfg.get("databases", []):
            self.scan_database(db)
        if self.cfg.get("account_level", True):
            self.scan_account()
        return self.inv

    def keep_schema(self, name: str) -> bool:
        explicit = [s.upper() for s in self.cfg.get("schemas", [])]
        return name.upper() in explicit or self.rel(name)

    def scan_database(self, db: str):
        D = db.upper()
        dbinv = self.inv["databases"].setdefault(D, {"schemas": {}, "other_schemas": []})
        rows = self.q(f"show schemas in database {q_ident(D)}", f"{D} schemas")
        keep = []
        for r in rows:
            s = r.get("name")
            if s == "INFORMATION_SCHEMA":
                continue
            if self.keep_schema(s):
                keep.append(s)
                self.ev("db_schema", f"{D}.{s}", f"schema {D}.{s} created {r.get('created_on')}",
                        {"created_on": r.get("created_on"), "retention_time": r.get("retention_time"), "options": r.get("options"), "owner": r.get("owner")}, relevant=True)
            else:
                dbinv["other_schemas"].append(s)
        in_list = ",".join(f"'{s}'" for s in keep) or "''"
        tables = self.q(f"""select table_schema, table_name, table_type, row_count, bytes, retention_time, is_transient, clustering_key, created, last_altered, last_ddl, comment
                           from {q_ident(D)}.information_schema.tables where table_schema in ({in_list})""", f"{D} tables")
        cols = self.q(f"""select table_schema, table_name, column_name, ordinal_position, {COLUMN_FIELDS}
                         from {q_ident(D)}.information_schema.columns where table_schema in ({in_list}) order by table_schema, table_name, ordinal_position""", f"{D} columns")
        colmap: dict = {}
        for c in cols:
            add_column(c, colmap)
        for t in tables:
            fq = f"{D}.{t['table_schema']}.{t['table_name']}"
            kind = "db_view" if "VIEW" in (t.get("table_type") or "") else "db_table"
            attrs = {k: t.get(k) for k in ("table_type", "row_count", "bytes", "retention_time", "is_transient", "clustering_key", "created", "last_altered", "last_ddl", "comment")}
            attrs.update(colmap.get((t["table_schema"], t["table_name"])) or no_columns())
            dbinv["schemas"].setdefault(t["table_schema"], {}).setdefault("tables", {})[t["table_name"]] = attrs
            self.ev(kind, fq, f"{t.get('table_type')} rows={t.get('row_count')} bytes={t.get('bytes')} last_altered={t.get('last_altered')}", attrs, relevant=True)
        # Expansion: tables in other schemas whose name matches a keyword or a repo reference.
        others = self.q(f"""select table_schema, table_name, table_type, row_count, bytes, retention_time, is_transient, clustering_key, created, last_altered, comment
                           from {q_ident(D)}.information_schema.tables
                           where table_schema not in ({in_list}) and table_schema <> 'INFORMATION_SCHEMA'""", f"{D} tables outside scope")
        expanded = [t for t in others if self.rel(t["table_name"]) or t["table_name"].upper() in self.refs]
        if expanded:
            pairs = " or ".join(f"(table_schema = '{t['table_schema']}' and table_name = '{t['table_name']}')" for t in expanded)
            for c in self.q(f"""select table_schema, table_name, column_name, ordinal_position, {COLUMN_FIELDS} from {q_ident(D)}.information_schema.columns
                               where {pairs} order by table_schema, table_name, ordinal_position""", f"{D} expansion columns"):
                add_column(c, colmap)
        for t in expanded:
            fq = f"{D}.{t['table_schema']}.{t['table_name']}"
            kind = "db_view" if "VIEW" in (t.get("table_type") or "") else "db_table"
            attrs = {k: t.get(k) for k in ("table_type", "row_count", "bytes", "retention_time", "is_transient", "clustering_key", "created", "last_altered", "comment")}
            attrs.update(colmap.get((t["table_schema"], t["table_name"])) or no_columns())
            attrs["found_by"] = "name outside scoped schemas"
            dbinv.setdefault("expanded", {})[fq] = attrs
            self.ev(kind, fq, f"{t.get('table_type')} rows={t.get('row_count')} last_altered={t.get('last_altered')} (outside scoped schemas)", attrs, relevant=True)
        views = self.q(f"""select table_schema, table_name, view_definition from {q_ident(D)}.information_schema.views
                          where table_schema <> 'INFORMATION_SCHEMA'""", f"{D} views")
        rel_names = [s.upper() for s in keep]
        for v in views:
            definition = v.get("view_definition") or ""
            in_scope = v["table_schema"] in keep
            mentions = in_scope or any(re.search(rf"(?i)\b{re.escape(s)}\b", definition) for s in rel_names)
            if not mentions:
                continue
            fq = f"{D}.{v['table_schema']}.{v['table_name']}"
            self.ev("db_view_definition", fq, definition[:180], {"definition": definition[:20000], "outside_scope_schema": not in_scope}, relevant=True)
        for what, sql, kind in (
            ("stages", f"show stages in database {q_ident(D)}", "db_stage"),
            ("file formats", f"show file formats in database {q_ident(D)}", "db_file_format"),
            ("pipes", f"show pipes in database {q_ident(D)}", "db_pipe"),
            ("tasks", f"show tasks in database {q_ident(D)}", "db_task"),
            ("streams", f"show streams in database {q_ident(D)}", "db_stream"),
            ("dynamic tables", f"show dynamic tables in database {q_ident(D)}", "db_dynamic_table"),
            ("procedures", f"show user procedures in database {q_ident(D)}", "db_procedure"),
            ("functions", f"show user functions in database {q_ident(D)}", "db_function"),
            ("secrets", f"show secrets in database {q_ident(D)}", "db_secret"),
        ):
            kept, errors_before = 0, len(self.inv["errors"])
            for r in self.q(sql, f"{D} {what}"):
                schema = r.get("schema_name") or r.get("schema")
                name = r.get("name")
                fq = f"{D}.{schema}.{name}"
                if not (schema in keep or self.rel(name) or name.upper() in self.refs):
                    continue
                attrs = {k: v for k, v in r.items() if k in ("url", "storage_integration", "type", "owner", "created_on", "comment", "definition",
                                                              "schedule", "state", "warehouse", "predecessors", "format_options", "arguments",
                                                              "has_credentials", "has_encryption_key", "cloud", "region", "notification_channel")}
                dbinv.setdefault("objects", {}).setdefault(kind, {})[fq] = attrs
                self.ev(kind, fq, " ".join(f"{k}={str(v)[:80]}" for k, v in attrs.items() if v not in (None, "", "N", "false")), attrs, relevant=True)
                kept += 1
            if kept == 0 and what in ("tasks", "pipes", "streams", "dynamic tables") and len(self.inv["errors"]) == errors_before:
                # These run or feed loads. Their absence is a fact about orchestration. A failed SHOW is not an absence:
                # it is a db_query_error, and build_claims makes an UNKNOWN of it. SHOW lists only what the role can see.
                self.ev("searched_none", f"{D} {what}", f"no {what} in {D} in the scoped schemas, with a seed keyword or named by the repos, "
                        f"as seen by role {self.role}",
                        {"what": what, "database": D, "searched": f"SHOW {what.upper()} IN DATABASE {D}", "seen_by_role": self.role}, relevant=True)
        for fq, attrs in (dbinv.get("objects", {}).get("db_stage") or {}).items():
            self.list_stage(fq, attrs.get("url"))
        for s in keep:
            for g in self.q(f"show grants on schema {q_ident(D)}.{q_ident(s)}", f"{D}.{s} grants"):
                self.ev("db_grant", f"{D}.{s}:{g.get('privilege')}:{g.get('grantee_name')}",
                        f"{g.get('privilege')} on schema {D}.{s} to {g.get('granted_to')} {g.get('grantee_name')}",
                        {"privilege": g.get("privilege"), "grantee": g.get("grantee_name"), "granted_to": g.get("granted_to"), "schema": f"{D}.{s}"}, relevant=True)
        lh = self.q(f"""select schema_name, table_name, max(last_load_time) as last_load, count(*) as files, sum(row_count) as rows_loaded,
                       listagg(distinct status, ',') as statuses from {q_ident(D)}.information_schema.load_history
                       where schema_name in ({in_list}) group by 1, 2""", f"{D} load history")
        for r in lh:
            fq = f"{D}.{r['schema_name']}.{r['table_name']}"
            self.ev("db_load_history", fq, f"last load {r.get('last_load')}, {r.get('files')} files, statuses {r.get('statuses')} (last 14 days only)", r, relevant=True)
        if not lh:
            self.ev("db_load_history_none", D, "no COPY loads into the scoped schemas in the last 14 days", {"schemas": keep}, relevant=True)
        deps = self.q(f"""select referencing_database, referencing_schema, referencing_object_name, referencing_object_domain,
                         referenced_database, referenced_schema, referenced_object_name, referenced_object_domain
                         from snowflake.account_usage.object_dependencies
                         where referenced_database = '{D}' and referenced_schema in ({in_list})""", f"{D} object dependencies")
        for r in deps:
            src = f"{r['referenced_database']}.{r['referenced_schema']}.{r['referenced_object_name']}"
            dst = f"{r['referencing_database']}.{r['referencing_schema']}.{r['referencing_object_name']}"
            self.ev("db_dependency", f"{src}->{dst}", f"{r['referencing_object_domain']} {dst} depends on {r['referenced_object_domain']} {src}", r, relevant=True)
        acc = self.q(f"""select f.value:objectName::string as object_name, count(*) as queries, max(query_start_time) as last_read
                        from snowflake.account_usage.access_history ah, lateral flatten(ah.base_objects_accessed) f
                        where query_start_time > dateadd(day, -90, current_timestamp())
                          and f.value:objectName::string ilike '{D}.%' group by 1""", f"{D} access history")
        for r in acc:
            name = (r.get("object_name") or "").upper()
            parts = name.split(".")
            if len(parts) == 3 and parts[1] in keep:
                self.ev("db_access_summary", name, f"{r.get('queries')} queries in 90 days; last read {r.get('last_read')}", r, relevant=True)

    def list_stage(self, fq: str, url: str | None = None):
        """File names, sizes and dates in a stage, and the files in each folder. No file content is read."""
        rows = self.q("list @" + ".".join(q_ident(p) for p in fq.split(".")), f"list {fq}")
        if not rows:
            if not any(e["what"] == f"list {fq}" for e in self.inv["errors"]):
                self.ev("searched_none", f"files in {fq}", f"LIST @{fq} returned no files", {"what": "stage files", "stage": fq}, relevant=True)
            return
        names = [r.get("name", "") for r in rows]
        base = sorted({n.rsplit("/", 1)[-1] for n in names})
        dates = sorted(file_time(r.get("last_modified")) for r in rows if r.get("last_modified"))
        folders, n_folders = folder_stats(rows, url)
        attrs = {"stage": fq, "files": len(rows), "bytes": sum(int(r.get("size") or 0) for r in rows),
                 "newest": dates[-1] if dates else None, "oldest": dates[0] if dates else None,
                 "days_with_files": len({d[:10] for d in dates}), "file_names": base[:60], "distinct_names": len(base),
                 "folders": folders, "folders_total": n_folders}
        self.ev("landing_listing", fq, f"{len(rows)} files, {attrs['bytes']} bytes; newest {attrs['newest']}; names: {', '.join(base[:12])}", attrs, relevant=True)

    def scan_account(self):
        stage_ints = {(v or {}).get("storage_integration") for d in self.inv["databases"].values()
                      for v in (d.get("objects", {}).get("db_stage", {}) or {}).values()} - {None, ""}
        for r in self.q("show integrations", "integrations"):
            name = r.get("name")
            if not (self.rel(name) or name in stage_ints or name.upper() in self.refs):
                continue
            attrs = {k: r.get(k) for k in ("type", "category", "enabled", "created_on", "comment")}
            for d in self.q(f"describe integration {q_ident(name)}", f"integration {name}"):
                prop = (d.get("property") or "").upper()
                if prop in ("STORAGE_PROVIDER", "STORAGE_ALLOWED_LOCATIONS", "STORAGE_BLOCKED_LOCATIONS", "STORAGE_AWS_ROLE_ARN", "ENABLED",
                            "ALLOWED_NETWORK_RULES", "ALLOWED_AUTHENTICATION_SECRETS"):
                    attrs[prop.lower()] = d.get("property_value")
            self.ev("db_integration", name, " ".join(f"{k}={str(v)[:90]}" for k, v in attrs.items() if v), attrs, relevant=True)
        for kw in self.cfg.get("role_keywords", []):
            for r in self.q(f"show roles like '%{kw.replace(chr(39), '')}%'", f"roles {kw}"):
                name = r.get("name")
                self.ev("db_role", name, f"role {name}; granted to {r.get('granted_roles')} roles; owner {r.get('owner')}",
                        {"owner": r.get("owner"), "created_on": r.get("created_on"), "comment": r.get("comment")}, relevant=True)
                for g in self.q(f"show grants to role {q_ident(name)}", f"grants to {name}"):
                    self.ev("db_role_grant", f"{name}:{g.get('privilege')}:{g.get('name')}", f"{g.get('privilege')} on {g.get('granted_on')} {g.get('name')}",
                            {"role": name, "privilege": g.get("privilege"), "granted_on": g.get("granted_on"), "object": g.get("name")}, relevant=True)
        # Roles named by pipeline configuration: keep only their grants on objects in scope.
        for name in sorted(self.cfg_refs.get("role", set())):
            grants = self.q(f"show grants to role {q_ident(name)}", f"grants to {name}")
            kept = 0
            for g in grants:
                obj = str(g.get("name") or "")
                if not (self.rel(obj) or obj.split(".")[-1].strip('"').upper() in self.refs):
                    continue
                kept += 1
                self.ev("db_role_grant", f"{name}:{g.get('privilege')}:{obj}", f"{g.get('privilege')} on {g.get('granted_on')} {obj}",
                        {"role": name, "privilege": g.get("privilege"), "granted_on": g.get("granted_on"), "object": obj, "via": "config role"}, relevant=True)
            if grants:
                self.ev("db_role", name, f"role {name} named in pipeline configuration; {kept} of {len(grants)} grants are on objects in scope",
                        {"via": "config role", "grants_total": len(grants), "grants_in_scope": kept}, relevant=True)


def offline_inventory(argv: list[str], cfg: dict, root: Path) -> dict | None:
    """The saved inventory to replay for one database of SCOPE.yml, or None for a live session.

    --offline <file> replays one file for every database. Otherwise "offline: <file>" of the database entry names
    it, relative to the workspace root: a system with no live access, or a case study, then runs ASSESS as it is."""
    f = argv[argv.index("--offline") + 1] if "--offline" in argv else cfg.get("offline")
    if not f:
        return None
    p = Path(f) if Path(f).is_absolute() else Path(root) / f
    if not p.is_file():
        raise SystemExit(f"No offline inventory {p} (offline: of the database {cfg.get('connection')} in SCOPE.yml)")
    return json.loads(p.read_text(encoding="utf-8"))


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    scope = ws.scope()
    rel = Relevance(scope["seeds"]["keywords"])
    log = EvidenceLog(ws.path("evidence", "db.jsonl"))
    refs = referenced_names(ws)
    crefs = config_refs(ws)
    out = []
    for cfg in scope["databases"]:
        offline = offline_inventory(argv, cfg, ws.root)
        db = session.open(cfg, ws.path("db_queries.log"), offline=offline)
        inv = DBScanner(cfg, db, rel, log, refs, crefs).run()
        out.append(inv)
        n = sum(len(s.get("tables", {})) for d in inv["databases"].values() for s in d["schemas"].values())
        print(f"{cfg.get('connection')}: {n} tables and views in scoped schemas; {len(inv['errors'])} queries refused or failed")
        for e in inv["errors"]:
            print(f"  - {e['what']}: {e['error'][:140]}")
    log.write()
    write_json(ws.path("db_inventory.json"), out)
    print(f"evidence: {len(log.items)} records")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
