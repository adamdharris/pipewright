"""The current-state model: built from evidence records, checked through build() only.

A toy pipeline: a stage lands files from S3, a COPY INTO loads the raw table T, the dbt model M reads T
as a source, and the view V reads M. Next to it: a raw table U that nothing writes, a stage that shares
the integration of the pipeline stage, and a table X that only the query history writes.
The landing reads use a stage of their own, with a listing of its folders.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_model import build  # noqa: E402

_n = [0]


def ev(kind, subject, *, location=None, excerpt="", relevant=True, source=None, **attrs):
    """One evidence record. A location with a path (repo:path:line) makes it a repository record."""
    _n[0] += 1
    location = location or f"conn:{subject}"
    return {"id": f"E-{_n[0]}", "source": source or ("repo" if location.count(":") >= 2 else "db"), "kind": kind, "subject": subject,
            "location": location, "excerpt": excerpt, "attrs": attrs, "relevant": relevant}


def pipeline() -> list[dict]:
    return [
        ev("db_table", "DB.RAW.T"), ev("db_table", "DB.RAW.U"), ev("db_table", "DB.STG.M"), ev("db_view", "DB.SRV.V"),
        ev("db_integration", "INT1"),
        ev("db_stage", "DB.RAW.S", url="s3://bucket/landing/", storage_integration="INT1"),
        ev("db_stage", "DB.OTHER.S2", storage_integration="INT1"),
        ev("copy_into", "DB.RAW.T", location="loader:load.sql:3", stages=["DB.RAW.S"]),
        ev("db_connection_profile", "dev", location="dbt:profiles.yml:1", is_default_target=True, database="DB", schema="PUBLIC"),
        ev("dbt_project", "proj", location="dbt:dbt_project.yml:1", name="proj", models_config={"proj": {"staging": {"+schema": "STG"}}}),
        ev("dbt_source_def", "raw.t", location="dbt:models/sources.yml:4", database="DB", schema="RAW", table="T"),
        ev("dbt_source", "raw.t", location="dbt:models/staging/m.sql:2", file_kind="dbt_model_sql"),
        ev("db_view_definition", "DB.SRV.V", definition="select * from DB.STG.M"),
        ev("db_table", "DB.OTHER.X"),
        ev("db_writer", "DB.OTHER.X", role="ADMIN_JOB", method="query_text", query_type="INSERT", queries=2,
           first_write="2026-01-01", last_write="2026-02-01"),
    ]


def ents(model):
    return {e["id"]: e for e in model["entities"]}


def rels(model):
    return {r["id"]: r for r in model["relations"]}


# ------------------------------------------------------------------ layers


def test_each_data_object_gets_a_layer_with_its_basis():
    E = ents(build(pipeline(), "toy")[0])
    layer = {i: (E[i]["layer"]["value"], E[i]["layer"]["basis"]) for i in E if E[i].get("layer")}
    assert layer["loc:s3://bucket/landing"] == ("landing", "location of a stage")
    assert layer["obj:DB.RAW.S"] == ("ingestion", "stage")
    assert layer["obj:DB.RAW.T"] == ("raw", "written by a load operation")
    assert layer["obj:DB.STG.M"] == ("transform", "written by a dbt build")
    assert layer["obj:DB.SRV.V"] == ("serve", "view outside the dbt project")


def test_a_table_that_nothing_writes_takes_the_layer_of_its_schema():
    E = ents(build(pipeline(), "toy")[0])
    assert E["obj:DB.RAW.U"]["layer"] == {"value": "raw", "basis": "other objects in the same schema"}
    assert "layer" not in E["obj:DB.OTHER.X"]          # its schema has no object with a layer


def test_a_dbt_source_is_raw_when_no_load_writes_it():
    evidence = [e for e in pipeline() if e["kind"] != "copy_into"]
    E = ents(build(evidence, "toy")[0])
    assert E["obj:DB.RAW.T"]["layer"] == {"value": "raw", "basis": "declared as a dbt source"}


# ------------------------------------------------------------------ pipeline membership


def test_data_flow_from_an_operation_makes_the_pipeline():
    E = ents(build(pipeline(), "toy")[0])
    member = {i for i, e in E.items() if e["in_pipeline"]}
    assert {"loc:s3://bucket/landing", "obj:DB.RAW.S", "obj:DB.RAW.T", "obj:DB.STG.M", "obj:DB.SRV.V"} <= member
    assert {"op:build:dbt:m", "op:view:DB.SRV.V"} <= member and any(i.startswith("op:load:") for i in member)


def test_an_attached_object_joins_the_pipeline_but_does_not_extend_it():
    E = ents(build(pipeline(), "toy")[0])
    assert E["int:INT1"]["in_pipeline"]                 # the pipeline stage uses it
    assert not E["obj:DB.OTHER.S2"]["in_pipeline"]      # it uses the same integration, but no data flows to it
    assert not E["obj:DB.RAW.U"]["in_pipeline"]


def test_a_write_found_only_in_the_query_history_does_not_start_a_lineage():
    E = ents(build(pipeline(), "toy")[0])
    assert not E["op:dbwrite:DB.OTHER.X:ADMIN_JOB"]["in_pipeline"] and not E["obj:DB.OTHER.X"]["in_pipeline"]
    # the same kind of write joins the lineage when it writes a pipeline object
    evidence = pipeline() + [ev("db_writer", "DB.RAW.T", role="ETL", method="access_history", query_type="INSERT", queries=1,
                                first_write="2026-01-01", last_write="2026-01-02")]
    assert ents(build(evidence, "toy")[0])["op:dbwrite:DB.RAW.T:ETL"]["in_pipeline"]


# ------------------------------------------------------------------ coverage


def coverage_of(evidence):
    model, coverage = build(evidence, "toy")
    return {r["evidence"]: r for r in coverage["rows"]}, coverage["summary"]


def test_every_relevant_record_of_the_pipeline_is_accounted_for():
    rows, summary = coverage_of(pipeline())
    assert summary["unaccounted"] == 0 and summary["relevant"] == len(pipeline()) == len(rows)


def test_a_record_that_no_rule_handles_is_unaccounted():
    odd = ev("mystery_kind", "DB.RAW.T")
    rows, summary = coverage_of(pipeline() + [odd])
    assert rows[odd["id"]]["status"] == "unaccounted" and rows[odd["id"]]["reason"] == "no handler for this evidence kind"
    assert summary["unaccounted"] == 1


def test_context_unresolved_and_not_relevant_records_are_kept_apart():
    searched, missing_view, other = ev("searched_none", "DB tasks"), ev("db_view_definition", "DB.SRV.GONE", definition="select 1"), \
        ev("db_table", "ELSE.S.Y", relevant=False)
    rows, summary = coverage_of(pipeline() + [searched, missing_view, other])
    assert rows[searched["id"]]["status"] == "context"
    assert (rows[missing_view["id"]]["status"], rows[missing_view["id"]]["reason"]) == ("unresolved", "view not in the model")
    assert other["id"] not in rows and summary["not_relevant"] == 1
    assert rows[pipeline_id(rows, "DB.RAW.T", "db_table")]["status"] == "used"


def pipeline_id(rows, subject, kind):
    return next(i for i, r in rows.items() if r["subject"] == subject and r["kind"] == kind)


# ------------------------------------------------------------------ confidence


def test_a_relation_found_twice_keeps_the_higher_confidence_and_both_methods():
    by_text = ev("db_writer", "DB.RAW.T", role="ETL", method="query_text", query_type="INSERT", queries=3,
                 first_write="2026-01-01", last_write="2026-03-01")
    by_access = ev("db_writer", "DB.RAW.T", role="ETL", method="access_history", query_type="MERGE", queries=1,
                   first_write="2026-02-01", last_write="2026-02-02")
    for order in ([by_text, by_access], [by_access, by_text]):
        model = build(pipeline() + order, "toy")[0]
        r = rels(model)["writes:op:dbwrite:DB.RAW.T:ETL->obj:DB.RAW.T"]
        assert r["confidence"] == "observed"
        assert sorted(r["resolution"]) == ["query history: access_history", "query history: query_text"]
        assert sorted(r["evidence"]) == sorted([by_text["id"], by_access["id"]])
        op = ents(model)["op:dbwrite:DB.RAW.T:ETL"]["attrs"]
        assert (op["queries"], op["query_types"], op["first_write"], op["last_write"]) == (4, ["INSERT", "MERGE"], "2026-01-01", "2026-03-01")


def test_a_name_resolved_through_the_dbt_profile_is_resolved_not_observed():
    R = rels(build(pipeline(), "toy")[0])
    assert R["writes:op:build:dbt:m->obj:DB.STG.M"]["confidence"] == "resolved"       # dbt materialisation: +schema STG
    assert R["declares_source:dbt:dbt:proj->obj:DB.RAW.T"]["confidence"] == "observed"  # the source names DB.RAW.T in full
    assert R["reads:op:view:DB.SRV.V->obj:DB.STG.M"]["confidence"] == "observed"


# ------------------------------------------------------------------ landing reads: which folders of a stage code reads


def read_marks(folders, *refs):
    """The read mark of each folder of a stage listing, after code with these stage references."""
    evidence = [ev("db_stage", "DB.STG.S3_SALES"), ev("landing_listing", "DB.STG.S3_SALES", folders=[{"folder": f} for f in folders])]
    evidence += [ev(kind, "DB.STG.S3_SALES", location=f"loader:load.sql:{i}", excerpt=x, **({"usage": usage} if usage else {}))
                 for i, (x, kind, usage) in enumerate((r if isinstance(r, tuple) else (r, "stage_ref", None)) for r in refs)]
    stage = ents(build(evidence, "toy")[0])["obj:DB.STG.S3_SALES"]
    return {f["folder"]: f["read_by_code"] for f in stage["attrs"]["landing"]["folders"]}


def test_a_path_names_its_folder_and_other_folders_are_not_read():
    assert read_marks([".", "ORDERS", "Permits_Dev"], "FROM @db.stg.S3_SALES/SALES.csv.gz", "LOCATION=>'@stg.S3_SALES/ORDERS/DOBJ.csv.gz'")         == {".": "named", "ORDERS": "named", "Permits_Dev": "no"}


def test_a_reference_with_no_path_can_read_any_folder():
    # COPY ... FROM @stage with PATTERN on the next line: the evidence line has no path
    assert read_marks([".", "Permits_Dev"], "@stg.S3_SALES", "FROM @stg.S3_SALES/SALES.csv.gz") == {".": "named", "Permits_Dev": "maybe"}


def test_comments_and_list_statements_do_not_count():
    assert read_marks([".", "ORDERS"], ("# runs COPY INTO from the stage (@db.stg.S3_SALES) using <file>", "consumer_reference", "comment"),
                      "-- select $1 from @stg.S3_SALES", "list @stg.S3_SALES pattern = '.*DMDL.csv.gz';") == {".": "no", "ORDERS": "no"}


def test_a_folder_path_reads_the_folders_below_it():
    assert read_marks(["legislation/rss", "legislation/reference", "permits/2026"], "FROM @stg.S3_SALES/legislation/")         == {"legislation/rss": "named", "legislation/reference": "named", "permits/2026": "no"}


# ------------------------------------------------------------------ dbt projects: folder schemas, templated loads, graph loads


def dbt_models(project_path, macro_defs=(), objects=("DB.PUBLIC_STG.M",)):
    """A dbt project with the folder staging (+schema stg) and its model m, the profile schema PUBLIC, and these tables."""
    base = project_path.rsplit("/", 1)[0] + "/" if "/" in project_path else ""
    return [ev("db_table", fq) for fq in objects] + [
        ev("db_connection_profile", "dev", location=f"dbt:{base}profiles.yml:1", is_default_target=True, database="DB", schema="PUBLIC"),
        ev("dbt_project", "proj", location=f"dbt:{project_path}:1", name="proj", models_config={"proj": {"staging": {"+schema": "stg"}}}),
        ev("dbt_materialized", "table", location=f"dbt:{base}models/staging/m.sql:1", file_kind="dbt_model_sql"),
    ] + [ev("dbt_macro_def", "generate_schema_name", location=f"dbt:{p}:1", relevant=False, file_kind="dbt_macro") for p in macro_defs]


def build_writes(evidence):
    return {r["to"] for r in build(evidence, "toy")[0]["relations"] if r["type"] == "writes" and r["from"] == "op:build:dbt:m"}


def test_a_folder_schema_applies_to_a_dbt_project_in_a_subfolder():
    # catches: the model folder read as the second part of the repository path (dbt/models/...), so "models", not "staging"
    assert build_writes(dbt_models("dbt/dbt_project.yml")) == {"obj:DB.PUBLIC_STG.M"}
    assert build_writes(dbt_models("dbt_project.yml")) == {"obj:DB.PUBLIC_STG.M"}


def test_a_folder_schema_is_named_as_dbt_names_it_unless_the_project_overrides_generate_schema_name():
    # catches: +schema stg used as it is written, where dbt's default macro builds into <target schema>_stg
    both = ("DB.PUBLIC_STG.M", "DB.STG.M")
    assert build_writes(dbt_models("dbt_project.yml", objects=both)) == {"obj:DB.PUBLIC_STG.M"}
    assert build_writes(dbt_models("dbt_project.yml", ["macros/generate_schema_name.sql"], objects=both)) == {"obj:DB.STG.M"}
    # the override of a package, or of another project, does not name the schemas of this one
    other = ["dbt/dbt_packages/x/macros/g.sql", "other/macros/g.sql"]
    assert build_writes(dbt_models("dbt/dbt_project.yml", other, objects=both)) == {"obj:DB.PUBLIC_STG.M"}
    # when only the other form is in the database (a macro that the scan cannot see), that one is the output
    assert build_writes(dbt_models("dbt_project.yml", objects=("DB.STG.M",))) == {"obj:DB.STG.M"}
    assert build_writes(dbt_models("dbt_project.yml", objects=())) == {"decl:DB.PUBLIC_STG.M"}


def test_a_templated_copy_into_target_resolves_through_the_model_hooks_that_call_its_macro():
    # catches: COPY INTO {{ table }} left unresolved, so the raw tables have no producer and no source is loaded by the project
    evidence = [ev("db_table", "DB.RAW.ACTS"), ev("db_table", "DB.RAW.CITES"),
                ev("db_connection_profile", "dev", location="dbt:profiles.yml:1", is_default_target=True, database="DB", schema="PUBLIC"),
                ev("dbt_project", "proj", location="dbt:dbt_project.yml:1", name="proj", models_config={}),
                ev("dbt_source_def", "leg.acts", location="dbt:models/sources.yml:4", database="DB", schema="RAW", table="ACTS"),
                ev("dbt_source_def", "leg.cites", location="dbt:models/sources.yml:9", database="DB", schema="RAW", table="CITES"),
                ev("copy_into", "{{ table }}", location="dbt:macros/load_raw.sql:4", file_kind="dbt_macro", stages=[],
                   mode="replace (table recreated before load)",
                   target_binding={"call": "source", "args": ["leg", {"param": 0}], "macro": "load_raw"})]
    for t in ("acts", "cites", "missing"):
        evidence.append(ev("dbt_hook", "pre_hook", location=f"dbt:models/src_{t}.sql:1", file_kind="dbt_model_sql", key="pre_hook",
                           runs=True, macros=["load_raw"], value="\"{{ load_raw('" + t + "') }}\""))
    model, _ = build(evidence, "toy")
    load = next(e for e in model["entities"] if e["id"].startswith("op:load:"))
    assert {r["to"] for r in model["relations"] if r["type"] == "writes" and r["from"] == load["id"]} == {"obj:DB.RAW.ACTS", "obj:DB.RAW.CITES"}
    assert load["attrs"]["mode"] == "replace (table recreated before load)"


def test_a_script_that_writes_the_graph_is_a_graph_load_and_detach_delete_is_a_full_reload():
    # catches: a graph write that counts only inside a pipeline operation, so the full reload of a loader script is not seen
    evidence = [ev("graph_write", "CREATE CONSTRAINT", location="r:graph/load.py:5", file_kind="python"),
                ev("graph_write", "DETACH DELETE", location="r:graph/load.py:7", file_kind="python"),
                ev("graph_write", "CREATE (", location="r:graph/load.py:9", file_kind="python"),
                ev("graph_driver", "GraphDatabase.driver(", location="r:graph/load.py:20", file_kind="python")]
    model, _ = build(evidence, "toy")
    E, R = ents(model), rels(model)
    op = "op:graph_load:r:graph/load.py"
    assert E[op]["attrs"]["op_kind"] == "graph_load" and E[op]["in_pipeline"]
    assert R[f"writes:{op}->ext:graph:r"]["attrs"]["full_reload"] is True
    assert f"implements:file:r:graph/load.py->{op}" in R
    # a script that only adds to the graph is a graph load, but not a full reload
    model, _ = build([ev("graph_write", "MERGE (", location="r:graph/add.py:3", file_kind="python")], "toy")
    assert not rels(model)["writes:op:graph_load:r:graph/add.py->ext:graph:r"]["attrs"].get("full_reload")


def test_graph_statements_are_relevant_in_a_file_that_names_a_seed_keyword(tmp_path):
    # catches: graph lines dropped as not relevant because the line of the statement itself names no seed keyword
    import discover_repos
    from pipewright.core import EvidenceLog, Relevance
    code = 'RESET = "MATCH (n) DETACH DELETE n"\nfrom neo4j import GraphDatabase\n'
    for name, text, want in (("load.py", '"""Load the legislation graph."""\n' + code, True), ("other.py", code, False)):
        log = EvidenceLog(tmp_path / f"{name}.jsonl")
        discover_repos.RepoScanner({"name": "repo", "path": str(tmp_path)}, Relevance(["legislation"]), [], log).scan_python(name, text, "python")
        assert {e.kind: e.relevant for e in log.items.values()} == {"graph_write": want, "py_import": want}, name
