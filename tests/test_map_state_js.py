"""The map state (scripts/map/state.js) in Node, on the page data that map_page.page gives for a run: the JavaScript
and the Python agree on the real page JSON, not on a hand-made graph."""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mapjs import NODE, js, node_eval  # noqa: E402
from runfolder import ent, make_run_folder  # noqa: E402
from test_map_page import toy_map  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import targetview  # noqa: E402
from explain import CardRun  # noqa: E402
from map_page import page  # noqa: E402
from render_topology_html import INCLUDE, map_script  # noqa: E402

pytestmark = pytest.mark.skipif(not NODE, reason="Node.js is not installed")


def test_the_page_inlines_the_map_state_inside_the_closure_of_the_app(tmp_path):
    # catches: a page that misses a file, keeps the include line, or has a script that does not parse
    s = map_script()
    head, _, tail = js("app.js").partition(INCLUDE)
    assert s == "\n" + head + "\n" + js("state.js") + tail and INCLUDE not in s
    (tmp_path / "page.js").write_text(s, encoding="utf-8")
    r = subprocess.run([NODE, "--check", "page.js"], capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert r.returncode == 0, r.stderr[-2000:]

# All filters on, as the page opens. show: the kinds of the Show filter that are on.
PRELUDE = """
const all = (show = ["terraform", "dbt"]) => ({rel: new Set(["reads", "writes", "lands_in", "uses", "reached_via", "flow", "runs"]),
  conf: new Set(["observed", "resolved", "inferred", "stated"]), hiddenCols: new Set(), scope: null, hidden: new Set(), show: new Set(show)});
const kinds = new Set([...M.FLOW, ...M.ACCESS]);
"""


def edges(view: dict) -> set:
    return {(e["from"], e["to"], e["kind"]) for e in view["edges"]}


def test_the_map_state_reads_the_lineage_view_of_the_page(tmp_path):
    # catches: a relation kind or a node ID of the page that the map state does not follow, or a URL that loses the node
    p = page(CardRun(make_run_folder(tmp_path / "run", toy_map())))
    r = node_eval(tmp_path / "js", p, PRELUDE + """
const G = M.graphIndex(P.current), f = all(), st = M.decodeState(M.encodeState({view: "current", scope: {op: "up", id: "obj:DB.RAW.T"}, hidden: new Set()}));
out({unknown: P.current.edges.map(e => e.kind).filter(k => !kinds.has(k)), trace: ids(M.trace(G, f, "obj:DB.RAW.T")),
     limited: ids(M.trace(G, f, "obj:DB.RAW.T", 1)), scope: st.scope, up: ids(M.visible(G, {...f, scope: st.scope}).nodes),
     layer: M.starts(G, M.LAYER + "raw"), shown: ids(M.visible(G, f).nodes), described: M.describe(G, {...f, scope: st.scope}, M.visible(G, f))});
""")
    ids = sorted(n["id"] for n in p["current"]["nodes"])
    assert r["unknown"] == []
    assert r["trace"] == r["limited"] == r["up"] == ["obj:DB.RAW.T", "op:load"]
    assert r["scope"] == {"op": "up", "id": "obj:DB.RAW.T", "depth": "all", "access": False}
    assert sorted(r["layer"]) == sorted(n["id"] for n in p["current"]["nodes"] if n["layer"] == "raw")
    assert r["shown"] == ids
    assert r["described"]["scope"] == "Upstream of T" and r["described"]["total"] == len(ids)


def test_the_show_filter_hides_the_same_nodes_as_the_target_variants(tmp_path):
    # catches: a Show choice where the map state (on the full target view) and the variant that MAP made in Python
    # (pipewright/targetview.py) disagree on the nodes. The variants stay in Python: they add the relations between the
    # components that keep the flows connected, and the map state alone would drop them.
    from test_target_infrastructure import setup
    from test_target_view import CURRENT, MODEL, definition

    sc, comps, flows, _ = setup(tmp_path / "repos")
    sc["target"] = {"repository": sc["repositories"][1], "infrastructure": sc["repositories"][0]}
    comps = [{**{k: v for k, v in c.items() if k != "repositories"}, "repository": c.get("repositories", [])} for c in comps]
    model = {**MODEL, "entities": [ent("op:build:dbt:m1", "operation", "build m1", op_kind="dbt_build")]}
    top, errors = targetview.target_view(definition(comps, flows), model, CURRENT, sc)
    assert not errors
    p = page(CardRun(make_run_folder(tmp_path / "run", toy_map(**{"topology.target.json": top}))))
    t = p["target"]
    assert set(t["variants"]) == {"terraform", "dbt", ""}
    r = node_eval(tmp_path / "js", p, PRELUDE + """
const G = M.graphIndex(P.target), r = {unknown: P.target.edges.map(e => e.kind).filter(k => !kinds.has(k))};
for (const k of Object.keys(P.target.variants)) { const v = M.visible(G, all(k ? k.split("|") : []));
  r[k] = {nodes: ids(v.nodes), edges: v.edges.map(e => [e.from, e.to, e.kind])}; }
r.trace = ids(M.trace(G, all(), "tn-load"));
out(r);
""")
    assert r["unknown"] == []
    components = {n["id"] for n in t["nodes"] if n["type"] == "component"}
    for key, variant in t["variants"].items():
        assert r[key]["nodes"] == sorted(n["id"] for n in variant["nodes"]), key
        shown = {tuple(e) for e in r[key]["edges"]}
        assert shown <= edges(variant), key
        assert all(a in components and b in components for a, b, _ in edges(variant) - shown), key
    assert {"tn-stage", "tn-load"} <= set(r["trace"]) and not any(i.startswith("top:") for i in r["trace"])
