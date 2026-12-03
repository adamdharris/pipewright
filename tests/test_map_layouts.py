"""The Map layouts of the pipeline map (pipewright/layout.py): Layers, DAG and Overview of a lineage view and a target view,
and the layout and Focus state in the URL."""
import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipewright.layout import (back_edges, count_crossings, dag, layout, merges, order, overview_components,  # noqa: E402
                          overview_groups, ranks)
from mapjs import NODE, node_test  # noqa: E402


def node(i, typ="table", group="g", x=0, y=0, **kw):
    return {"id": i, "name": i, "type": typ, "group": group, "layer": "transform", "col": "transform", "status": "exists",
            "x": x, "y": y, "w": 230, "h": 26, **kw}


def edge(a, b, kind="reads"):
    return {"from": a, "to": b, "kind": kind, "confidence": "observed"}


def test_ranks_are_the_longest_path_from_the_inputs():
    # Fails when a rank is the shortest path: c is two steps from a by b, and one step by the short cut
    r, back = ranks(["a", "b", "c", "d"], [("a", "b"), ("b", "c"), ("a", "c"), ("d", "c")])
    assert r == {"a": 0, "b": 1, "c": 2, "d": 0} and not back


def test_a_cycle_is_broken_at_its_back_edge_and_the_edge_is_marked():
    # Fails when a cycle loops for ever, or when the edge that closes it is not found
    assert back_edges(["a", "b", "c"], [("a", "b"), ("b", "c"), ("c", "a")]) == {("c", "a")}
    r, back = ranks(["a", "b", "c"], [("a", "b"), ("b", "c"), ("c", "a")])
    assert r == {"a": 0, "b": 1, "c": 2} and back == {("c", "a")}


def test_the_order_finds_the_order_with_no_crossing_and_never_adds_crossings():
    # Fails when the sweeps do not move a node to the mean place of its neighbours
    best, before, after = order([["a", "b"], ["d", "c"]], [("a", "c"), ("b", "d")])
    assert (before, after) == (1, 0) and best == [["a", "b"], ["c", "d"]]
    assert count_crossings(best, [("a", "c"), ("b", "d")]) == 0
    # Fails when a pass that makes more crossings is kept: the start has none
    layers = [["a", "b", "c"], ["x", "y", "z"], ["p", "q"]]
    segs = [("a", "x"), ("b", "y"), ("c", "z"), ("x", "p"), ("z", "q"), ("y", "q")]
    best, before, after = order(layers, segs)
    assert before == 0 and after == 0 and count_crossings(best, segs) == 0
    # Fails when the result has more crossings than the start, on a graph with many crossings
    layers = [list("abcdef"), list("uvwxyz")]
    segs = [("a", "z"), ("b", "y"), ("c", "x"), ("d", "w"), ("e", "v"), ("f", "u"), ("a", "u"), ("f", "z")]
    best, before, after = order(layers, segs)
    assert after <= before and after == count_crossings(best, segs) and after < before


def test_the_nodes_of_a_group_stay_together_in_a_rank():
    # Fails when a band would be split in two, so that two bands of one group overlap other boxes
    best, _, _ = order([["a", "b"], ["m1", "o", "m2"]], [("a", "m1"), ("b", "o"), ("a", "m2")], {"m1": "G", "m2": "G", "o": "H"})
    r = best[1]
    assert abs(r.index("m1") - r.index("m2")) == 1


def test_an_operation_that_writes_one_object_is_merged_with_it():
    nodes = [node("op1", "operation"), node("t1"), node("op2", "operation"), node("t2"), node("t3"),
             node("op3", "operation"), node("op4", "operation"), node("t4"), node("op5", "operation")]
    edges = [edge("op1", "t1", "writes"), edge("op2", "t2", "writes"), edge("op2", "t3", "writes"),
             edge("op3", "t4", "writes"), edge("op4", "t4", "writes"), edge("t1", "op5")]
    # Fails when an operation with two outputs (op2), an object with two writers (op3, op4) or an operation
    # with no output (op5) is merged
    assert merges(nodes, edges) == {"op1": "t1"}


