"""A content path follows one column from the landing to its last tables, and reads no table content."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.contentpaths import content_paths  # noqa: E402


def test_the_path_follows_the_column_and_lists_where_it_leaves():
    n = lambda i, t, fq=None: {"id": i, "type": t, "name": i, "fq": fq}  # noqa: E731
    nodes = [n("loc", "external_location"), n("stage", "stage", "D.S.STAGE"), n("load", "operation"), n("raw", "table", "D.R.RAW"),
             n("b1", "operation"), n("stg", "table", "D.S.STG"), n("b2", "operation"), n("dw", "table", "D.W.DW"),
             n("b3", "operation"), n("other", "table", "D.W.OTHER"), n("graph", "external_system"), n("b4", "operation"), n("viagraph", "table", "D.W.G")]
    e = lambda a, b: {"from": a, "to": b, "kind": "writes"}  # noqa: E731
    edges = [e("loc", "stage"), e("stage", "load"), e("load", "raw"), e("raw", "b1"), e("b1", "stg"), e("stg", "b2"), e("b2", "dw"),
             e("dw", "b3"), e("b3", "other"), e("dw", "graph"), e("graph", "b4"), e("b4", "viagraph")]
    schemas = {"D.R.RAW": {"columns": ["XML"]}, "D.S.STG": {"columns": ["CLAUSE_TEXT"]}, "D.W.DW": {"columns": ["clause_text"]},
               "D.W.OTHER": {"columns": ["X"]}, "D.W.G": {"columns": ["CLAUSE_TEXT"]}}
    (p,) = content_paths(nodes, edges, schemas, [{"column": "CLAUSE_TEXT"}])
    assert p["carriers"] == ["stg", "dw"]                 # the route through the external system does not count
    assert p["ends"] == ["dw"] and p["readers"] == ["b3"]
    assert p["steps"] == ["loc", "stage", "load", "raw", "b1", "stg", "b2", "dw"]
    assert "graph" not in p["nodes"] and "viagraph" not in p["nodes"]


def test_no_path_without_the_column():
    assert content_paths([{"id": "loc", "type": "external_location", "name": "loc"}], [], {}, [{"column": "CLAUSE_TEXT"}]) == []
