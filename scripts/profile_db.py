#!/usr/bin/env python3
"""ASSESS: profile the content of the scoped tables. Aggregates only.

usage: profile_db.py <system> [--workspace <dir>] [--plan] [--offline <results.json>]

Reads   evidence/db.jsonl            the tables, their columns and their column types
        SCOPE.yml profile:           the approval, the connection, the role and the value level
Writes  profile_plan.sql             with --plan: the planned statements and their hash. Nothing is sent.
        evidence/profile.jsonl       profile_table, profile_column, profile_key, profile_batch, profile_values,
                                     profile_skipped, profile_error, profile_search
        profile_queries.log          every statement sent, with its row count and query ID

Every profile statement comes from pipewright/profileguard.py and keeps aggregates only. A run needs
profile.enabled, approved_by, approved_on and approved_plan (the hash that --plan prints), and a
connection whose CURRENT_ROLE() is profile.role. Without profile.enabled, the step does nothing.

--offline reads the results from a file: {"<statement in lower case, one space between words>": [rows, error]}.
"""
from __future__ import annotations

import datetime as dt
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.core import Evidence, EvidenceLog, read_evidence, sha16, workspace_from_args  # noqa: E402
from pipewright import profileguard as pg, session  # noqa: E402

KINDS = {"tables": "db_table", "views": "db_view", "dynamic_tables": "db_dynamic_table"}
DEFAULTS = {"sample": {"above_rows": 50_000_000, "percent": 10}, "limits": {"max_statements": 300, "statement_timeout_s": 600}}
KEY_SHARE = 0.97        # approximate distinct counts have an error of about 2%
KEYS_PER_TABLE = 3
APPROVAL = ("approved_by", "approved_on", "approved_plan", "connection", "role")


# ------------------------------------------------------------------ inputs

def settings(scope: dict) -> dict:
    p = dict(scope.get("profile") or {})
    p["sample"] = {**DEFAULTS["sample"], **(p.get("sample") or {})}
    p["limits"] = {**DEFAULTS["limits"], **(p.get("limits") or {})}
    p["include"] = list(p.get("include") or ["tables"])
    bad = [k for k in p["include"] if k not in KINDS]
    if bad:
        raise SystemExit(f"profile.include: unknown {bad}. Use {', '.join(KINDS)}.")
    return p


def scoped_tables(ws, prof: dict) -> dict:
    """The tables to profile: relevant database evidence of the included kinds."""
    kinds = {KINDS[k] for k in prof["include"]}
    out = {}
    for e in read_evidence(ws):
        if e["source"] == "db" and e["kind"] in kinds and e.get("relevant") and e["subject"].count(".") == 2:
            out.setdefault(e["subject"].upper(), e.get("attrs") or {})
    return dict(sorted(out.items()))


def types_sql(db: str, schemas) -> str:
    lits = ", ".join("'" + s.replace("'", "''") + "'" for s in sorted(schemas))
    return (f"select table_schema, table_name, column_name, data_type from {pg.q(db)}.information_schema.columns "
            f"where table_schema in ({lits}) order by table_schema, table_name, ordinal_position")


def column_types(tables: dict, meta) -> tuple[dict, list[str]]:
    """{table: {column: data_type}} in column order. db.jsonl has the types since discover_db keeps them;
    for older evidence, read INFORMATION_SCHEMA (metadata, through the read-only guard)."""
    out, need = {}, defaultdict(set)
    for fq, a in tables.items():
        if a.get("column_types"):
            ct = {c.upper(): t for c, t in a["column_types"].items()}
            out[fq] = {c.upper(): ct.get(c.upper()) for c in (a.get("columns") or ct)}
        else:
            need[fq.split(".")[0]].add(fq.split(".")[1])
    errors = []
    for db, schemas in sorted(need.items()):
        rows, err = meta(db).query(types_sql(db, schemas))
        if err:
            errors.append(f"{db}: {err}")
        found = defaultdict(dict)
        for r in rows:
            found[f"{db}.{r['table_schema']}.{r['table_name']}".upper()][str(r["column_name"]).upper()] = r.get("data_type")
        for fq, a in tables.items():
            if fq.split(".")[0] == db and fq not in out:
                # a column without a known type is opaque to the guard: it gets nulls only
                out[fq] = {c.upper(): found.get(fq, {}).get(c.upper()) for c in (a.get("columns") or found.get(fq, {}))}
    return out, errors


