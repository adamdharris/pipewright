#!/usr/bin/env python3
"""Load the graph marts of the dbt project into Neo4j: acts, provisions, and the CITES and AMENDS relationships.

usage: load_neo4j.py [--duckdb <file>] [--cypher <file>]

Reads the four graph_* tables from the DuckDB file of the dbt project (LEGISLATION_DUCKDB, default
../.demo/legislation.duckdb). With NEO4J_URI set (and NEO4J_USER, NEO4J_PASSWORD), it loads Neo4j. Without it, or
with --cypher, it writes the statements and the number of rows of each to a file instead, so that you can see the
load with no database.

Each run deletes the whole legislation graph and creates it again.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DUCKDB = HERE.parent / ".demo" / "legislation.duckdb"
BATCH = 500

CONSTRAINTS = [
    "CREATE CONSTRAINT act_uri IF NOT EXISTS FOR (a:Act) REQUIRE a.uri IS UNIQUE",
    "CREATE CONSTRAINT provision_uri IF NOT EXISTS FOR (p:Provision) REQUIRE p.uri IS UNIQUE",
]
RESET = "MATCH (n) WHERE n:Act OR n:Provision DETACH DELETE n"
STEPS = [
    ("graph_act_nodes",
     "UNWIND $rows AS r CREATE (a:Act {uri: r.uri, jurisdiction: r.jurisdiction, title: r.title, year: r.year, "
     "number: r.number, in_sample: r.in_sample})"),
    ("graph_provision_nodes",
     "UNWIND $rows AS r MATCH (a:Act {uri: r.act_uri}) "
     "CREATE (a)-[:HAS_PROVISION]->(:Provision {uri: r.uri, jurisdiction: r.jurisdiction, number: r.number, "
     "heading: r.heading, text_sha256: r.text_sha256})"),
    ("graph_cites_edges",
     "UNWIND $rows AS r MATCH (p:Provision {uri: r.from_uri}) "
     "OPTIONAL MATCH (tp:Provision {uri: r.to_uri}) MATCH (ta:Act {uri: r.to_act_uri}) "
     "WITH p, r, coalesce(tp, ta) AS t CREATE (p)-[:CITES {via: r.via, to_uri: r.to_uri}]->(t)"),
    ("graph_amends_edges",
     "UNWIND $rows AS r MATCH (a:Act {uri: r.affecting_act_uri}) "
     "OPTIONAL MATCH (tp:Provision {uri: r.target_uri}) OPTIONAL MATCH (ta:Act {uri: r.target_uri}) "
     "WITH a, r, coalesce(tp, ta) AS t WHERE t IS NOT NULL "
     "CREATE (a)-[:AMENDS {id: r.id, type: r.type, affecting_uri: r.affecting_uri, affected_uri: r.affected_uri, "
     "applied: r.applied, in_force_date: r.in_force_date}]->(t)"),
]


def opt(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


def read_marts(path: Path) -> dict[str, list[dict]]:
    """The rows of each graph table, from the DuckDB file of the dbt project."""
    import duckdb
    con = duckdb.connect(str(path), read_only=True)
    try:
        out = {}
        for table, _ in STEPS:
            schema = con.execute("select table_schema from information_schema.tables where table_name = ?", [table]).fetchone()
            if not schema:
                raise SystemExit(f"No table {table} in {path}: run dbt build first")
            cur = con.execute(f'select * from "{schema[0]}"."{table}"')
            cols = [d[0] for d in cur.description]
            out[table] = [{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in zip(cols, row)} for row in cur.fetchall()]
        return out
    finally:
        con.close()


def statements(marts: dict[str, list[dict]]) -> list[tuple[str, list[dict] | None]]:
    """The statements of one load, in order, each with its batch of rows (None for a statement with no rows)."""
    out: list[tuple[str, list[dict] | None]] = [(c, None) for c in CONSTRAINTS] + [(RESET, None)]
    for table, cypher in STEPS:
        rows = marts[table]
        out += [(cypher, rows[i:i + BATCH]) for i in range(0, len(rows), BATCH)]
    return out


def load(session, marts: dict[str, list[dict]]) -> int:
    """Run the statements in a Neo4j session (or anything with .run(query, **params)). Returns how many ran."""
    n = 0
    for cypher, rows in statements(marts):
        session.run(cypher, rows=rows) if rows is not None else session.run(cypher)
        n += 1
    return n


def main(argv: list[str]) -> int:
    marts = read_marts(Path(opt(argv, "--duckdb") or os.environ.get("LEGISLATION_DUCKDB") or DEFAULT_DUCKDB))
    counts = {t: len(r) for t, r in marts.items()}
    uri = os.environ.get("NEO4J_URI")
    if uri and "--cypher" not in argv:
        from neo4j import GraphDatabase
        auth = (os.environ.get("NEO4J_USER", "neo4j"), os.environ.get("NEO4J_PASSWORD", ""))
        with GraphDatabase.driver(uri, auth=auth) as driver, driver.session() as session:
            ran = load(session, marts)
        print(f"loaded {uri}: {ran} statements; " + ", ".join(f"{n} {t}" for t, n in counts.items()))
        return 0
    out = Path(opt(argv, "--cypher") or HERE.parent / ".demo" / "load.cypher.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for cypher, rows in statements(marts):
            f.write(json.dumps({"cypher": cypher, "rows": len(rows) if rows is not None else None}) + "\n")
    print(f"NEO4J_URI is not set: wrote the load to {out}; " + ", ".join(f"{n} {t}" for t, n in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
