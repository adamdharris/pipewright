"""The map state of the pipeline map (scripts/map/state.js), run in Node: traversal, filters and the URL state."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mapjs import NODE, node_test  # noqa: E402

pytestmark = pytest.mark.skipif(not NODE, reason="Node.js is not installed")

# loc -> stage -> load -> raw -> build -> t1 -> v, and build <-> chk (a cycle, like a checkpoint table).
# raw -> build2 -> t2 is inferred. The stage uses an integration (access). iso has no relation.
TESTS = r"""
const test = require("node:test"), assert = require("node:assert/strict");
const M = require("./state.js");
const N = (id, col, group = "g") => ({id, name: id.toUpperCase(), col, group, type: "table", layer: col.split(" · ")[0]});
const E = (from, to, kind, confidence = "observed") => ({from, to, kind, confidence});
const v = {nodes: [N("loc", "landing"), N("stage", "landing"), N("integ", "other"), N("load", "raw · operations"), N("raw", "raw"),
                   N("build", "transform · operations"), N("chk", "transform"), N("t1", "transform"), N("v", "serve"),
                   N("build2", "transform · operations"), N("t2", "transform", "h"), N("iso", "other")],
           edges: [E("loc", "stage", "lands_in"), E("stage", "integ", "uses"), E("stage", "load", "reads"), E("load", "raw", "writes"),
                   E("raw", "build", "reads"), E("build", "t1", "writes"), E("build", "chk", "writes"), E("chk", "build", "reads"),
                   E("t1", "v", "reads"), E("raw", "build2", "reads", "inferred"), E("build2", "t2", "writes", "inferred")]};
const G = M.graphIndex(v);
const all = () => ({rel: new Set(["reads", "writes", "lands_in", "uses", "reached_via", "flow", "runs"]),
                    conf: new Set(["observed", "resolved", "inferred", "stated"]), hiddenCols: new Set(), scope: null, hidden: new Set()});
const ids = s => [...s].sort();

