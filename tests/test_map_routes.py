"""The orthogonal routes of the relations of the pipeline map (pipewright/route.py), in each layout."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.layout import dag, line_crossings  # noqa: E402
from pipewright.route import MIN_TRACK, overlaps, route  # noqa: E402
from render_topology_html import CSS  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mapjs import js  # noqa: E402


def box(x, y):
    return {"x": x, "y": y, "w": 230, "h": 26}


def edge(a, b, kind="reads", **kw):
    return {"from": a, "to": b, "kind": kind, "confidence": "observed", **kw}


def segments(pts):
    return list(zip(pts, pts[1:]))


def test_each_route_leaves_the_right_side_and_enters_the_left_side_with_right_angles():
    # Fails when a line is a curve or a diagonal, or attaches to the wrong side of a box
    boxes = {"a": box(0, 0), "b": box(300, 120), "c": box(600, 40), "d": box(0, 200)}
    edges = [edge("a", "b"), edge("a", "c"), edge("b", "d")]   # b -> d goes back to the first column
    for e, r in zip(edges, route(boxes, edges, [])[0]):
        pts, a, b = r["pts"], boxes[e["from"]], boxes[e["to"]]
        assert all(p[0] == q[0] or p[1] == q[1] for p, q in segments(pts))
        assert pts[0][0] == a["x"] + 230 and a["y"] < pts[0][1] < a["y"] + 26 and pts[1][0] > pts[0][0]
        assert pts[-1][0] == b["x"] - 2 and b["y"] < pts[-1][1] < b["y"] + 26 and pts[-2][0] < pts[-1][0]


def test_two_lines_in_one_gap_do_not_lie_on_one_track_and_do_not_cross_without_need():
    # a1 -> b1 and a2 -> b2 both go down. Fails when their vertical parts share an x (one line on top of the other),
    # or when the order of the tracks makes them cross
    boxes = {"a1": box(0, 0), "a2": box(0, 40), "b1": box(300, 200), "b2": box(300, 240)}
    edges = [edge("a1", "b1"), edge("a2", "b2")]
    rs = route(boxes, edges, [])[0]
    xs = [r["pts"][1][0] for r in rs]
    assert abs(xs[0] - xs[1]) >= MIN_TRACK
    assert line_crossings([r["pts"] for r in rs]) == 0


def test_the_lines_of_one_source_share_a_trunk_and_the_lines_into_one_target_share_its_entry():
    # Fails when one source gets a track for each target, or the lines into one target get a track each (more lines)
    boxes = {"s": box(0, 100), "t1": box(300, 0), "t2": box(300, 200), "u": box(0, 300), "w": box(0, 400)}
    edges = [edge("s", "t1"), edge("s", "t2"), edge("u", "t2"), edge("w", "t2")]
    rs = route(boxes, edges, [])[0]
    assert rs[0]["pts"][0] == rs[1]["pts"][0] and rs[0]["pts"][1][1] == rs[1]["pts"][1][1]   # one exit, one stub
    assert rs[1]["pts"][-1] == rs[2]["pts"][-1] == rs[3]["pts"][-1]
    assert rs[1]["pts"][-2][0] == rs[2]["pts"][-2][0] == rs[3]["pts"][-2][0]   # one track into t2


def fan_view():
    # three columns: fan-out from s0 and s1, fan-in into t1 and u, two lines over the middle column, a same-column line
    boxes = {f"s{i}": box(0, i * 32) for i in range(5)} | {f"t{i}": box(300, i * 32 + 8) for i in range(5)} | {"u": box(600, 40)}
    edges = [edge("s0", f"t{i}") for i in range(5)] + [edge("s1", f"t{i}", "writes") for i in (0, 2, 4)]
    edges += [edge(f"s{i}", "t1", "writes") for i in (2, 3, 4)] + [edge(f"t{i}", "u") for i in range(5)]
    edges += [edge("s2", "u"), edge("s4", "u", "writes"), edge("t3", "t0", "runs"), edge("s3", "t3")]
    return boxes, edges


def test_no_two_lines_lie_on_one_line_except_a_trunk_of_one_source_or_one_target():
    # Fails when two relations that share neither source nor target have parallel segments nearer than MIN_TRACK
    # (one on top of the other) in a fan-in and fan-out graph
    boxes, edges = fan_view()
    rects = [{"x": -8, "y": -24, "w": 246, "h": 200}, {"x": 292, "y": -16, "w": 246, "h": 200}, {"x": 592, "y": 16, "w": 246, "h": 60}]
    rs, _ = route(boxes, edges, rects)
    assert all(rs) and overlaps(edges, rs) == []
    assert all(p[0] == q[0] or p[1] == q[1] for r in rs for p, q in segments(r["pts"]))
    # a segment of two lines is shared only by a trunk: here the 5 lines into u enter at one point
    assert len({tuple(rs[k]["pts"][-1]) for k, e in enumerate(edges) if e["to"] == "u" and e["kind"] == "reads"}) == 1


def test_the_overlap_check_finds_two_lines_on_one_line():
    # Fails when the check misses two relations of different sources and targets on one vertical line
    edges = [edge("a", "b"), edge("c", "d")]
    rs = [{"pts": [[0, 0], [50, 0], [50, 100], [100, 100]]}, {"pts": [[0, 40], [52, 40], [52, 140], [100, 140]]}]
    assert overlaps(edges, rs) == [(0, 1)]


def test_a_line_in_one_layer_stays_in_the_gap_and_only_a_back_line_goes_to_the_top_lane():
    # Layers: an operation column and the object column of the same layer. Fails when the object -> operation line
    # (an operation reads an object of its own layer) loops around a group instead of a short link from the left side
    # of the object to the right side of the operation, or when a line back to an earlier layer is not on a lane above
    lay = {"op": ("raw", 0, 40), "tbl": ("raw", 300, 0), "tbl2": ("raw", 300, 64), "op2": ("transform", 600, 0)}
    boxes = {k: {**box(x, y), "layer": layer} for k, (layer, x, y) in lay.items()}
    edges = [edge("op", "tbl", "writes"), edge("tbl", "op"), edge("tbl2", "op"), edge("tbl", "op2"), edge("op2", "op", "writes")]
    rects = [{"x": -8, "y": 16, "w": 246, "h": 60}, {"x": 292, "y": -24, "w": 246, "h": 124}, {"x": 592, "y": -24, "w": 246, "h": 60}]
    rs, _ = route(boxes, edges, rects)
    for k in (1, 2):
        pts = rs[k]["pts"]
        assert not rs[k]["loop"]
        assert pts[0][0] == 300 and pts[-1][0] == 232   # out of the left side of the object, into the right side of the op
        assert all(230 < p[0] <= 300 for p in pts) and all(p[0] == q[0] or p[1] == q[1] for p, q in segments(pts))
    assert rs[1]["pts"][-1] == rs[2]["pts"][-1]   # the reads of one operation share its entry
    back = rs[4]
    assert back["loop"] and back["up"] and back["lane"] < min(b["y"] for b in boxes.values()) - 24
    assert not any(r.get("up") for r in rs[:4])
    assert overlaps(edges, rs) == []


def test_a_narrow_gap_with_many_tracks_moves_the_columns_on_its_right():
    # 20 lines that overlap in height need 20 tracks; the gap of 54 px holds 12. Fails when tracks are nearer than
    # MIN_TRACK, when the lines do not end at the moved column, or when the boxes of the layout move (the curved
    # lines keep the places of the layout)
    boxes = {f"a{i}": box(0, i * 32) for i in range(20)} | {f"b{i}": box(300, 1000 + i * 32) for i in range(20)}
    rects = [{"x": 292, "y": 990, "w": 246, "h": 700}]
    rs, shift = route(boxes, [edge(f"a{i}", f"b{i}") for i in range(20)], rects)
    xs = sorted({r["pts"][1][0] for r in rs})
    assert len(xs) == 20 and min(q - p for p, q in zip(xs, xs[1:])) >= MIN_TRACK - 0.01
    assert len(shift) == 1 and shift[0][0] == 300 and shift[0][1] > 300
    assert all(r["pts"][-1][0] == shift[0][1] - 2 for r in rs)
    assert boxes["b0"]["x"] == 300 and rects[0]["x"] == 292


def test_a_line_over_many_columns_passes_between_the_groups_not_through_a_box():
    # Fails when the horizontal part of a long line passes behind a box of a column between
    boxes = {"a": box(0, 0), "m": box(300, 0), "b": box(600, 0)}
    rects = [{"x": 292, "y": -24, "w": 246, "h": 60}]
    r = route(boxes, [edge("a", "b")], rects)[0][0]
    mid = [p for p, q in segments(r["pts"]) if p[1] == q[1] and p[0] < 300 < q[0]]
    assert mid and not -27 <= mid[0][1] <= 39


def dag_view():
    def node(i, group, y, typ="table"):
        return {"id": i, "name": i, "type": typ, "group": group, "layer": "t", "col": "t", "status": "exists",
                "x": 0, "y": y, "w": 230, "h": 26}
    nodes = [node("a", "A", 0), node("b", "B", 0), node("c", "C", 0), node("x", "X", 100), node("y", "Y", 100)]
    edges = [edge("a", "b"), edge("b", "c"), edge("x", "y"), edge("y", "x")]
    return nodes, edges


def test_a_chain_in_the_dag_is_one_straight_line_and_a_cycle_goes_below():
    # Fails when the placement does not put a box at the height of the box before it, or a back edge passes behind boxes
    nodes, edges = dag_view()
    L = dag(nodes, edges, [])
    by = {(e["from"], e["to"]): e for e in L["edges"]}
    assert len(by[("a", "b")]["pts"]) == 2 and len(by[("b", "c")]["pts"]) == 2
    assert L["pos"]["a"][1] == L["pos"]["b"][1] == L["pos"]["c"][1]
    back = next(e for e in L["edges"] if e.get("back"))
    low = max(p[1] for p in back["pts"])
    assert low > max(b["y"] + b["h"] for b in L["groups"])
    assert all(p[0] == q[0] or p[1] == q[1] for e in L["edges"] for p, q in segments(e["pts"]))


def test_a_line_has_one_width_in_each_layout_and_the_right_angle_lines_are_light():
    # Fails when an Overview relation (n relations added up) or a trunk is drawn thicker than one Layers line, or when
    # the right-angle lines are heavier than 1.25 px (2 px when highlighted)
    app = js("app.js")
    assert "stroke-width:${" not in app and "log2" not in app
    assert ".edge{fill:none;stroke-width:1.4;opacity:.75}" in CSS
    assert "#map.right .edge{stroke-width:1;opacity:.5}" in CSS and "#map.right .edge.hot{stroke-width:1.8}" in CSS
