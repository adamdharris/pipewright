"""The legislation pipeline of the case study: the S3 landing, the dbt project on DuckDB, and the graph load.

The S3 and dbt tests need the example's own packages (boto3, moto, dbt-duckdb). Without them they are skipped.
The graph load is tested with a recording session, so no Neo4j server is needed.
"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

CASE = Path(__file__).resolve().parents[1] / "examples" / "legislation"
sys.path.insert(0, str(CASE / "pipeline"))
sys.path.insert(0, str(CASE / "graph"))
import load_neo4j  # noqa: E402
import parse  # noqa: E402

COUNTS = {"acts": 160, "provisions": 70, "citations": 424, "amendments": 107}


# ------------------------------------------------------------------ S3


def test_land_and_extract_through_a_bucket(tmp_path, monkeypatch):
    pytest.importorskip("moto")
    import boto3
    from moto import mock_aws
    import s3_steps
    monkeypatch.delenv("S3_ENDPOINT_URL", raising=False)
    for k, v in (("AWS_ACCESS_KEY_ID", "x"), ("AWS_SECRET_ACCESS_KEY", "x"), ("AWS_DEFAULT_REGION", "eu-west-2")):
        monkeypatch.setenv(k, v)
    with mock_aws():
        s3 = s3_steps.client()
        keys = s3_steps.land(s3, "test-landing")
        assert keys == ["raw/uk/ukpga-1978-30.xml", "raw/uk/ukpga-1978-30.effects-1.feed", "raw/qld/act-1992-026.xml"]
        head = s3.head_object(Bucket="test-landing", Key="raw/qld/act-1992-026.xml")
        assert head["Metadata"]["licence"] == "CC-BY-4.0"
        assert s3_steps.extract(s3, "test-landing", tmp_path) == COUNTS
        listed = {o["Key"] for o in boto3.client("s3").list_objects_v2(Bucket="test-landing", Prefix="extracted/")["Contents"]}
        assert listed == {f"extracted/{k}.jsonl" for k in COUNTS}
    direct = tmp_path / "direct"
    parse.write(parse.parse(CASE / "sample" / "manifest.yml"), direct)
    for k in COUNTS:                                    # the bucket round trip changes nothing
        assert (tmp_path / f"{k}.jsonl").read_bytes() == (direct / f"{k}.jsonl").read_bytes(), k


# ------------------------------------------------------------------ dbt


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The DuckDB file of a dbt build on the extracted sample."""
    pytest.importorskip("dbt.adapters.duckdb")
    tmp = tmp_path_factory.mktemp("dbt")
    parse.write(parse.parse(CASE / "sample" / "manifest.yml"), tmp / "extracted")
    db = tmp / "legislation.duckdb"
    env = {**os.environ, "LEGISLATION_EXTRACTED_DIR": str(tmp / "extracted"), "LEGISLATION_DUCKDB": str(db),
           "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
    p = subprocess.run([sys.executable, "-m", "dbt.cli.main", "build", "--project-dir", str(CASE / "dbt"),
                        "--profiles-dir", str(CASE / "dbt" / "local"), "--target-path", str(tmp / "target"), "--log-path", str(tmp / "logs")],
                       env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stdout[-3000:]
    assert not (CASE / "dbt" / "target").exists() and not (CASE / "dbt" / "logs").exists()
    return db


def test_dbt_builds_the_graph_marts_with_every_row(built):
    marts = load_neo4j.read_marts(built)
    assert {t: len(r) for t, r in marts.items()} == {"graph_act_nodes": COUNTS["acts"], "graph_provision_nodes": COUNTS["provisions"],
                                                      "graph_cites_edges": COUNTS["citations"], "graph_amends_edges": COUNTS["amendments"]}


def test_every_edge_of_the_marts_finds_its_nodes(built):
    """The loader MATCHes each end: a row whose node is missing would be dropped without an error."""
    m = load_neo4j.read_marts(built)
    acts, provisions = {a["uri"] for a in m["graph_act_nodes"]}, {p["uri"] for p in m["graph_provision_nodes"]}
    assert all(p["act_uri"] in acts for p in m["graph_provision_nodes"])
    assert all(c["from_uri"] in provisions and c["to_act_uri"] in acts for c in m["graph_cites_edges"])
    for a in m["graph_amends_edges"]:
        assert a["affecting_act_uri"] in acts
        assert a["target_uri"] in (provisions if a["target_is_provision"] else acts)


# ------------------------------------------------------------------ graph load


class Recorder:
    def __init__(self):
        self.calls = []

    def run(self, query, **params):
        self.calls.append((query, params.get("rows")))


def test_the_load_resets_the_graph_then_creates_nodes_before_edges():
    marts = {"graph_act_nodes": [{"uri": f"a{i}"} for i in range(3)],
             "graph_provision_nodes": [{"uri": f"p{i}", "act_uri": "a0"} for i in range(1200)],
             "graph_cites_edges": [], "graph_amends_edges": [{"id": "x"}]}
    rec = Recorder()
    ran = load_neo4j.load(rec, marts)
    queries = [q for q, _ in rec.calls]
    assert ran == len(rec.calls)
    assert queries[:3] == load_neo4j.CONSTRAINTS + [load_neo4j.RESET]       # the whole graph is deleted on each run
    order = [next(t for t, c in load_neo4j.STEPS if c == q) for q in queries[3:]]
    assert order == ["graph_act_nodes"] + ["graph_provision_nodes"] * 3 + ["graph_amends_edges"]   # 1200 rows in 500s
    assert sum(len(r) for q, r in rec.calls if r is not None) == 3 + 1200 + 1


def test_without_neo4j_the_load_is_written_to_a_file(built, tmp_path, monkeypatch):
    monkeypatch.delenv("NEO4J_URI", raising=False)
    out = tmp_path / "load.jsonl"
    assert load_neo4j.main(["--duckdb", str(built), "--cypher", str(out)]) == 0
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert rows[2]["cypher"] == load_neo4j.RESET
    assert sum(r["rows"] or 0 for r in rows) == sum(COUNTS.values())


# ------------------------------------------------------------------ the designed flaws


def test_the_current_pipeline_keeps_the_flaws_that_pipewright_should_find():
    """The example is a pipeline before modernisation: each flaw is here on purpose, in the form that the checks read."""
    dbt = CASE / "dbt"
    models = sorted((dbt / "models" / "source" / "legislation").glob("src_*.sql"))
    assert len(models) == 4
    for m in models:
        text = m.read_text(encoding="utf-8")
        assert re.search(r"config\(pre_hook=.*load_raw\(", text), m.name                      # load-in-model-hook
        assert re.search(r"select \* from \{\{ source\(", text), m.name                        # source-model-select-star
    macro = (dbt / "macros" / "load_raw.sql").read_text(encoding="utf-8")
    assert macro.index("macro load_raw") < macro.lower().index("copy into")                  # the load is in that macro
    assert not any("tests:" in f.read_text(encoding="utf-8") or "freshness" in f.read_text(encoding="utf-8")
                   for f in dbt.rglob("*.yml"))                                               # no-data-quality-controls
    assert not (dbt / "tests").exists()
    profiles = (dbt / "profiles.yml").read_text(encoding="utf-8")                             # single-environment:
    assert "database: RAW_DB" in profiles and "database: RAW_PROD_DB" in profiles             # prod is declared, never built
    tf = (CASE / "infra" / "main.tf").read_text(encoding="utf-8")
    policy = tf[tf.index('resource "aws_iam_role_policy"'):tf.index('resource "snowflake_storage_integration"')]
    assert '"s3:DeleteObject"' in policy and '"s3:PutObject"' in policy                        # landing-integration-writable
    assert load_neo4j.RESET.startswith("MATCH (n)") and "DETACH DELETE" in load_neo4j.RESET    # non-incremental-operations