test("upstream follows the data flow back to the source, and the cycle ends", () => {
  assert.deepEqual(ids(M.reach(G, all(), "v", "up")), ["build", "chk", "load", "loc", "raw", "stage", "t1", "v"]);
});
test("downstream follows the data flow, inferred relations too while they are on", () => {
  assert.deepEqual(ids(M.reach(G, all(), "raw", "down")), ["build", "build2", "chk", "raw", "t1", "t2", "v"]);
  const f = all(); f.conf.delete("inferred");
  assert.deepEqual(ids(M.reach(G, f, "raw", "down")), ["build", "chk", "raw", "t1", "v"]);
});
test("depth limits the steps", () => {
  assert.deepEqual(ids(M.reach(G, all(), "t1", "up", 1)), ["build", "t1"]);
  assert.deepEqual(ids(M.reach(G, all(), "t1", "up", 2)), ["build", "chk", "raw", "t1"]);
});
test("the Show filter hides the Terraform objects or the dbt operations of the target, and their relations", () => {
  // catches: a Terraform switch that leaves the objects, or their lines, on the map, or that hides other nodes
  const t = {nodes: [N("comp", "raw"), {...N("tinf:i:stage", "raw"), tool: "terraform"}, N("top:build:r:m", "transform � operations"),
                     N("tobj:r:m", "transform")],
             edges: [E("tinf:i:stage", "comp", "flow", "stated"), E("comp", "top:build:r:m", "flow", "stated"), E("top:build:r:m", "tobj:r:m", "writes")]};
  const GT = M.graphIndex(t), f = all();
  assert.deepEqual(ids(M.visible(GT, f).nodes), ["comp", "tinf:i:stage", "tobj:r:m", "top:build:r:m"]);
  f.show = new Set(["dbt"]);
  const v1 = M.visible(GT, f);
  assert.deepEqual(ids(v1.nodes), ["comp", "tobj:r:m", "top:build:r:m"]);
  assert.ok(!v1.edges.some(e => e.from === "tinf:i:stage"));
  f.show = new Set(["terraform"]);
  assert.deepEqual(ids(M.visible(GT, f).nodes), ["comp", "tinf:i:stage"]);
});
test("access relations count only when asked, and always as neighbours", () => {
  assert.ok(!M.reach(G, all(), "stage", "down").has("integ"));
  assert.ok(M.reach(G, all(), "stage", "down", Infinity, true).has("integ"));
  assert.deepEqual(ids(M.neighbours(G, all(), "stage")), ["integ", "load", "loc", "stage"]);
});
test("a click traces the full upstream and downstream, and the objects that the trace uses", () => {
  // catches: a click that shows only the direct neighbours, or a trace without the integration of the stage on it
  assert.deepEqual(ids(M.trace(G, all(), "v")), ["build", "chk", "integ", "load", "loc", "raw", "stage", "t1", "v"]);
  assert.deepEqual(ids(M.trace(G, all(), "load")), ["build", "build2", "chk", "integ", "load", "loc", "raw", "stage", "t1", "t2", "v"]);
  assert.deepEqual(ids(M.trace(G, all(), "v", 1)), ["t1", "v"]);   // Limit trace: 1 step
  assert.equal(M.trace(G, all(), "nothing"), null);
});
test("a component is one unit: a flow into it reaches all its objects, and what feeds it is upstream of each", () => {
  // catches: a trace that stops at the one box of a band where the DAG ends a stated flow (only 1 of the 6 src models)
  const t = {nodes: [N("raw", "raw"), N("dbt", "transform"), N("neo", "serve"), N("task", "operate"),
                     {...N("m1", "transform"), component: "dbt"}, {...N("m2", "transform"), component: "dbt"},
                     N("orch", "operate"), {...N("t1", "operate"), component: "orch"}, {...N("t2", "operate"), component: "orch"}],
             edges: [E("raw", "m1", "flow", "stated"), E("m1", "neo", "flow", "stated"), E("task", "m1", "runs", "stated"),
                     E("t1", "raw", "runs", "stated")]};
  const GT = M.graphIndex(t);
  assert.deepEqual(ids(M.trace(GT, all(), "raw")), ["dbt", "m1", "m2", "neo", "raw", "t1"]);
  assert.deepEqual(ids(M.trace(GT, all(), "m2")), ["m2", "neo", "raw", "t1", "task"]);   // not m1: a sibling is not upstream
  assert.deepEqual(ids(M.trace(GT, all(), "t2")), ["t2"]);   // t2 does not run what t1 runs
  assert.deepEqual(ids(M.trace(GT, all(), "orch")), ["dbt", "m1", "m2", "neo", "orch", "raw", "t1", "t2"]);   // the box brings its tasks
});
test("a relation that is off is not followed", () => {
  const f = all(); f.rel.delete("writes");
  assert.deepEqual(ids(M.reach(G, f, "raw", "down")), ["build", "build2", "raw"]);
});
test("visible: the columns, the exploration and the hidden nodes all apply, and relations need both ends", () => {
  const f = all(); f.scope = {op: "up", id: "v", depth: "all"}; f.hiddenCols.add("landing"); f.hidden.add("chk");
  const vis = M.visible(G, f);
  assert.deepEqual(ids(vis.nodes), ["build", "load", "raw", "t1", "v"]);
  assert.ok(vis.edges.every(e => vis.nodes.has(e.from) && vis.nodes.has(e.to)));
  assert.equal(vis.edges.length, 4);
  assert.ok(!vis.cols.has("landing") && vis.groups.has("transform|g") && !vis.groups.has("transform|h"));
});
test("with no exploration and no filter, every node shows", () => {
  assert.equal(M.visible(G, all()).nodes.size, v.nodes.length);
});
test("an exploration of a node that is not in the view shows everything", () => {
  const f = all(); f.scope = {op: "up", id: "gone"};
  assert.equal(M.visible(G, f).nodes.size, v.nodes.length);
});
test("the menu counts: a node with no relation has nothing to show", () => {
  assert.deepEqual(M.counts(G, all(), "iso"), {up: 0, down: 0, nbr: 0, focus: 0});
  assert.deepEqual(M.counts(G, all(), "t1"), {up: 6, down: 1, nbr: 2, focus: 7});
});
test("focus is the lineage in both directions", () => {
  assert.deepEqual(ids(M.scopeNodes(G, all(), {op: "focus", id: "load"})), ["build", "build2", "chk", "load", "loc", "raw", "stage", "t1", "t2", "v"]);
});
test("describe names the exploration", () => {
  const f = all(); f.scope = {op: "down", id: "raw"}; f.hidden.add("t2");
  assert.deepEqual(M.describe(G, f, M.visible(G, f)), {scope: "Downstream of RAW", shown: 6, total: 12, hidden: 1});
});
test("a layer is a start: its nodes, then upstream and downstream of all of them", () => {
  assert.deepEqual(M.starts(G, "@layer:raw").sort(), ["load", "raw"]);
  assert.deepEqual(M.counts(G, all(), "@layer:raw"), {up: 2, down: 6, nbr: 3, focus: 8});
  const f = all(); f.scope = {op: "up", id: "@layer:raw", depth: "all"};
  assert.deepEqual(ids(M.visible(G, f).nodes), ["load", "loc", "raw", "stage"]);
  assert.equal(M.describe(G, f, M.visible(G, f)).scope, "Upstream of the raw layer");
  assert.deepEqual(M.counts(G, all(), "@layer:none"), {up: 0, down: 0, nbr: 0, focus: 0});
  assert.equal(M.decodeState(M.encodeState({view: "current", scope: {op: "down", id: "@layer:raw", depth: "all", access: false}, hidden: new Set()})).scope.id, "@layer:raw");
});
test("the URL state: a round trip keeps odd characters in IDs, and the plain views still work", () => {
  const id = "repo:svc/W&x=1,y.py", st = {view: "current", scope: {op: "up", id, depth: 2, access: true}, hidden: new Set(["a,b", "c"])};
  const h = M.encodeState(st);
  assert.equal(h.split("&").length, 5);
  assert.deepEqual(M.decodeState(h), st);
  assert.deepEqual(M.decodeState("#target"), {view: "target", scope: null, hidden: new Set()});
  assert.deepEqual(M.decodeState(""), {view: "current", scope: null, hidden: new Set()});
  assert.equal(M.encodeState({view: "current", scope: {op: "nbr", id: "x", depth: "all", access: false}, hidden: new Set()}), "#current&nbr=x");
  assert.equal(M.decodeState("#current&up=%E0").scope.id, "%E0");   // a bad escape does not break the page
});
test("a new hash: the same state does nothing, a view or layout draws again, the rest applies in place", () => {
  const cur = {view: "target", scope: null, hidden: new Set(), layout: "dag", focus: false, hops: "all"};
  assert.equal(M.hashChange(M.decodeState("#target&layout=dag"), cur), "none");   // the page wrote it: no loop
  assert.equal(M.hashChange(M.decodeState("#target&layout=dag&focusmode=0&hops=9"), cur), "none");   // invalid values: the defaults
  assert.equal(M.hashChange(M.decodeState("#target"), cur), "view");
  assert.equal(M.hashChange(M.decodeState("#current&layout=overview&focusmode=1"), cur), "view");
  assert.equal(M.hashChange(M.decodeState("#target&layout=bogus"), cur), "view");   // an unknown layout is Layers
  assert.equal(M.hashChange(M.decodeState("#target&layout=dag&focusmode=1&hops=2"), cur), "state");
  assert.equal(M.hashChange(M.decodeState("#target&layout=dag&focus=x"), cur), "state");
  assert.equal(M.hashChange(M.decodeState("#target"), null), "view");   // on load
  assert.equal(M.decodeState("#target&focusmode=1&hops=0").hops, undefined);   // the Focus menu has 1, 2, 3 and all steps
  assert.equal(M.decodeState("#target&focusmode=1&hops=3").hops, 3);
});
// The page as the URL sees it: draw() is each redraw (it sets the drawn state, as update() does), and the page writes
// the clean hash after it. A radio click draws and pushes the hash; pushState fires no hashchange.
function Page(h) {
  const p = {hash: "", drawn: null, draws: 0};
  p.draw = st => { p.drawn = M.filled(st); p.draws++; p.hash = M.encodeState(p.drawn); };
  p.go = h => { p.hash = h; const st = M.decodeState(h), ch = M.hashChange(st, p.drawn);
    if (ch === "none") p.hash = M.encodeState(p.drawn); else p.draw(ch === "view" ? st : {...p.drawn, ...st}); return ch; };
  p.radio = (k, v) => p.draw({...p.drawn, [k]: v});
  p.go(h);
  return p;
}
test("a radio click and each later hash draw the state of the URL, and a hash that the page wrote does nothing", () => {
  const p = Page("#current");
  p.radio("layout", "overview");   // Layers -> Overview in the current view
  assert.equal(p.hash, "#current&layout=overview");
  assert.equal(p.go(p.hash), "none");   // the same hash again (Back to it, or an event of its own)
  assert.equal(p.drawn.layout, "overview");
  assert.equal(p.go("#target&layout=dag"), "view");
  assert.deepEqual([p.drawn.view, p.drawn.layout], ["target", "dag"]);
  assert.equal(p.go("#current&layout=layers"), "view");   // the default layout in the hash is still a change of view
  assert.deepEqual([p.drawn.view, p.drawn.layout, p.hash], ["current", "layers", "#current"]);
  const q = Page("#current"), n = q.draws;
  assert.equal(q.go("#current&layout=layers"), "none");   // the same state: it stays current Layers, drawn once
  assert.deepEqual([q.drawn.view, q.drawn.layout, q.hash, q.draws], ["current", "layers", "#current", n]);
});
test("the lines are in the URL: curved is the default, right angles draw again", () => {
  assert.equal(M.encodeState({view: "target", scope: null, hidden: new Set(), layout: "dag", lines: "right"}), "#target&layout=dag&lines=right");
  assert.equal(M.encodeState(M.filled(M.decodeState("#target&lines=curved"))), "#target");
  assert.equal(M.decodeState("#target&lines=zigzag").lines, undefined);
  const p = Page("#target&layout=dag");
  assert.equal(p.go("#target&layout=dag&lines=right"), "view");
  assert.equal(p.drawn.lines, "right");
  p.radio("lines", "curved");
  assert.equal(p.hash, "#target&layout=dag");
});
"""


def test_map_state_in_node(tmp_path):
    node_test(tmp_path, TESTS)