def view():
    """src -> load -> raw -> build -> t -> v, raw -> v (long), check <-> build (a cycle), and an integration that load uses."""
    nodes = [node("src", "stage", "files", y=0), node("load", "operation", "ops", y=0), node("raw", group="RAW", y=0),
             node("build", "operation", "ops", y=40), node("t", group="INT", y=40), node("v", "view", "DW", y=0),
             node("ck", group="INT", y=80), node("integ", "integration", "other", y=200), node("lone", group="other", y=300)]
    edges = [edge("src", "load"), edge("load", "raw", "writes"), edge("raw", "build"), edge("build", "t", "writes"),
             edge("t", "v"), edge("raw", "v"), edge("ck", "build"), edge("build", "ck", "writes"), edge("load", "integ", "uses")]
    return nodes, edges


def overlaps(rects):
    """The pairs of boxes (id, x, y, w, h) that overlap."""
    rs = list(rects)
    return [(a[0], b[0]) for i, a in enumerate(rs) for b in rs[i + 1:]
            if a[1] < b[1] + b[3] and b[1] < a[1] + a[3] and a[2] < b[2] + b[4] and b[2] < a[2] + a[4]]


def boxes(nodes):
    return [(n["id"], n["x"], n["y"], n["w"], n["h"]) for n in nodes]


def dag_boxes(L, nodes):
    """The boxes of a DAG layout: a box has the size of its node in Layers."""
    by = {n["id"]: n for n in nodes}
    return [(i, p[0], p[1], by[i]["w"], by[i]["h"]) for i, p in L["pos"].items()]


