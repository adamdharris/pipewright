"""The Layers layout of the pipeline map must not overlap nodes, and a path must have at least two steps."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.layout import layout  # noqa: E402
from pipewright.mapview import name_paths, paths, trace_paths  # noqa: E402


def n(i, layer, typ="table"):
    return {"id": i, "name": i, "type": typ, "layer": layer, "group": layer}


NODES = [n("loc", "landing", "external_location"), n("op", "raw", "operation"), n("t1", "raw"), n("t2", "raw"), n("v", "serve", "view"), n("lone", "consume", "code_file")]
EDGES = [{"from": "loc", "to": "op", "kind": "reads"}, {"from": "op", "to": "t1", "kind": "writes"}, {"from": "op", "to": "t2", "kind": "writes"},
         {"from": "t1", "to": "v", "kind": "reads"}]


def test_nodes_in_a_column_do_not_overlap():
    nodes = layout({"view": "lineage", "layers": ["landing", "raw", "serve", "consume"], "nodes": [dict(x, status="exists") for x in NODES],
                    "edges": [dict(e, confidence="observed") for e in EDGES]})["nodes"]
    by_col = {}
    for x in nodes:
        by_col.setdefault(x["x"], []).append((x["y"], x["y"] + x["h"]))
    for spans in by_col.values():
        spans.sort()
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:]))


def test_paths_run_from_a_root_to_a_sink_and_skip_single_nodes():
    assert paths([dict(x) for x in NODES], EDGES) == [["loc", "op", "t1", "v"]]


def test_paths_to_the_same_place_merge_and_take_the_name_from_the_target():
    nodes = [dict(x, moves=[]) for x in NODES] + [dict(n("v2", "serve", "view"), moves=[])]
    for x in nodes:
        if x["id"] in ("v", "v2"):
            x["moves"] = ["tn-out"]
        if x["id"] == "loc":
            x["moves"] = ["tn-in"]
    tn = [{"id": "tn-in", "label": "export files", "layer": "landing"}, {"id": "tn-out", "label": "search views", "layer": "serve"}]
    raw = [["loc", "op", "t1", "v"], ["loc", "op", "t2", "v2"]]
    out = name_paths(raw, nodes, tn, [])
    assert len(out) == 1 and out[0]["name"] == "From the export files to the search views" and len(out[0]["ends"]) == 2
    named = name_paths(raw, nodes, tn, [{"ends_at": "tn-out", "name": "Design data to search", "why": "w"}])
    assert named[0]["name"] == "Design data to search" and named[0]["named_in_target"]


def test_a_trace_is_a_path_of_the_map_in_the_order_of_its_layout():
    laid = [{"id": "a", "x": 2, "y": 0}, {"id": "b", "x": 1, "y": 5}, {"id": "c", "x": 1, "y": 1}]
    found = [{"id": "obj-1", "name": "X", "route": ["a", "b", "c"], "groups": {"Raw tables": ["a", "c"]},
              "runs": [{"result": "failed"}, {"result": "passed"}], "checks": []},
             {"id": "obj-2", "name": "Y", "route": [], "groups": {}, "runs": [], "checks": []}]
    p, q = trace_paths(found, laid, "https://app.snowflake.com/r/a/#/workspaces")
    assert (p["label"], p["name"], q["label"]) == ("Trace: X (passed)", "Trace: X", "Trace: Y (not run)")   # the last run
    assert p["nodes"] == ["c", "b", "a"] and p["trace"]["groups"] == {"Raw tables": ["c", "a"]}
    assert p["trace"]["home"].endswith("#/workspaces") and "route" not in p["trace"] and "name" not in p["trace"]


def test_page_data_has_routes_for_trace():
    """The panel cannot show the routes."""
    laid = [{"id": "a", "x": 1, "y": 1}]
    found = [{"id": "obj-1", "name": "X", "route": ["a"], "groups": {}, "runs": [], "checks": [],
              "routes": [{"path": "p.xml", "tables": ["T"], "result": "routed"}],
              "walk": {"routes": [{"path": "p.xml", "tables": ["T"], "result": "routed"}]}}]
    p, = trace_paths(found, laid)
    assert "routes" in p["trace"]
    assert p["trace"]["routes"] == [{"path": "p.xml", "tables": ["T"], "result": "routed"}]
