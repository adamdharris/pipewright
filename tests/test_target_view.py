"""The target view is built once by MAP and read through its page interface."""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import targetview  # noqa: E402
from pipewright.run import Run  # noqa: E402
from pipewright.refsnap import at_refs  # noqa: E402
import build_topology  # noqa: E402
from explain import CardRun  # noqa: E402
from map_page import page  # noqa: E402
from runfolder import ent, make_run_folder, toy_artefacts  # noqa: E402
from test_target_refs import COMPS, dbt_repo, git, scope  # noqa: E402


MODEL = {"system": "toy", "entities": [], "relations": []}
CURRENT = {"nodes": []}


def definition(comps=COMPS, flows=()):
    return {"sources": {"P1": {"title": "The proposal"}}, "items": [],
            "topology": {"nodes": comps, "flows": [dict(f, source="P1") for f in flows]}}


def test_map_builds_at_the_scope_ref_without_changing_the_inputs(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPEWRIGHT_SNAPSHOTS", str(tmp_path / "snapshots"))
    repo = dbt_repo(tmp_path)
    sc = scope(repo, "main")
    target = definition()
    before = copy.deepcopy((target, MODEL, CURRENT, sc))
    top, errors = targetview.target_view(target, MODEL, CURRENT, sc)
    assert errors == [] and (target, MODEL, CURRENT, sc) == before
    assert top["operations"]["missing"] == ["dbt:models/source/src_b.sql"]
    op, = [n for n in top["display"]["nodes"] if n["type"] == "operation"]
    assert op["sources"] == ["raw.A"] and op["status"] == "proposed"
    assert top["display"]["counts"]["operations"] == 1
    assert top["display"]["read_at"] == top["read_at"]
    assert top["read_at"][0]["commit"] == git(repo, "rev-parse", "main")[:12]
    assert "infra" not in top["display"] and "infrastructure" not in top
    assert set(top["display"]["variants"]) == {""}


def test_a_saved_display_needs_no_repository_or_rebuild(tmp_path, monkeypatch):
    repo = dbt_repo(tmp_path)
    top, errors = targetview.target_view(definition(), MODEL, CURRENT, scope(repo, None))
    assert not errors
    saved = json.loads(json.dumps(top))
    expected = copy.deepcopy(saved["display"])

    def unexpected(*args, **kwargs):
        pytest.fail("the saved target display must not be rebuilt or read a repository")

    for name in ("target_operations", "target_infrastructure", "at_refs", "layout"):
        monkeypatch.setattr(targetview, name, unexpected)
    page = targetview.page_view(saved, {}, MODEL)
    assert page == expected
    page["nodes"][0]["name"] = "changed by a reader"
    assert saved["display"] == expected


def test_an_old_artefact_can_share_the_files_tabs_exact_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("PIPEWRIGHT_SNAPSHOTS", str(tmp_path / "snapshots"))
    repo = dbt_repo(tmp_path)
    sc = scope(repo, "main")
    top, errors = targetview.target_view(definition(), MODEL, CURRENT, sc)
    assert not errors
    expected = top.pop("display")
    del top["operations"]
    tscope, read = at_refs(sc)

    def unexpected(*args):
        pytest.fail("the page has already selected the snapshot for its Files tab")

    monkeypatch.setattr(targetview, "at_refs", unexpected)
    assert targetview.page_view(top, tscope, MODEL, read_at=read) == expected


@pytest.mark.parametrize("keep_objects", [True, False])
def test_older_artefacts_use_the_same_display_rules(tmp_path, keep_objects):
    repo = dbt_repo(tmp_path)
    sc = scope(repo, None)
    top, errors = targetview.target_view(definition(), MODEL, CURRENT, sc)
    assert not errors
    expected = top.pop("display")
    if not keep_objects:
        del top["operations"]
    before = copy.deepcopy(top)
    assert targetview.page_view(top, sc, MODEL) == expected
    assert top == before


def test_dbt_and_terraform_are_discovered_once_for_all_show_choices(tmp_path, monkeypatch):
    from test_target_infrastructure import setup

    sc, comps, flows, _ = setup(tmp_path)
    sc["target"] = {"repository": sc["repositories"][1], "infrastructure": sc["repositories"][0]}
    comps = [{**{k: v for k, v in c.items() if k != "repositories"}, "repository": c.get("repositories", [])} for c in comps]
    model = {**MODEL, "entities": [ent("op:build:dbt:m1", "operation", "build m1", op_kind="dbt_build")]}
    calls = []

    def count(name):
        original = getattr(targetview, name)

        def call(*args, **kwargs):
            calls.append(name)
            return original(*args, **kwargs)
        return call

    for name in ("target_operations", "target_infrastructure"):
        monkeypatch.setattr(targetview, name, count(name))
    top, errors = targetview.target_view(definition(comps, flows), model, CURRENT, sc)
    assert not errors
    assert calls == ["target_operations", "target_infrastructure"]
    page = targetview.page_view(top, sc, model)
    assert calls == ["target_operations", "target_infrastructure"]
    assert page["counts"]["operations"] == 2 and page["counts"]["built"] == 1
    assert page["infra"]["counts"]["objects"] > 0
    assert top["infrastructure"]["missing"] == ["tf:gone.tf"]
    assert set(page["variants"]) == {"terraform", "dbt", ""}
    for view in [page, *page["variants"].values()]:
        ids = {n["id"] for n in view["nodes"]}
        assert all(e["from"] in ids and e["to"] in ids and e["from"] != e["to"] for e in view["edges"])
        assert set(view["layouts"]) == {"layers", "dag", "overview"}
    assert not any(n.get("tool") == "terraform" for n in page["variants"]["dbt"]["nodes"])
    assert not any(n["type"] == "operation" for n in page["variants"]["terraform"]["nodes"])
    edges = {(e["from"], e["to"], e["kind"]) for e in page["variants"][""]["edges"]}
    assert {("tn-stage", "tn-load", "reads"), ("tn-orch", "tn-load", "runs"), ("tn-a", "tn-b", "reads")} <= edges


def test_map_persists_the_display_that_the_page_reads(tmp_path):
    artefacts = toy_artefacts()
    artefacts["SCOPE.yml"] = "system: toy\nrepositories: []\n"
    artefacts["TARGET.yml"] = "topology:\n  nodes:\n    - {id: tn-raw, name: Raw, layer: raw}\n"
    ws = make_run_folder(tmp_path, artefacts)
    assert build_topology.main(["toy", "--workspace", str(tmp_path)]) == 0
    r = Run(ws)
    assert targetview.page_view(r.target_topology, r.scope, r.model) == r.target_topology["display"]
    assert page(CardRun(ws))["target"] == r.target_topology["display"]
    assert "inputs" in r.target_topology
    assert (ws.path("lineage.target.mmd")).exists()


def test_invalid_target_keeps_its_diagnostics_instead_of_building_a_display(tmp_path, capsys):
    artefacts = toy_artefacts()
    artefacts["SCOPE.yml"] = "system: toy\nrepositories: []\n"
    artefacts["TARGET.yml"] = "topology:\n  nodes:\n    - {id: tn-raw, name: Raw, layer: not-a-layer, items: [T-missing]}\n"
    ws = make_run_folder(tmp_path, artefacts)
    assert build_topology.main(["toy", "--workspace", str(tmp_path)]) == 1
    target = Run(ws).target_topology
    assert any("T-missing" in e for e in target["errors"])
    assert any("not-a-layer" in e for e in target["errors"])
    assert "display" not in target
    assert "ERROR" in capsys.readouterr().out
