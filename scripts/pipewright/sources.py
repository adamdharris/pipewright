"""The database sources that pipewright reads, and a probe of each.

A probe sends one statement that reads no rows. "Readable" means that the statement ran. A SHOW
command lists only the objects that the role has privileges on, so a readable SHOW can still miss
objects: discovery writes the role into each "searched, none found" record for that reason.
Each check in checks/catalogue.yml names the sources that it needs in "requires".
"""
from __future__ import annotations

from .core import q_ident

# id, label, statement ({db} is a quoted database name), scope: one probe for each database, or one for the account
SOURCES = [
    ("information_schema", "INFORMATION_SCHEMA tables, columns and views",
     "select count(*) as n from {db}.information_schema.tables where 1 = 0", "database"),
    ("load_history", "INFORMATION_SCHEMA.LOAD_HISTORY", "select count(*) as n from {db}.information_schema.load_history where 1 = 0", "database"),
    ("show_tasks", "SHOW TASKS", "show tasks in database {db}", "database"),
    ("show_pipes", "SHOW PIPES", "show pipes in database {db}", "database"),
    ("grants", "SHOW GRANTS", "show grants on database {db}", "database"),
    ("access_history", "ACCOUNT_USAGE.ACCESS_HISTORY", "select count(*) as n from snowflake.account_usage.access_history where 1 = 0", "account"),
    ("query_history", "ACCOUNT_USAGE.QUERY_HISTORY", "select count(*) as n from snowflake.account_usage.query_history where 1 = 0", "account"),
    ("object_dependencies", "ACCOUNT_USAGE.OBJECT_DEPENDENCIES",
     "select count(*) as n from snowflake.account_usage.object_dependencies where 1 = 0", "account"),
    ("sessions", "ACCOUNT_USAGE.SESSIONS", "select count(*) as n from snowflake.account_usage.sessions where 1 = 0", "account"),
]
LABEL = {s[0]: s[1] for s in SOURCES}


def probe(adapter, databases: list[str]) -> list[dict]:
    """One result for each source and database: readable or not, with the error."""
    out = []
    for sid, label, sql, scope in SOURCES:
        for db in (databases if scope == "database" else [None]):
            stmt = sql.format(db=q_ident(db)) if db else sql
            _, err = adapter.query(stmt)
            out.append({"source": sid, "label": label, "database": db, "readable": not err, "error": (err or "")[:300], "statement": stmt})
    return out


def unreadable(results: list[dict]) -> dict[str, list[str]]:
    """For each source that a probe could not read: where it failed."""
    out: dict[str, list[str]] = {}
    for r in results:
        if not r["readable"]:
            out.setdefault(r["source"], []).append(r.get("database") or "account")
    return out


def summary(results: list[dict]) -> str:
    bad = unreadable(results)
    ok = sorted({r["source"] for r in results} - set(bad))
    if not bad:
        return f"the role can read all {len(ok)} sources"
    cannot = "; ".join(f"{LABEL[s]} ({', '.join(where)})" for s, where in sorted(bad.items()))
    return f"the role cannot read: {cannot}. It can read: {', '.join(LABEL[s] for s in ok) or 'none'}"