# ------------------------------------------------------------------ plan

def plan(policy: pg.Policy, tables: dict, prof: dict) -> tuple[list, list[dict]]:
    """The statements that need no result first: the table measures and the batch counts."""
    stmts, skipped = [], []
    above, pct = int(prof["sample"]["above_rows"]), int(prof["sample"]["percent"])
    for fq, attrs in tables.items():
        if policy.excluded(fq):
            skipped.append({"table": fq, "reason": "excluded in SCOPE.yml"})
            continue
        cols = list(policy.tables.get(fq) or {})
        if not cols:
            skipped.append({"table": fq, "reason": "no columns in the evidence"})
            continue
        sample = pct if int(attrs.get("row_count") or 0) > above else None
        hashable = sample is None and any(not policy.is_personal(c) for c in cols)
        for i in range(0, len(cols), pg.MAX_COLUMNS):
            tm = (("rows", "hash") if hashable else ("rows",)) if i == 0 else ()
            measures = tuple((c, tuple(sorted(m for m in policy.allowed(fq, c) if not (sample and m == "hash"))))
                             for c in cols[i:i + pg.MAX_COLUMNS])
            stmts.append(pg.table_statement(pg.TableSpec(fq, measures, tm, sample, i // pg.MAX_COLUMNS + 1), policy))
        for c in cols:
            if policy.is_batch(c) and not policy.is_personal(c) and pg.type_class(policy.tables[fq][c]) != "opaque":
                stmts.append(pg.batch_statement(pg.BatchSpec(fq, c), policy))
    return stmts, skipped


def plan_hash(stmts) -> str:
    return sha16("\n".join(pg.verify(s) for s in stmts).encode("utf-8"))


def pretty(sql: str) -> str:
    """One select item on each line, for the person who approves the plan."""
    items, buf, depth, sq, dq = [], "", 0, False, False
    for ch in sql:
        if ch == "'" and not dq:
            sq = not sq
        elif ch == '"' and not sq:
            dq = not dq
        elif not (sq or dq):
            depth += ch == "("
            depth -= ch == ")"
            if ch == "," and depth == 0:
                items.append(buf.strip())
                buf = ""
                continue
        buf += ch
    items.append(buf.strip())
    return ",\n       ".join(items)


def write_plan(ws, prof: dict, policy: pg.Policy, stmts, skipped, phash: str, tables: dict, type_errors) -> Path:
    tabs = sorted({s.spec.table for s in stmts})
    lines = [f"-- Data profile plan for {ws.system}. Written {dt.datetime.now().isoformat(timespec='seconds')} by profile_db.py --plan.",
             "-- Nothing was sent to the database. Every statement keeps aggregates only.",
             f"-- Value level: {policy.level}. Sensitivity: {policy.sensitivity}. Personal columns: {', '.join(policy.personal) or 'none'}.",
             f"-- Batch columns: {', '.join(policy.batch_columns) or 'none'}. Values shown: {', '.join(policy.allow_values) or 'none'}.",
             f"-- Tables: {len(tabs)} of {len(tables)}; {len(skipped)} skipped. Statements: {len(stmts)}.",
             f"-- Sampled: tables above {prof['sample']['above_rows']:,} rows in the metadata, at {prof['sample']['percent']}%.",
             "-- After these, the step sends follow-up statements that the guard also writes: a key test for each column",
             f"-- whose counts suggest a key (at most {KEYS_PER_TABLE} for each table), each set in profile.keys, and the top values",
             "-- of each allow_values column. The limit for all statements is profile.limits.max_statements.",
             "--",
             f"-- Plan hash: {phash}",
             "-- To approve: read the statements. Then set in SCOPE.yml, under profile:",
             f"--   enabled: true, approved_by, approved_on, approved_plan: {phash}, connection and role.",
             "-- If db.jsonl or SCOPE.yml changes, the hash changes, and the run stops until you approve again."]
    for e in type_errors:
        lines.append(f"-- Column types not read: {e}. Those columns get nulls only.")
    for s in skipped:
        lines.append(f"-- Skipped: {s['table']}: {s['reason']}")
    for i, s in enumerate(stmts, 1):
        part = f" (part {s.spec.part})" if s.kind == "table" and s.spec.part > 1 else ""
        what = f"batch counts by {s.spec.column}" if s.kind == "batch" else f"table measures{part}"
        lines += ["", f"-- {i}. {s.spec.table}: {what}", pretty(pg.verify(s)) + ";"]
    out = ws.path("profile_plan.sql")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


# ------------------------------------------------------------------ run

def check_approval(prof: dict, phash: str | None = None) -> None:
    """Without a hash: the approval fields are set. With a hash: the approved plan is this plan."""
    missing = [k for k in APPROVAL if not prof.get(k)]
    if missing:
        raise SystemExit(f"profile.enabled is true, but SCOPE.yml has no {', '.join(missing)}. The profile stops.")
    if phash is not None and str(prof["approved_plan"]) != phash:
        raise SystemExit(f"the plan changed since approval: approved {prof['approved_plan']}, now {phash}. "
                         "Run --plan again, read profile_plan.sql and approve the new hash.")


def check_role(db: session.Session, prof: dict) -> str:
    if db.checked:                              # session.open() already refused a role other than profile.role
        return db.role
    rows, err = db.query("select current_role() as role")     # an offline session: the role in the saved results
    role = str((rows[0] if rows else {}).get("role") or "")
    if err or role.upper() != str(prof["role"]).upper():
        raise SystemExit(f"the connection {prof['connection']} has the role {role or err!r}, not {prof['role']}. The profile stops.")
    return role


def num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None


def gaps_days(batches: list) -> dict | None:
    """Days between batches, if the batch column holds times."""
    ts = []
    for b in batches:
        try:
            ts.append(dt.datetime.fromisoformat(str(b).replace(" ", "T", 1)[:19]))
        except ValueError:
            return None
    ts = sorted(set(ts))
    d = [(b - a).total_seconds() / 86400 for a, b in zip(ts, ts[1:])]
    return {"min": round(min(d), 2), "median": round(statistics.median(d), 2), "max": round(max(d), 2)} if d else None


class Runner:
    """Sends guarded statements, within the statement limit, and keeps the time of each."""

    def __init__(self, db: session.Session, limit: int):
        self.db, self.limit, self.sent, self.seconds = db, limit, 0, defaultdict(float)

    def send(self, stmt):
        if self.sent >= self.limit:
            return None, "statement limit reached"
        self.sent += 1
        t0 = time.monotonic()
        rows, err = self.db.profile(stmt)
        self.seconds[stmt.spec.table] += time.monotonic() - t0
        return rows, err


def run(ws, prof: dict, policy: pg.Policy, tables: dict, stmts, skipped, db: session.Session, conn: str, log: EvidenceLog) -> dict:
    r = Runner(db, int(prof["limits"]["max_statements"]))
    tvals, cvals, errors, batches = defaultdict(dict), defaultdict(lambda: defaultdict(dict)), defaultdict(list), defaultdict(dict)
    sampled = {}
    for s in stmts:
        rows, err = r.send(s)
        if err:
            errors[s.spec.table].append(f"{s.kind}: {err}")
            continue
        if s.kind == "table":
            sampled[s.spec.table] = s.spec.sample_percent
            row = rows[0] if rows else {}
            for alias, (col, m) in s.aliases.items():
                (tvals[s.spec.table] if col is None else cvals[s.spec.table][col])[m] = row.get(alias)
        elif s.kind == "batch":
            batches[s.spec.table][s.spec.column] = [[str(x.get("batch")), num(x.get("n_rows"))] for x in rows]

    def loc(*parts):
        return f"{conn}:" + "#".join(parts)

    profiled = 0
    for fq, attrs in tables.items():
        if any(x["table"] == fq for x in skipped):
            continue
        if fq not in tvals:
            log.add(Evidence("db", "profile_error", fq, loc(fq), "; ".join(errors[fq]) or "no result", {"errors": errors[fq]}, True))
            continue
        profiled += 1
        n = num(tvals[fq].get("rows")) or 0
        pct = sampled.get(fq)
        cols = policy.tables[fq]
        personal = [c for c in cols if policy.is_personal(c)]
        h = tvals[fq].get("hash")
        log.add(Evidence("db", "profile_table", fq, loc(fq),
                         f"{n:,} rows" + (f" in a {pct}% sample" if pct else "") + f"; {len(cols)} columns" + ("; content hash kept" if h is not None else ""),
                         {"rows": n, "metadata_rows": attrs.get("row_count"), "sampled": bool(pct), "sample_percent": pct,
                          "content_hash": None if h is None else str(h), "hash_leaves_out": personal, "columns_profiled": len(cols),
                          "errors": errors[fq], "seconds": round(r.seconds[fq], 1)}, True))
        cands = []
        for c, t in cols.items():
            v = cvals[fq].get(c, {})
            nulls, distinct = num(v.get("nulls")), num(v.get("distinct"))
            pats = {m[2:]: num(x) for m, x in v.items() if m.startswith("p_")}
            a = {"data_type": t, "type_class": pg.type_class(t), "personal": c in personal, "nulls": nulls,
                 "null_rate": round(nulls / n, 4) if n and nulls is not None else None, "distinct_approx": distinct,
                 "min_len": num(v.get("min_len")), "max_len": num(v.get("max_len")), "blanks": num(v.get("blanks")),
                 "patterns": pats, "hash": None if v.get("hash") is None else str(v["hash"]), "sampled": bool(pct)}
            if "min" in v or "max" in v:
                a.update(min=v.get("min"), max=v.get("max"))
            log.add(Evidence("db", "profile_column", f"{fq}.{c}", loc(fq, c),
                             f"{nulls if nulls is not None else '?'} nulls of {n:,} rows; about {distinct if distinct is not None else '?'} distinct", a, True))
            if not pct and n and nulls == 0 and distinct is not None and distinct >= KEY_SHARE * n and a["type_class"] != "opaque":
                cands.append((distinct, c))
            if policy.may_show_values(c) and distinct is not None and distinct <= pg.MAX_DISTINCT_FOR_VALUES and a["type_class"] != "opaque":
                rows, err = r.send(pg.values_statement(pg.ValuesSpec(fq, c), policy))
                if err:
                    errors[fq].append(f"values {c}: {err}")
                else:
                    log.add(Evidence("db", "profile_values", f"{fq}.{c}", loc(fq, c, "values"), f"top {len(rows)} values of {c}",
                                     {"values": [[x.get("value"), num(x.get("n_rows"))] for x in rows]}, True))
        keys = [] if pct else ([((c,), "the counts suggest a key") for _, c in sorted(cands, reverse=True)[:KEYS_PER_TABLE]]
                               + [(tuple(k), "SCOPE.yml profile.keys") for k in ((prof.get("keys") or {}).get(fq) or [])])
        for kcols, basis in keys:       # a key is checked on all rows only, never on a sample
            kname = "+".join(kcols)
            try:
                stmt = pg.key_statement(pg.KeySpec(fq, kcols), policy)
            except pg.NotAllowed as e:
                errors[fq].append(f"key {kname}: {e}")
                continue
            rows, err = r.send(stmt)
            if err:
                errors[fq].append(f"key {kname}: {err}")
                continue
            k = rows[0] if rows else {}
            kr, kd, kn = num(k.get("n_rows")), num(k.get("n_distinct")), num(k.get("n_null"))
            if None in (kr, kd, kn):
                errors[fq].append(f"key {kname}: no counts in the result")
                continue
            unique = kd == kr and kn == 0
            log.add(Evidence("db", "profile_key", fq, loc(fq, kname),
                             f"{kname}: {kd:,} distinct of {kr:,} rows, {kn} with a null; {'unique' if unique else 'not unique'}",
                             {"columns": list(kcols), "rows": kr, "distinct": kd, "rows_with_null": kn, "unique": unique, "exact": True, "basis": basis}, True))
        for c, rows in batches[fq].items():
            if not rows:
                continue
            g = gaps_days([b for b, _ in rows]) if pg.type_class(cols[c]) == "time" else None
            log.add(Evidence("db", "profile_batch", fq, loc(fq, c, "batches"),
                             f"{len(rows)} newest batches by {c}; newest has {rows[0][1] or 0:,} rows",
                             {"column": c, "batches_shown": len(rows), "batches_approx": num(cvals[fq].get(c, {}).get("distinct")),
                              "newest": rows[0][0], "rows_by_batch": rows, "gap_days": g}, True))
    for x in skipped:
        log.add(Evidence("db", "profile_skipped", x["table"], loc(x["table"]), x["reason"], {"reason": x["reason"]}, True))
    return {"tables": len(tables), "profiled": profiled, "skipped": len(skipped), "statements": r.sent,
            "errors": sum(len(v) for v in errors.values()), "seconds": round(sum(r.seconds.values()), 1)}


# ------------------------------------------------------------------ main

def main(argv: list[str]) -> int:
    ws = workspace_from_args(argv)
    scope = ws.scope()
    prof = settings(scope)
    planning = "--plan" in argv
    if not planning and not prof.get("enabled"):
        print("profile: not enabled in SCOPE.yml, so nothing was profiled. Run with --plan to see the statements.")
        return 0
    offline = None
    if "--offline" in argv:
        offline = session.open({"connection": prof.get("connection")}, None,
                               offline=json.loads(Path(argv[argv.index("--offline") + 1]).read_text(encoding="utf-8")))

    if planning:
        # metadata only, with the discovery connection: the profile role is not needed to plan
        def meta(db):
            cfg = next((c for c in scope["databases"] if db.upper() in [d.upper() for d in c.get("databases", [])]), None)
            if cfg is None and offline is None:
                raise SystemExit(f"no connection in SCOPE.yml databases for {db}")
            return offline or session.open(cfg, ws.path("db_queries.log"))
    else:
        cfg = {"connection": prof.get("connection"), "client": prof.get("client", "connector"), "role": prof.get("role")}

        def meta(db):   # one session, with the statement timeout of the profile: session.open() keeps it
            return offline or session.open(cfg, ws.path("profile_queries.log"), timeout=int(prof["limits"]["statement_timeout_s"]))

    role = None
    if not planning:
        # the role check comes before any other statement on the profile connection
        check_approval(prof)
        role = check_role(meta(None), prof)
    tables = scoped_tables(ws, prof)
    types, type_errors = column_types(tables, meta)
    try:
        policy = pg.Policy.from_scope(prof, types)
    except pg.NotAllowed as e:
        raise SystemExit(f"profile: {e}")
    stmts, skipped = plan(policy, tables, prof)
    phash = plan_hash(stmts)

    if planning:
        out = write_plan(ws, prof, policy, stmts, skipped, phash, tables, type_errors)
        print(f"plan: {len({s.spec.table for s in stmts})} tables, {len(stmts)} statements, {len(skipped)} skipped; "
              f"hash {phash}. Nothing was sent. Read {out}")
        return 0

    check_approval(prof, phash)
    started = dt.datetime.now().isoformat(timespec="seconds")
    log = EvidenceLog(ws.path("evidence", "profile.jsonl"))
    res = run(ws, prof, policy, tables, stmts, skipped, meta(None), prof["connection"], log)
    log.add(Evidence("db", "profile_search", "profile", f"{prof['connection']}:profile",
                     f"{res['profiled']} of {res['tables']} tables profiled; {res['statements']} statements; {res['errors']} errors",
                     {**res, "connection": prof["connection"], "role": role, "approved_by": prof["approved_by"],
                      "approved_on": str(prof["approved_on"]), "approved_plan": phash, "values": policy.level,
                      "sensitivity": policy.sensitivity, "personal_columns": list(policy.personal), "offline": offline is not None,
                      "started": started, "finished": dt.datetime.now().isoformat(timespec="seconds"), "type_errors": type_errors}, True))
    log.write()
    print(f"profile: {res['profiled']} of {res['tables']} tables, {res['statements']} statements, {res['errors']} errors, "
          f"{res['seconds']} s; wrote {log.path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