def test_the_dag_merges_ranks_and_routes_the_long_relations():
    nodes, edges = view()
    L = dag(nodes, edges, [{"label": "transform", "x": 0}])
    # load writes only raw: one box named raw; build writes t and ck: it stays apart
    assert L["alias"] == {"load": "raw"} and L["merge"] == {"raw": "load"}
    assert "load" not in L["pos"] and "build" in L["pos"]
    x = {i: p[0] // 300 for i, p in L["pos"].items()}
    assert x["src"] == 0 and x["raw"] == 1 and x["build"] == 2 and x["t"] == 3 and x["v"] == 4
    assert x["integ"] == 2   # an access relation does not rank: the box goes next to its neighbour
    # Fails when a box sits on another box, or a long relation has no point in the ranks between
    assert not overlaps(dag_boxes(L, nodes))
    long = next(e for e in L["edges"] if (e["from"], e["to"]) == ("raw", "v"))
    assert [p[0] for p in long["via"]] == [600, 830, 900, 1130]
    # build -> ck -> build is a cycle: one of its relations is marked and drawn backwards
    assert sum(1 for e in L["edges"] if e.get("back")) == 1
    # the merged operation keeps its reads: src is read by the raw box
    assert any((e["from"], e["to"]) == ("src", "raw") for e in L["edges"])
    # the curved back edge goes around below the boxes, so no curved line crosses
    assert L["crossings"] == 0 and L["heads"][0]["draw"] is False


def test_a_target_component_with_models_is_a_band_and_one_with_no_model_keeps_a_box():
    comps = [node("c-raw", "component", "raw", y=0), node("c-int", "component", "INT comp", y=40), node("c-graph", "component", "serve", y=80)]
    ops = [node("op:a", "operation", "INT comp", y=40, component="c-int"), node("m:a", group="INT comp", y=40, component="c-int"),
           node("op:b", "operation", "INT comp", y=80, component="c-int"), node("m:b", group="INT comp", y=80, component="c-int"),
           node("in:s", "dbt_input", "dbt sources", y=200)]
    edges = [edge("c-raw", "c-int", "flow"), edge("c-int", "c-graph", "flow"), edge("op:a", "m:a", "writes"), edge("op:b", "m:b", "writes"),
             edge("m:a", "op:b"), edge("in:s", "op:a")]
    L = dag(comps + ops, edges, [], target=True)
    assert "c-int" not in L["pos"] and L["members"] == {"c-int": ["m:a", "m:b"]}
    x = {i: p[0] // 300 for i, p in L["pos"].items()}
    # Fails when the flow from raw does not rank the band after raw, or the input stays far left of its reader
    assert x == {"c-raw": 0, "in:s": 0, "m:a": 1, "m:b": 2, "c-graph": 3}
    flows = {(e["from"], e["to"]) for e in L["edges"] if e["kind"] == "flow"}
    assert flows == {("c-raw", "m:a"), ("m:b", "c-graph")}
    assert {b["label"] for b in L["groups"]} == {"raw", "INT comp", "dbt sources", "serve"}


def test_a_task_chain_keeps_its_order_and_a_user_with_no_relation_stays_with_its_band():
    # catches: LEG_PUBLISH at rank 0 because LEG_BUILD had no rank yet when it was placed, and a service user with no
    # relation at the far left, away from the other boxes of its component
    comps = [node("c-raw", "component", "raw", y=0), node("c-orc", "component", "Orchestration", y=200)]
    boxes = [node("op:load", "operation", "INT comp", y=40), node("m:raw", group="INT comp", y=40),
             node("op:b", "operation", "INT comp", y=80), node("m:b", group="INT comp", y=80)]
    tasks = [node(t, "task", "Orchestration", y=200 + k, component="c-orc", tool="terraform")
             for k, t in enumerate(["publish", "user", "build", "run"])]    # Layers order: not the run order
    tasks[1]["type"] = "user"
    edges = [edge("op:load", "m:raw", "writes"), edge("m:raw", "op:b"), edge("op:b", "m:b", "writes"),
             edge("run", "op:load", "runs"), edge("run", "build", "runs"), edge("build", "op:b", "runs"), edge("build", "publish", "runs")]
    L = dag(comps + boxes + tasks, edges, [], target=True)
    x = {i: p[0] // 300 for i, p in L["pos"].items()}
    assert x["run"] < x["build"] < x["publish"]
    assert x["user"] == max(x["run"], x["build"], x["publish"])
    assert not any(e.get("back") for e in L["edges"])


def test_the_overview_adds_up_the_relations_between_groups():
    nodes, edges = view()
    for n in nodes:
        n["col"] = "ops" if n["type"] == "operation" else "objs"
    ov = overview_groups(nodes, edges, [{"label": "ops", "x": 0}, {"label": "objs", "x": 300}])
    names = {b["id"]: b["name"] for b in ov["nodes"]}
    assert names["grp:ops|ops"] == "2 · ops" and ov["alias"]["build"] == "grp:ops|ops"
    w = next(e for e in ov["edges"] if (e["from"], e["to"], e["kind"]) == ("grp:ops|ops", "grp:objs|INT", "writes"))
    assert w["n"] == 2   # build writes t and ck
    assert next(b for b in ov["nodes"] if b["id"] == "grp:ops|ops")["fill_type"] == "operation"


def test_the_target_overview_shows_only_the_components_and_their_flows():
    comps = [node("a", "component", "raw", col="raw"), node("b", "component", "x", col="transform · operations")]
    nodes = comps + [node("op", "operation", "x", component="b", col="transform · operations")]
    ov = overview_components(nodes, [edge("a", "b", "flow"), edge("op", "b", "reads")],
                            [{"label": "raw", "x": 0}, {"label": "transform · operations", "x": 300}, {"label": "transform", "x": 600}])
    assert [n["id"] for n in ov["nodes"]] == ["a", "b"] and [(e["from"], e["to"]) for e in ov["edges"]] == [("a", "b")]
    assert [h["text"] for h in ov["heads"]] == ["raw", "transform"]


def test_the_target_overview_rolls_up_the_objects_of_a_component():
    # Fails when the Overview drops a relation of a dbt or Terraform object (the task graph that runs a component),
    # or when a component box does not count its objects by kind
    heads = [{"label": "raw", "x": 0}, {"label": "orch", "x": 300}, {"label": "transform", "x": 600}]
    nodes = [node("raw", "component", "raw", col="raw"), node("orch", "component", "o", col="orch"),
             node("dbt", "component", "t", col="transform"),
             node("task1", "task", "o", component="orch", col="orch", tool="terraform"),
             node("task2", "task", "o", component="orch", col="orch", tool="terraform"),
             node("op", "operation", "t", component="dbt", col="transform")]
    ov = overview_components(nodes, [edge("task1", "dbt", "runs"), edge("task2", "op", "runs"), edge("task1", "task2", "runs"),
                                     edge("raw", "dbt", "flow")], heads)
    box = {n["id"]: n for n in ov["nodes"]}
    assert box["orch"]["parts"] == {"terraform": 2} and box["dbt"]["parts"] == {"dbt": 1} and "parts" not in box["raw"]
    assert box["orch"]["h"] > box["raw"]["h"]   # a second line for the counts
    runs = [e for e in ov["edges"] if e["kind"] == "runs"]
    assert [(e["from"], e["to"], e.get("n", 1)) for e in runs] == [("orch", "dbt", 2)]   # the task chain inside orch is not a relation
    assert ov["alias"] == {"task1": "orch", "task2": "orch", "op": "dbt"}


def lineage_view():
    """view() as a lineage view: the layers of its nodes, and MAP's layer order."""
    nodes, edges = view()
    layer = {"src": "landing", "load": "raw", "raw": "raw", "build": "transform", "t": "transform", "ck": "transform",
             "v": "serve", "integ": "other", "lone": "other"}
    for n in nodes:
        n["layer"] = layer[n["id"]]
        for k in ("x", "y", "w", "h", "col"):
            del n[k]
    return {"view": "lineage", "layers": ["landing", "raw", "transform", "serve", "other"], "nodes": nodes, "edges": edges}


def target_view():
    """A target view: components with no object, a component with dbt models (and an input), and a component with
    Terraform tasks, with the stated flows of TARGET.yml."""
    def t(i, typ, layer, group, **kw):
        return {"id": i, "name": i, "type": typ, "layer": layer, "group": group, "status": "proposed", **kw}
    nodes = [t("c-raw", "component", "raw", "raw"), t("c-orc", "component", "raw", "Orchestration", head=True),
             t("c-int", "component", "transform", "INT comp", head=True), t("c-serve", "component", "serve", "serve"),
             t("op:b", "operation", "transform", "INT comp", component="c-int", model="b", refs=["a"]),
             t("op:a", "operation", "transform", "INT comp", component="c-int", model="a", refs=[]),
             t("m:a", "table", "transform", "INT comp", component="c-int"), t("m:b", "table", "transform", "INT comp", component="c-int"),
             t("in:s", "dbt_input", "transform", "dbt sources"),
             t("task2", "task", "raw", "Orchestration", component="c-orc", tool="terraform", seq=1),
             t("task1", "task", "raw", "Orchestration", component="c-orc", tool="terraform", seq=0)]
    flows = [edge("c-raw", "c-int", "flow"), edge("c-int", "c-serve", "flow")]
    edges = flows + [edge("op:a", "m:a", "writes"), edge("m:a", "op:b"), edge("op:b", "m:b", "writes"), edge("in:s", "op:a"),
                     edge("task1", "op:a", "runs"), edge("task1", "task2", "runs")]
    return {"view": "target", "layers": ["raw", "transform", "serve"], "nodes": nodes, "edges": edges, "flows": flows}


@pytest.mark.parametrize("make", [lineage_view, target_view])
def test_layout_changes_nothing_in_the_view_and_returns_the_three_layouts(make):
    # Fails when a layout moves a node or changes a relation of the view that the caller holds
    v = make()
    before = copy.deepcopy(v)
    out = layout(v)
    assert v == before
    assert set(out) == {"nodes", "edges", "groups", "heads", "layouts"} and set(out["layouts"]) == {"layers", "dag", "overview"}
    assert [n["id"] for n in out["nodes"]] == [n["id"] for n in v["nodes"]] and out["edges"] is v["edges"]


@pytest.mark.parametrize("make", [lineage_view, target_view])
def test_no_two_boxes_overlap_in_any_layout(make):
    # Fails when two boxes of Layers, DAG or Overview sit on each other, in a lineage view or a target view
    out = layout(make())
    assert not overlaps(boxes(out["nodes"]))
    assert not overlaps(dag_boxes(out["layouts"]["dag"], out["nodes"]))
    assert not overlaps(boxes(out["layouts"]["overview"]["nodes"]))


def test_the_lineage_layers_put_the_operations_of_a_layer_before_its_objects():
    out = layout(lineage_view())
    assert [h["label"] for h in out["heads"]] == ["landing", "raw · operations", "raw", "transform · operations", "transform", "serve", "other"]
    col = {n["id"]: n["col"] for n in out["nodes"]}
    assert col["load"] == "raw · operations" and col["raw"] == "raw" and col["build"] == "transform · operations"
    x = [h["x"] for h in out["heads"]]
    assert x == sorted(x) and len(set(x)) == len(x)


def test_the_target_layers_put_each_model_on_the_row_of_its_operation_in_ref_order():
    # Fails when the operations of a group are not in ref order (a before b, which refs it), when a model leaves the
    # row of the operation that writes it, or when the Terraform tasks are not under their component in seq order
    out = layout(target_view())
    assert [h["label"] for h in out["heads"]] == ["raw", "transform · operations", "transform", "serve"]
    n = {x["id"]: x for x in out["nodes"]}
    assert n["op:a"]["y"] < n["op:b"]["y"] and n["m:a"]["y"] == n["op:a"]["y"] and n["m:b"]["y"] == n["op:b"]["y"]
    assert n["op:a"]["col"] == "transform · operations" and n["m:a"]["col"] == "transform"
    assert n["c-orc"]["y"] < n["task1"]["y"] < n["task2"]["y"]
    # the group of a component that a stated flow ranks first comes first in its layer
    assert n["c-raw"]["y"] < n["c-orc"]["y"]


URL_TESTS = r"""
const test = require("node:test"), assert = require("node:assert/strict");
const M = require("./state.js");
test("the layout and the Focus toggle go in the URL, and an old URL still opens Layers", () => {
  const st = {view: "target", scope: null, hidden: new Set(), layout: "dag", focus: true, hops: 2};
  assert.equal(M.encodeState(st), "#target&layout=dag&focusmode=1&hops=2");
  assert.deepEqual(M.decodeState("#target&layout=dag&focusmode=1&hops=2"), st);
  assert.equal(M.encodeState({view: "current", scope: null, hidden: new Set(), layout: "layers", focus: false, hops: "all"}), "#current");
  assert.equal(M.decodeState("#current").layout, undefined);
  assert.equal(M.decodeState("#current&layout=nonsense").layout, undefined);
  // "focus=<id>" stays the exploration "Focus on this node"
  assert.deepEqual(M.decodeState("#current&layout=dag&focus=op%3Ax").scope, {op: "focus", id: "op:x", depth: "all", access: false});
});
"""


@pytest.mark.skipif(not NODE, reason="Node.js is not installed")
def test_the_url_keeps_the_layout_and_the_focus(tmp_path):
    node_test(tmp_path, URL_TESTS)
