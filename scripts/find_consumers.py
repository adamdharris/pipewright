#!/usr/bin/env python3
"""ASSESS: find the consumers of the pipeline objects outside the scope. Read-only.

usage: find_consumers.py <system> [--workspace <dir>] [--skip-db]

Reads   evidence/db.jsonl            the pipeline objects: tables, views, procedures and stages in the scoped schemas
Writes  evidence/consumers.jsonl     consumer_reference  code outside the scope that names an object
                                     db_reader           a role and client that read an object in Snowflake
                                     consumer_search     what was searched, and what was not

Code: every file under search_roots, except the scoped repositories, the workspace and this plugin.
  A qualified name (DB.SCHEMA.NAME or SCHEMA.NAME) is a match. A bare name counts only if it is
  distinctive (10 characters or more, with "_"), and its match is "name": the model infers it.
  Each file is classified: use, grant (GRANT or REVOKE only) or comment (comments only).
Snowflake: ACCESS_HISTORY joined to QUERY_HISTORY and SESSIONS, for 90 days. It keeps the role, the
  warehouse, the client application, counts and dates. It keeps no user names, only the number of users.
GitHub: not searched in this version. consumer_search says so.
"""
from __future__ import annotations

import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright import session  # noqa: E402
from pipewright.core import PLUGIN_ROOT, Evidence, EvidenceLog, is_secret_file, read_evidence, workspace_from_args  # noqa: E402
from find_references import SKIP_DIRS, classify  # noqa: E402

OBJECT_KINDS = {"db_table", "db_view", "db_procedure", "db_stage", "db_dynamic_table"}
CODE_EXT = {".sql", ".py", ".yml", ".yaml", ".ipynb", ".tf", ".toml", ".sh", ".js", ".ts", ".java", ".cs", ".scala", ".r", ".kt", ".go", ".ps1"}
MAX_FILES_PER_OBJECT = 25
DAYS = 90


def distinctive(name: str) -> bool:
    return len(name) >= 10 and "_" in name


def patterns(fq: str) -> list[tuple[str, re.Pattern]]:
    db, schema, name = (re.escape(p) for p in fq.split("."))
    q = r'"?'
    out = [("qualified-3", re.compile(rf'(?i)(?<![\w.]){q}{db}{q}\.{q}{schema}{q}\.{q}{name}{q}(?![\w])')),
           ("qualified-2", re.compile(rf'(?i)(?<![\w.]){q}{schema}{q}\.{q}{name}{q}(?![\w])'))]
    if distinctive(fq.split(".")[-1]):
        out.append(("name", re.compile(rf'(?i)(?<![\w.]){name}(?![\w])')))
    return out


def defines_re(name: str) -> re.Pattern:
    """A CREATE statement of an object with this name."""
    return re.compile(rf"(?is)\bcreate\s+(?:or\s+replace\s+)?(?:secure\s+)?(?:transient\s+)?(?:view|table|procedure|function|task|stage)\s+"
                      rf"(?:if\s+not\s+exists\s+)?[\w.\"]*{re.escape(name)}\b")


def scan_code(ws, scope: dict, targets: list[str], log: EvidenceLog) -> dict:
    roots = [Path(r) for r in scope.get("search_roots", [])]
    scoped = [Path(r["path"]).resolve() for r in scope["repositories"]]
    skip = scoped + [ws.root.resolve(), PLUGIN_ROOT.resolve()]
    worktrees = {top.resolve() for root in roots if root.is_dir() for top in root.iterdir() if (top / ".git").is_file()}
    pats = {t: patterns(t) for t in targets}
    names = {t: t.split(".")[-1].upper() for t in targets}
    defines_rx: dict[str, re.Pattern] = {}
    hits, files = defaultdict(int), 0
    for root in roots:
        for f in root.rglob("*") if root.is_dir() else []:
            if not f.is_file() or f.suffix.lower() not in CODE_EXT or any(p in SKIP_DIRS for p in f.parts):
                continue
            rf = f.resolve()
            if any(str(rf).startswith(str(s)) for s in skip) or any(str(rf).startswith(str(w)) for w in worktrees):
                continue
            rel = f.relative_to(root).as_posix()
            if is_secret_file(rel) or f.stat().st_size > 2_000_000:
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            files += 1
            up = text.upper()
            lines = None
            for t in targets:
                if names[t] not in up or hits[t] >= MAX_FILES_PER_OBJECT:
                    continue
                for kind, rx in pats[t]:
                    if rx.search(text):
                        lines = lines or text.splitlines()
                        ln, line, usage = classify(lines, rx)
                        if t not in defines_rx:
                            defines_rx[t] = defines_re(names[t])
                        defines = bool(defines_rx[t].search(text))
                        repo = rel.split("/", 1)[0]
                        log.add(Evidence("repo", "consumer_reference", t, f"{repo}:{rel.split('/', 1)[-1]}:{ln}", line,
                                         {"outside_scope": True, "root": str(root), "match": kind, "usage": usage, "defines": defines}, True))
                        hits[t] += 1
                        break
    return {"files_scanned": files, "objects_with_code": sum(1 for v in hits.values() if v), "roots": [str(r) for r in roots]}


