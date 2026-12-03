"""Target operations: the dbt models in the files of the target components, drawn in the target view without ASSESS."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.targetview import refs_of, target_operations  # noqa: E402
from pipewright.targetview import page_view  # noqa: E402
from runfolder import ent  # noqa: E402

PROJECT = """name: p
models:
  p:
    stage:
      +materialized: view
    semantic:
      +materialized: table
"""


def dbt_repo(tmp: Path) -> dict:
    """A dbt project with models, a macro, a test, a seed and YAML, and the scope that names it."""
    files = {"dbt_project.yml": PROJECT,
             "models/stage/stg_a.sql": "select * from {{ source('raw', 'A') }}",
             "models/stage/stg_b.sql": "{{ config(materialized='incremental') }}\nselect * from {{ ref(\"stg_a\") }} join {{ ref('map') }}",
             "models/semantic/acme_c.py": "def model(dbt, session):\n    # dbt.ref('not_this')\n    return dbt.ref(\"stg_b\").join(dbt.ref('other'))\n",
             "models/stage/_stage.yml": "models: []", "macros/m.sql": "{% macro m() %}{{ ref('stg_a') }}{% endmacro %}",
             "tests/t.sql": "select 1 from {{ ref('stg_a') }}", "seeds/map.csv": "a,b\n"}
    for rel, text in files.items():
        (tmp / "repo" / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / "repo" / rel).write_text(text, encoding="utf-8")
    return {"repositories": [{"name": "dbt", "path": str(tmp / "repo")}]}


COMPS = [{"id": "tn-stg", "name": "STG models", "layer": "transform",
          "files": ["dbt:models/stage/stg_a.sql", "dbt:models/stage/stg_b.sql", "dbt:models/stage/_stage.yml", "dbt:macros/m.sql",
                    "dbt:tests/t.sql", "dbt:seeds/map.csv", "dbt:models/stage/stg_gone.sql"]},
         {"id": "tn-dw", "name": "DW models", "layer": "serve", "files": ["dbt:models/semantic/acme_c.py", "dbt:models/stage/stg_a.sql"]}]
LAYERS = ["source", "landing", "ingestion", "raw", "transform", "serve", "consume", "operate"]


def test_refs_and_sources_are_read_from_sql_and_python():
    # catches: a quote style, the two-argument ref or the Python form that is not read, or a ref in a comment that is read
    sql = "select * from {{ ref('a') }} join {{ ref(\"b\") }} join {{ ref('pkg', 'c') }} join {{ source(\"raw\", 'T') }}\n-- {{ ref('gone') }}"
    assert refs_of(sql) == (["a", "b", "c"], ["raw.T"])
    py = "def model(dbt, session):\n    # dbt.ref('gone')\n    x = dbt.ref(\"a\")\n    y = dbt.ref('pkg', 'c')\n    return dbt.source('raw', \"T\")\n"
    assert refs_of(py, python=True) == (["a", "c"], ["raw.T"])


def test_only_model_files_give_operations(tmp_path):
    # catches: an operation for a macro, a test, a seed or a YAML file
    ops = target_operations(COMPS, dbt_repo(tmp_path), None, LAYERS)
    names = [n["name"] for n in ops["nodes"] if n["type"] == "operation"]
    assert names == ["build stg_a", "build stg_b", "build acme_c"]   # stg_a once, for the first component that lists it
    out = {n["name"]: n for n in ops["nodes"] if n["type"] in ("table", "view")}
    assert {k: (v["type"], v["materialized"], v["component"]) for k, v in out.items()} == {
        "stg_a": ("view", "view", "tn-stg"), "stg_b": ("table", "incremental", "tn-stg"), "acme_c": ("table", "table", "tn-dw")}


def test_a_missing_model_file_gives_no_operation(tmp_path):
    # catches: an operation for a file that is not there
    ops = target_operations(COMPS, dbt_repo(tmp_path), None, LAYERS)
    assert ops["missing"] == ["dbt:models/stage/stg_gone.sql"]
    assert not any("stg_gone" in n["id"] for n in ops["nodes"])


def test_refs_join_the_operations_and_an_unlisted_input_gets_a_box(tmp_path):
    # catches: a lost ref edge, or a source, seed or unlisted model with no input box
    ops = target_operations(COMPS, dbt_repo(tmp_path), None, LAYERS)
    edges = {(e["from"], e["to"], e["kind"]) for e in ops["edges"]}
    assert ("top:build:dbt:stg_a", "tobj:dbt:stg_a", "writes") in edges
    assert ("tobj:dbt:stg_a", "top:build:dbt:stg_b", "reads") in edges
    assert ("tobj:dbt:stg_b", "top:build:dbt:acme_c", "reads") in edges
    assert ("tin:source:raw.A", "top:build:dbt:stg_a", "reads") in edges
    assert ("tin:seed:map", "top:build:dbt:stg_b", "reads") in edges
    assert ("tin:ref:other", "top:build:dbt:acme_c", "reads") in edges
    inputs = {n["id"]: (n["input_kind"], n["layer"], n["group"]) for n in ops["nodes"] if n["type"] == "dbt_input"}
    assert inputs == {"tin:source:raw.A": ("source", "raw", "dbt sources"), "tin:seed:map": ("seed", "transform", "STG models"),
                      "tin:ref:other": ("ref", "serve", "models that no component lists")}
    assert ops["counts"]["by_component"] == {"tn-stg": 2, "tn-dw": 1}


def test_an_operation_is_proposed_until_assess_finds_the_model(tmp_path):
    # catches: a model shown as built that ASSESS did not find, or a found model shown as proposed
    model = {"entities": [ent("op:build:dbt:stg_a", "operation", "build stg_a", op_kind="dbt_build"),
                          ent("file:dbt:models/semantic/acme_c.py", "dbt_model", "acme_c.py", repo="dbt", path="models/semantic/acme_c.py"),
                          ent("file:other:models/stage/stg_b.sql", "dbt_model", "stg_b.sql", repo="other", path="models/stage/stg_b.sql")]}
    ops = target_operations(COMPS, dbt_repo(tmp_path), model, LAYERS)
    status = {n["model"]: (n["status"], n["built_by"]) for n in ops["nodes"] if n["type"] == "operation"}
    assert status == {"stg_a": ("built", ["op:build:dbt:stg_a"]), "stg_b": ("proposed", []),   # stg_b is in another repository
                      "acme_c": ("built", ["file:dbt:models/semantic/acme_c.py"])}
    assert ops["counts"]["built"] == 2 and ops["counts"]["proposed"] == 1
    assert {n["status"] for n in ops["nodes"] if n["type"] == "table" and n["name"] == "stg_b"} == {"proposed"}


def test_the_map_draws_the_operations_under_their_component(tmp_path):
    # catches: a component that does not lead its group, or operations outside the operations column of its layer
    comps = [dict(c, status="proposed", items=[], open_items=[], replaces=[]) for c in COMPS]
    tgt = {"layers": LAYERS, "nodes": comps, "flows": [{"from": "tn-stg", "to": "tn-dw", "source": "S1"}], "transition": []}   # no "operations": an older MAP
    page = page_view(tgt, dbt_repo(tmp_path), None)
    nodes, edges, heads = page["nodes"], page["edges"], page["heads"]
    by = {n["id"]: n for n in nodes}
    assert page["counts"]["operations"] == 3
    assert by["tn-stg"]["col"] == by["top:build:dbt:stg_a"]["col"] == "transform · operations" and by["tobj:dbt:stg_a"]["col"] == "transform"
    assert by["tn-stg"]["y"] < by["top:build:dbt:stg_a"]["y"] and by["top:build:dbt:stg_a"]["group"] == "STG models"
    assert {"from": "tn-stg", "to": "tn-dw"}.items() <= edges[0].items()   # the stated flow stays
    assert "raw" in [h["label"] for h in heads]


def op(model, comp, group, layer="transform", refs=()):
    return [{"id": f"top:{model}", "type": "operation", "name": f"build {model}", "model": model, "refs": list(refs), "component": comp,
             "group": group, "layer": layer},
            {"id": f"tobj:{model}", "type": "table", "name": model, "component": comp, "group": group, "layer": layer}]


def comp(i, name, ops=True):
    return {"id": i, "name": name, "type": "component", "layer": "transform", "group": name if ops else "transform", "head": ops,
            "status": "proposed", "items": [], "open_items": [], "replaces": []}


def stored_view(comps, nodes, edges, flows=()):
    return {"nodes": comps, "layers": LAYERS, "flows": list(flows),
            "operations": {"nodes": nodes, "edges": edges, "counts": {"operations": len(nodes) // 2, "built": 0}}}


def test_groups_follow_the_flows_in_both_columns():
    # catches: groups in the order of TARGET.yml or of their names, or a different order in the operations and the model column
    comps = [comp("tn-dw", "A DW"), comp("tn-admin", "B admin", ops=False), comp("tn-src", "Z SRC")]   # TARGET.yml order
    flows = [{"from": "tn-src", "to": "tn-dw"}, {"from": "tn-src", "to": "tn-admin", "kind": "runs"}]
    nodes = op("acme_x", "tn-dw", "A DW", refs=["src_x"]) + op("src_x", "tn-src", "Z SRC")
    edges = [{"from": f"top:{m}", "to": f"tobj:{m}", "kind": "writes"} for m in ("acme_x", "src_x")]
    page = page_view(stored_view(comps, nodes, edges, flows), None, None)
    groups, heads = page["groups"], page["heads"]
    assert [h["label"] for h in heads] == ["transform · operations", "transform"]
    for col in ("transform · operations", "transform"):
        assert [g["label"] for g in sorted(groups, key=lambda g: g["y"]) if g["col"] == col][:2] == ["Z SRC", "A DW"]
    assert [g["label"] for g in sorted(groups, key=lambda g: g["y"]) if g["col"] == "transform · operations"][2] == "transform"
    ys = {(g["label"], g["col"]): g["y"] for g in groups}
    assert ys[("Z SRC", "transform · operations")] == ys[("Z SRC", "transform")] and ys[("A DW", "transform · operations")] == ys[("A DW", "transform")]


def test_each_model_is_on_the_row_of_its_operation_after_the_models_it_refs():
    # catches: a model on another row than its operation, or an operation above a model that it refs
    comps = [comp("tn-int", "INT")]
    nodes = op("a", "tn-int", "INT", refs=["b"]) + op("c", "tn-int", "INT", refs=["a"]) + op("b", "tn-int", "INT")
    edges = [{"from": f"top:{m}", "to": f"tobj:{m}", "kind": "writes"} for m in "abc"]
    out = page_view(stored_view(comps, nodes, edges), None, None)["nodes"]
    by = {n["id"]: n for n in out}
    assert [n["model"] for n in sorted((n for n in out if n["type"] == "operation"), key=lambda n: n["y"])] == ["b", "a", "c"]
    assert all(by[f"top:{m}"]["y"] == by[f"tobj:{m}"]["y"] and by[f"top:{m}"]["x"] < by[f"tobj:{m}"]["x"] for m in "abc")
    assert by["tn-int"]["y"] < by["top:b"]["y"]   # the component leads its group
