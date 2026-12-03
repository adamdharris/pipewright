"""The lineage view: MAP sets the layer and the group of each node, and readers only read them."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_topology import lineage, mermaid  # noqa: E402
from pipewright.graph import CURRENT_LAYERS, LAYERS, TARGET_LAYERS  # noqa: E402


def ent(i, t, name=None, layer=None, **attrs):
    e = {"id": i, "type": t, "name": name or i, "status": "exists", "attrs": attrs, "evidence": [], "in_pipeline": True}
    if layer:
        e["layer"] = {"value": layer, "basis": f"{layer} by the model"}
    return e


def rel(t, a, b):
    return {"id": f"{t}:{a}->{b}", "type": t, "from": a, "to": b, "confidence": "observed"}


def view(entities, relations=()):
    v = lineage({"system": "toy", "entities": entities, "relations": list(relations)}, [])
    return v, {n["id"]: n for n in v["nodes"]}


def test_there_is_one_order_and_each_view_uses_part_of_it():
    assert list(CURRENT_LAYERS) == ["landing", "ingestion", "raw", "transform", "serve", "consume", "other"]
    assert list(TARGET_LAYERS) == ["source", "landing", "ingestion", "raw", "transform", "serve", "consume", "operate"]
    assert all(x in LAYERS for x in CURRENT_LAYERS + TARGET_LAYERS)
    v, _ = view([ent("t", "table", layer="raw")])
    assert v["layers"] == list(CURRENT_LAYERS)


def test_an_operation_takes_the_layer_of_most_of_what_it_writes():
    v, N = view([ent("a", "table", layer="raw"), ent("b", "table", layer="raw"), ent("c", "table", layer="transform"),
                 ent("op", "operation", op_kind="load"), ent("idle", "operation", op_kind="load"), ent("t", "table")],
                [rel("writes", "op", "a"), rel("writes", "op", "b"), rel("writes", "op", "c")])
    assert (N["op"]["layer"], N["op"]["layer_basis"]) == ("raw", "the layer of the objects that it writes")
    assert (N["a"]["layer"], N["a"]["layer_basis"]) == ("raw", "raw by the model")            # the model's layer is kept
    assert (N["idle"]["layer"], N["idle"]["layer_basis"]) == ("other", "an operation that writes no object with a layer")
    assert (N["t"]["layer"], N["t"]["layer_basis"]) == ("other", "no layer in the model")


def test_only_what_an_operation_writes_gives_its_layer():
    # in the view, a read runs from the object to the operation; an operation can also use a stage or an integration
    _, N = view([ent("src", "table", layer="raw"), ent("out", "table", layer="transform"), ent("s1", "stage", layer="ingestion"),
                 ent("s2", "stage", layer="ingestion"), ent("op", "operation", op_kind="dbt_build")],
                [rel("reads", "op", "src"), rel("uses", "op", "s1"), rel("uses", "op", "s2"), rel("writes", "op", "out")])
    assert N["op"]["layer"] == "transform"


def test_each_node_gets_a_group():
    code = ent("file:r:load.sql", "code_file", outside_scope=True, repo="consumer-repo")
    _, N = view([ent("op", "operation", op_kind="load"), ent("file:loader:load.sql", "code_file", repo="loader", path="load.sql"),
                 ent("dbw", "operation", op_kind="database_write"), code,
                 ent("int", "integration"), ent("t", "table", fq="DB.RAW.T"), ent("s", "stage", fq="DB.RAW.S"),
                 ent("d", "declared_object", fq="DB.NEW.D"), ent("loc", "external_location", name="s3://b/p")],
                [rel("implements", "file:loader:load.sql", "op")])
    assert N["op"]["group"] == "load in loader"
    assert N["dbw"]["group"] == "database_write in the database"
    assert N["file:r:load.sql"]["group"] == "consumer code in consumer-repo"
    assert N["int"]["group"] == "integrations and secrets"
    assert (N["t"]["group"], N["s"]["group"], N["d"]["group"]) == ("DB.RAW", "DB.RAW stages", "DB.NEW (declared, not in database)")
    assert N["loc"]["group"] == "s3://b/p"


def test_the_mermaid_view_puts_an_operation_in_the_layer_of_what_it_writes():
    v, _ = view([ent("t", "table", layer="raw"), ent("op", "operation", name="load T", op_kind="load")], [rel("writes", "op", "t")])
    text = mermaid(v)
    raw = text[text.index("subgraph raw"):text.index("end", text.index("subgraph raw"))]
    assert "load T" in raw and "subgraph other" not in text
