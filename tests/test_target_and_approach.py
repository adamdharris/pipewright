"""The target view draws only stated flows, and the approach rules answer from facts."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pytest  # noqa: E402
import build_topology  # noqa: E402
from build_plan import plan  # noqa: E402
from build_topology import mm_text  # noqa: E402
from pipewright.targetview import target_view  # noqa: E402
from runfolder import make_run_folder, toy_artefacts  # noqa: E402
from test_plan import CHECKS, CLAIMS, MODEL, PHASES, target  # noqa: E402

CURRENT = {"nodes": [{"id": "obj:RAW.T", "name": "T", "type": "table", "layer": "raw"},
                     {"id": "obj:INT.M", "name": "M", "type": "table", "layer": "transform"}]}


def tview(**topology):
    t = target()
    t["topology"] = topology
    return target_view(t, MODEL, CURRENT)


def test_target_view_places_current_nodes_and_keeps_open_status():
    tv, errs = tview(nodes=[{"id": "tn-raw", "name": "raw", "layer": "raw", "items": ["T-1"]}], flows=[])
    assert errs == []
    assert tv["nodes"][0]["status"] == "proposed"
    placed = {t["current"]: t["target"] for t in tv["transition"]}
    assert placed["obj:RAW.T"] == ["tn-raw"] and placed["obj:INT.M"] == []
    assert tv["nodes_without_flow"] == ["tn-raw"]


def test_target_flow_needs_a_source_and_known_nodes():
    _, errs = tview(nodes=[{"id": "a", "name": "a", "layer": "raw", "items": []}, {"id": "b", "name": "b", "layer": "transform", "items": []}],
                    flows=[{"from": "a", "to": "b"}, {"from": "a", "to": "zz", "source": "P1"}])
    assert any("needs a 'source'" in e for e in errs) and any("not in the target topology" in e for e in errs)


def test_target_node_items_must_exist():
    _, errs = tview(nodes=[{"id": "a", "name": "a", "layer": "raw", "items": ["T-404"]}], flows=[])
    assert any("T-404" in e for e in errs)


def test_mermaid_text_escapes_angle_brackets():
    assert mm_text('APP_<ENV>_DB "x"') == "APP_#lt;ENV#gt;_DB #quot;x#quot;"


def test_logic_downstream_does_not_make_an_item_test_driven():
    import copy
    model = copy.deepcopy(MODEL)
    next(e for e in model["entities"] if e["id"] == "op:build")["attrs"]["op_kind"] = "dbt_build"
    out, _ = plan(model, [], CHECKS, target(), PHASES)          # the raw schema: logic only downstream
    qs = [h["question"] for h in out["items"][0]["approach"]["answers"]]
    assert "Q4" not in qs and "Q1" in qs
    out, _ = plan(model, [], CHECKS, target(current=["file:m.sql"]), PHASES)   # the model file: logic in scope
    assert "Q4" in [h["question"] for h in out["items"][0]["approach"]["answers"]]


def test_blocked_item_starts_with_exploration():
    out, _ = plan(MODEL, CLAIMS, CHECKS, target(), PHASES)
    assert out["items"][0]["approach"]["answers"][0]["question"] == "Q2"


def test_disposition_removes_a_finding_from_unaddressed():
    t = target()
    t["dispositions"] = [{"check": "c-fired", "disposition": "no_action", "status": "proposed", "reason": "expected"}]
    out, errs = plan(MODEL, CLAIMS, CHECKS, t, PHASES)
    assert errs == [] and out["findings_unaddressed"] == [] and out["findings_dispositioned"][0]["reason"] == "expected"
    t["dispositions"] = [{"check": "c-none", "disposition": "ignore"}]
    assert any("c-none" in e for e in plan(MODEL, CLAIMS, CHECKS, t, PHASES)[1])


def test_build_topology_stops_on_target_duplicate_key(tmp_path):
    """MAP draws a wrong target."""
    a = toy_artefacts()
    a["SCOPE.yml"] = "system: toy\nrepositories: []\n"
    a["TARGET.yml"] = "items:\n  - id: T-1\n    id: T-2\n"
    ws = make_run_folder(tmp_path, a)
    top_target = ws.path("topology.target.json")
    top_target.write_text('{"prior": true}', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        build_topology.main(["toy", "--workspace", str(tmp_path)])
    assert "duplicate key 'id'" in str(exc.value)
    assert top_target.read_text(encoding="utf-8") == '{"prior": true}'
    assert (ws.path("topology.current.json")).exists()
