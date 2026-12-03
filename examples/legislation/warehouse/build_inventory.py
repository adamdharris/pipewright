#!/usr/bin/env python3
"""Write inventory.json: the Snowflake metadata of the example warehouse, as pipewright's Offline adapter replays it.

usage: python examples/legislation/warehouse/build_inventory.py [--check]

The example has no live Snowflake account, so this script describes the warehouse that the pipeline would have
built on Snowflake from the dev target (RAW_DB): the raw tables, the source views and the graph tables of the dbt
project, the landing stage and its storage integration, the grants, and the load and access history. The row counts
come from the sample. Nothing was built in RAW_PROD_DB.

It runs pipewright's database discovery (scripts/discover_db.py) on a temporary workspace, answers each statement
that discovery sends from that description, and saves each statement with its answer. So the inventory holds the
statements that the current discovery sends. Run it again when discovery changes. --check compares instead of writing.
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CASE = HERE.parent
PLUGIN_ROOT = CASE.parents[1]
OUT = HERE / "inventory.json"
sys.path.insert(0, str(PLUGIN_ROOT / "scripts"))
sys.path.insert(0, str(CASE / "pipeline"))

DB, RAW, SRC, GRAPH = "RAW_DB", "LEGISLATION", "SRC", "GRAPH"
STAGE, INTEGRATION, ROLE = "LANDING_STAGE", "LEGISLATION_LANDING", "TRANSFORM_ROLE"
BUCKET = "example-legislation-landing"
AT = "2026-11-13T09:00:00.000-08:00"
FILE_AT = "Fri, 13 Nov 2026 17:00:00 GMT"

TYPES = {str: "TEXT", bool: "BOOLEAN", int: "NUMBER", float: "FLOAT", type(None): "TEXT"}


def sample_tables() -> dict[str, list[dict]]:
    """The rows of the four extracted files, from the sample."""
    import parse
    out = parse.parse(CASE / "sample" / "manifest.yml")
    return {"ACTS": list(out.acts.values()), "PROVISIONS": out.provisions,
            "CITATIONS": list(out.citations.values()), "AMENDMENTS": list(out.amendments.values())}


def columns_of(rows: list[dict]) -> list[tuple[str, str]]:
    keys = sorted({k for r in rows for k in r})
    return [(k.upper(), next((TYPES[type(r[k])] for r in rows if r.get(k) is not None), "TEXT")) for k in keys]


class Warehouse:
    """The objects of RAW_DB, and the answer to each statement of discovery."""

    def __init__(self):
        raw = sample_tables()
        self.tables: dict[tuple[str, str], dict] = {}
        for name, rows in raw.items():
            self.tables[(RAW, name)] = {"type": "BASE TABLE", "rows": len(rows), "columns": columns_of(rows)}
            self.tables[(SRC, f"SRC_LEGISLATION__{name}")] = {"type": "VIEW", "rows": None, "columns": columns_of(rows),
                                                             "definition": f"create or replace view {DB}.{SRC}.SRC_LEGISLATION__{name} as "
                                                                           f"select * from {DB}.{RAW}.{name}"}
        marts = {"GRAPH_ACT_NODES": ("ACTS", ["URI", "JURISDICTION", "TITLE", "YEAR", "NUMBER", "IN_SAMPLE"]),
                 "GRAPH_PROVISION_NODES": ("PROVISIONS", ["URI", "ACT_URI", "JURISDICTION", "NUMBER", "HEADING", "TEXT_SHA256"]),
                 "GRAPH_CITES_EDGES": ("CITATIONS", ["FROM_URI", "TO_URI", "TO_ACT_URI", "VIA"]),
                 "GRAPH_AMENDS_EDGES": ("AMENDMENTS", ["ID", "JURISDICTION", "TYPE", "AFFECTING_ACT_URI", "AFFECTING_URI", "TARGET_URI",
                                                       "TARGET_IS_PROVISION", "AFFECTED_URI", "APPLIED", "IN_FORCE_DATE"])}
        for name, (src, cols) in marts.items():
            types = dict(self.tables[(RAW, src)]["columns"])
            self.tables[(GRAPH, name)] = {"type": "BASE TABLE", "rows": len(raw[src]),
                                          "columns": [(c, types.get(c, "BOOLEAN" if c.startswith("TARGET_IS") else "TEXT")) for c in cols]}
        self.files = [(f"raw/{j}/{n}", size) for j, n, size in (("uk", "ukpga-1978-30.xml", 494447),
                                                                ("uk", "ukpga-1978-30.effects-1.feed", 134441),
                                                                ("qld", "act-1992-026.xml", 117534))]
        self.files += [("raw/manifest.yml", 1764)] + [(f"extracted/{n.lower()}.jsonl", 200 * len(r)) for n, r in raw.items()]

    def schemas(self) -> list[str]:
        return [RAW, SRC, GRAPH]

    # ----------------------------------------------------------- answers

    def answer(self, stmt: str):
        """(rows, error) for one statement, lower case with single spaces. None when the warehouse cannot answer it."""
        s = stmt
        if s.startswith("select current_account()"):
            return [{"account": "EXAMPLE", "region": "AWS_EU_WEST_2", "role": "ACCOUNT_VIEWER_ROLE", "version": "9.0.0"}], None
        if s == f'show schemas in database "{DB.lower()}"':
            return [{"name": n, "created_on": AT, "owner": ROLE, "retention_time": "1", "options": ""}
                    for n in self.schemas() + ["INFORMATION_SCHEMA", "PUBLIC"]], None
        m = re.match(r"select table_schema, table_name, table_type, .* from \"raw_db\"\.information_schema\.tables where table_schema in \((.*)\)$", s)
        if m:
            keep = {x.strip(" '").upper() for x in m.group(1).split(",")}
            return [self.table_row(k, t, last_ddl=True) for k, t in self.tables.items() if k[0] in keep], None
        m = re.match(r"select table_schema, table_name, column_name, .* from \"raw_db\"\.information_schema\.columns where table_schema in \((.*)\) order by", s)
        if m:
            keep = {x.strip(" '").upper() for x in m.group(1).split(",")}
            return [{"table_schema": k[0], "table_name": k[1], "column_name": c, "ordinal_position": i + 1, "data_type": ty,
                     "is_nullable": "YES", "character_maximum_length": 16777216 if ty == "TEXT" else None,
                     "numeric_precision": 38 if ty == "NUMBER" else None, "numeric_scale": 0 if ty == "NUMBER" else None,
                     "column_default": None, "comment": None}
                    for k, t in self.tables.items() if k[0] in keep for i, (c, ty) in enumerate(t["columns"])], None
        if re.match(r"select table_schema, table_name, table_type, .* where table_schema not in", s):
            return [], None                                       # PUBLIC is empty
        if s.startswith('select table_schema, table_name, view_definition from "raw_db".information_schema.views'):
            return [{"table_schema": k[0], "table_name": k[1], "view_definition": t["definition"]}
                    for k, t in self.tables.items() if t["type"] == "VIEW"], None
        if s == f'show stages in database "{DB.lower()}"':
            return [{"name": STAGE, "database_name": DB, "schema_name": RAW, "url": f"s3://{BUCKET}/", "storage_integration": INTEGRATION,
                     "type": "EXTERNAL", "cloud": "AWS", "region": "eu-west-2", "owner": ROLE, "created_on": AT, "comment": "",
                     "has_credentials": "N", "has_encryption_key": "N"}], None
        if s == f'show file formats in database "{DB.lower()}"':
            return [{"name": "JSON_LINES", "database_name": DB, "schema_name": RAW, "type": "JSON", "owner": ROLE, "created_on": AT,
                     "format_options": "{}", "comment": ""}], None
        if re.match(r'show (pipes|tasks|streams|dynamic tables|user procedures|user functions|secrets) in database "raw_db"$', s):
            return [], None
        if s == f'list @"{DB.lower()}"."{RAW.lower()}"."{STAGE.lower()}"':
            return [{"name": f"s3://{BUCKET}/{k}", "size": n, "md5": None, "last_modified": FILE_AT} for k, n in self.files], None
        m = re.match(r'show grants on schema "raw_db"\."(\w+)"$', s)
        if m:
            schema = m.group(1).upper()
            return [{"privilege": "OWNERSHIP", "granted_on": "SCHEMA", "name": f"{DB}.{schema}", "granted_to": "ROLE", "grantee_name": ROLE},
                    {"privilege": "USAGE", "granted_on": "SCHEMA", "name": f"{DB}.{schema}", "granted_to": "ROLE",
                     "grantee_name": "ACCOUNT_VIEWER_ROLE"}], None
        if "from \"raw_db\".information_schema.load_history" in s:
            return [{"schema_name": RAW, "table_name": n, "last_load": AT, "files": 1, "rows_loaded": t["rows"], "statuses": "LOADED"}
                    for (sch, n), t in self.tables.items() if sch == RAW], None
        if "from snowflake.account_usage.object_dependencies" in s:
            return [{"referencing_database": DB, "referencing_schema": SRC, "referencing_object_name": f"SRC_LEGISLATION__{n}",
                     "referencing_object_domain": "VIEW", "referenced_database": DB, "referenced_schema": RAW,
                     "referenced_object_name": n, "referenced_object_domain": "TABLE"}
                    for (sch, n) in self.tables if sch == RAW], None
        if "from snowflake.account_usage.access_history" in s:
            return [{"object_name": f"{DB}.{GRAPH}.{n}", "queries": 12, "last_read": AT} for (sch, n) in self.tables if sch == GRAPH], None
        if s == "show integrations":
            return [{"name": INTEGRATION, "type": "EXTERNAL_STAGE", "category": "STORAGE", "enabled": "true", "created_on": AT,
                     "comment": ""}], None
        if s == f'describe integration "{INTEGRATION.lower()}"':
            return [{"property": "ENABLED", "property_value": "true"},
                    {"property": "STORAGE_PROVIDER", "property_value": "S3"},
                    {"property": "STORAGE_ALLOWED_LOCATIONS", "property_value": f"s3://{BUCKET}/"},
                    {"property": "STORAGE_AWS_ROLE_ARN", "property_value": "arn:aws:iam::123456789012:role/snowflake-legislation-landing"}], None
        if s.startswith("show roles like"):
            return [], None
        if s == f'show grants to role "{ROLE.lower()}"':
            return [{"privilege": p, "granted_on": on, "name": n, "grantee_name": ROLE}
                    for p, on, n in (("USAGE", "DATABASE", DB), ("OWNERSHIP", "SCHEMA", f"{DB}.{RAW}"), ("OWNERSHIP", "SCHEMA", f"{DB}.{SRC}"),
                                     ("OWNERSHIP", "SCHEMA", f"{DB}.{GRAPH}"), ("USAGE", "STAGE", f"{DB}.{RAW}.{STAGE}"),
                                     ("USAGE", "INTEGRATION", INTEGRATION))], None
        return None

    def table_row(self, key: tuple[str, str], t: dict, last_ddl: bool) -> dict:
        row = {"table_schema": key[0], "table_name": key[1], "table_type": t["type"], "row_count": t["rows"],
               "bytes": None if t["rows"] is None else 1024 * t["rows"], "retention_time": 1, "is_transient": "NO",
               "clustering_key": None, "created": AT, "last_altered": AT, "comment": None}
        if last_ddl:
            row["last_ddl"] = AT
        return row


class Recording(dict):
    """The data of an Offline adapter that answers from the warehouse, and keeps each statement and its answer."""

    def __init__(self, wh: Warehouse):
        super().__init__()
        self.wh, self.missing = wh, []

    def get(self, key, default=None):
        ans = self.wh.answer(key)
        if ans is None:
            self.missing.append(key)
            ans = ([], "not in offline inventory")
        self[key] = [ans[0], ans[1]]
        return ans


def build() -> tuple[dict, list[str]]:
    """The inventory, and the statements that the warehouse could not answer."""
    import discover_db
    import workspace
    rec = Recording(Warehouse())
    with tempfile.TemporaryDirectory() as tmp:
        OUT_BACKUP = OUT.read_text(encoding="utf-8") if OUT.exists() else None
        if OUT_BACKUP is None:
            OUT.write_text("{}", encoding="utf-8")             # workspace.py copies it
        try:
            ws = workspace.make(Path(tmp) / "ws")
        finally:
            if OUT_BACKUP is None:
                OUT.unlink()
        real = discover_db.offline_inventory
        discover_db.offline_inventory = lambda argv, cfg, root: rec
        try:
            discover_db.main([workspace.SYSTEM, "--workspace", str(ws)])
        finally:
            discover_db.offline_inventory = real
    return dict(sorted(rec.items())), rec.missing


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(CASE))
    inv, missing = build()
    text = json.dumps(inv, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    for m in missing:
        print(f"not answered: {m[:160]}")
    if "--check" in argv:
        same = OUT.exists() and OUT.read_text(encoding="utf-8") == text
        print(f"{OUT.name} is {'up to date' if same else 'out of date: run build_inventory.py'}")
        return 0 if same else 1
    OUT.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {OUT} with {len(inv)} statements")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