def reader_sql(db: str) -> str:
    d = re.sub(r"[^\w$]", "", db)
    return f"""select f.value:objectName::string as object_name, qh.role_name, qh.warehouse_name,
                      coalesce(s.client_application_id, '') as client, count(*) as queries, count(distinct qh.user_name) as users,
                      min(ah.query_start_time) as first_read, max(ah.query_start_time) as last_read
               from snowflake.account_usage.access_history ah, lateral flatten(input => ah.base_objects_accessed) f,
                    snowflake.account_usage.query_history qh
                    left join snowflake.account_usage.sessions s on s.session_id = qh.session_id
               where qh.query_id = ah.query_id and ah.query_start_time > dateadd(day, -{DAYS}, current_timestamp())
                 and f.value:objectName::string ilike '{d}.%'
               group by 1, 2, 3, 4"""


def client_name(c: str) -> str:
    """The client application without its version, for example 'PythonConnector 3.12.0' -> 'PythonConnector'."""
    return re.sub(r"[\s/]+v?\d[\w.\-]*$", "", c or "").strip() or "unknown client"


def scan_db(scope: dict, targets: set[str], log: EvidenceLog, ws) -> dict:
    out = {"databases": [], "errors": 0, "pairs": 0}
    for cfg in scope["databases"]:
        sess = session.open(cfg, ws.path("db_queries.log"))
        for db in cfg.get("databases", []):
            rows, err = sess.query(reader_sql(db))
            if err:
                out["errors"] += 1
                log.add(Evidence("db", "db_query_error", f"readers of {db}", f"{cfg.get('connection')}:{db}", err, {"what": "consumers"}, True))
                continue
            out["databases"].append(db)
            for r in rows:
                fq = str(r.get("object_name") or "").upper()
                if fq not in targets:
                    continue
                cl = client_name(str(r.get("client") or ""))
                attrs = {"role": r.get("role_name"), "client": cl, "client_version": r.get("client"), "warehouse": r.get("warehouse_name"),
                         "queries": r.get("queries"), "users": r.get("users"), "first_read": str(r.get("first_read")),
                         "last_read": str(r.get("last_read")), "days": DAYS}
                log.add(Evidence("db", "db_reader", fq, f"{cfg.get('connection')}:{fq}#{r.get('role_name')}:{cl}:{r.get('warehouse_name')}",
                                 f"{r.get('queries')} reads by {r.get('users')} users as {r.get('role_name')} with {cl}, last {r.get('last_read')}",
                                 attrs, True))
                out["pairs"] += 1
    return out


def main(argv: list[str]) -> int:
    ws = workspace_from_args([a for a in argv if a != "--skip-db"])
    scope = ws.scope()
    ev = [e for e in read_evidence(ws) if e["source"] == "db" and e["kind"] in OBJECT_KINDS and e.get("relevant")]
    targets = sorted({e["subject"].upper() for e in ev if e["subject"].count(".") == 2})
    log = EvidenceLog(ws.path("evidence", "consumers.jsonl"))
    code = scan_code(ws, scope, targets, log)
    db = {"skipped": True} if "--skip-db" in argv else scan_db(scope, set(targets), log, ws)
    log.add(Evidence("repo", "consumer_search", "consumers", "lookup:consumers",
                     f"{len(targets)} pipeline objects; {code['files_scanned']} files searched; GitHub not searched",
                     {"objects": len(targets), **code, "database": db, "github": "not searched"}, True))
    log.write()
    kinds = defaultdict(int)
    for e in log.items.values():
        kinds[e.kind] += 1
    print(f"{len(targets)} objects; {code['files_scanned']} files; {kinds['consumer_reference']} code references; "
          f"{kinds['db_reader']} Snowflake readers (role and client); GitHub not searched")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
