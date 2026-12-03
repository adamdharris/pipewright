#!/usr/bin/env python3
"""ASSESS: find the statements that write objects that no code explains. Read-only.

usage: find_writers.py <system> [--workspace <dir>]

Reads   evidence/lookup.jsonl   the objects that the reverse lookup found in no file
Writes  evidence/writers.jsonl  db_writer: who and what wrote the object, from the query history
                                db_writer_not_found: searched, none found

Two methods, in this order:
  access_history  ACCESS_HISTORY.objects_modified names the object exactly (observed)
  query_text      the object name is in the text of a write statement (a name match: inferred)
Only metadata is read. The record keeps the role, the query type, counts, dates and a
masked sample of one statement. It does not keep user names: they identify people.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import Evidence, EvidenceLog, mask, read_evidence, workspace_from_args  # noqa: E402
from pipewright import session  # noqa: E402

DAYS = 365
# query types that produce or change rows or objects (compared in Python, not sent in SQL)
PRODUCING_PREFIXES = ("CREATE", "INSERT", "MERGE", "UPDATE", "COPY", "MULTI_TABLE_INSERT", "ALTER_TABLE")


def lit(text: str) -> str:
    """An object name as a SQL literal: identifier characters only."""
    return re.sub(r"[^\w.$]", "", text)


def exact_sql(fq: str) -> str:
    return f"""select qh.query_type, qh.role_name, qh.warehouse_name, coalesce(qh.query_tag, '') as query_tag,
                      count(*) as queries, count(distinct qh.user_name) as users,
                      min(qh.start_time) as first_write, max(qh.start_time) as last_write, any_value(left(qh.query_text, 300)) as sample_text
               from snowflake.account_usage.access_history ah, lateral flatten(input => ah.objects_modified) f,
                    snowflake.account_usage.query_history qh
               where qh.query_id = ah.query_id and f.value:objectName::string = '{lit(fq)}'
                 and ah.query_start_time > dateadd(day, -{DAYS}, current_timestamp())
               group by 1, 2, 3, 4"""


def text_sql(name: str) -> str:
    return f"""select query_type, role_name, warehouse_name, coalesce(query_tag, '') as query_tag,
                      count(*) as queries, count(distinct user_name) as users,
                      min(start_time) as first_write, max(start_time) as last_write, any_value(left(query_text, 300)) as sample_text
               from snowflake.account_usage.query_history
               where start_time > dateadd(day, -{DAYS}, current_timestamp()) and execution_status = 'SUCCESS'
                 and query_text ilike '%{lit(name)}%'
               group by 1, 2, 3, 4"""


def producing(row: dict) -> bool:
    return str(row.get("query_type") or "").upper().startswith(PRODUCING_PREFIXES)


def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    scope = ws.scope()
    targets = sorted({e["subject"].upper() for e in read_evidence(ws) if e["kind"] == "no_reference_found"})
    log = EvidenceLog(ws.path("evidence", "writers.jsonl"))
    if not targets:
        log.write()
        print("no objects without code: nothing to look up")
        return 0
    by_db = {}
    for cfg in scope["databases"]:
        for d in cfg.get("databases", []):
            by_db[d.upper()] = cfg
    for fq in targets:
        cfg = by_db.get(fq.split(".")[0])
        if not cfg:
            log.add(Evidence("db", "db_writer_not_found", fq, f"lookup:{fq}", "the database of this object is not in the scope", {"reason": "not in scope"}, True))
            continue
        key = cfg.get("connection")
        db = session.open(cfg, ws.path("db_queries.log"))   # one session for each connection: open() keeps it
        found, searched = [], 0
        for method, sql in (("access_history", exact_sql(fq)), ("query_text", text_sql(fq.split(".")[-1]))):
            rows, err = db.query(sql)
            if err:
                log.add(Evidence("db", "db_query_error", f"writers of {fq} ({method})", f"{key}:{fq}", err, {"sql": " ".join(sql.split())[:200]}, True))
                continue
            searched += 1
            found = [r for r in rows if producing(r)]
            if found:
                break
        if not found and searched < 2:
            print(f"  not searched (query failed): {fq}")   # the db_query_error record becomes an UNKNOWN
            continue
        if not found:
            log.add(Evidence("db", "db_writer_not_found", fq, f"{key}:{fq}",
                             f"no write statement in the {DAYS}-day query history names this object", {"days": DAYS}, True))
            print(f"  not found: {fq}")
            continue
        for r in found:
            attrs = {"method": method, "days": DAYS, "query_type": r.get("query_type"), "role": r.get("role_name"),
                     "warehouse": r.get("warehouse_name"), "query_tag": r.get("query_tag") or None, "queries": r.get("queries"),
                     "users": r.get("users"), "first_write": str(r.get("first_write")), "last_write": str(r.get("last_write")),
                     "sample": mask(r.get("sample_text"), 300)}
            log.add(Evidence("db", "db_writer", fq, f"{key}:{fq}#{r.get('query_type')}:{r.get('role_name')}:{r.get('warehouse_name')}:{r.get('query_tag') or ''}",
                             f"{r.get('queries')} {r.get('query_type')} statements under role {r.get('role_name')}, last {r.get('last_write')} ({method})",
                             attrs, True))
        print(f"  found by {method}: {fq}: " + "; ".join(f"{r.get('queries')} {r.get('query_type')} as {r.get('role_name')}" for r in found))
    log.write()
    print(f"{len(targets)} objects looked up; {len(log.items)} records")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
