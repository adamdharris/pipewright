"""A trace of SCOPE.yml: the route from S3 through the raw tables to the dbt models, the checks of its test,
the queries of its rows and the walk of the proposed load. Through pipewright.trace only."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.graph import CURRENT_LAYERS  # noqa: E402
from pipewright.trace import traces  # noqa: E402


def N(id, layer, type="table", op_kind=None, fq=None):
    return {"id": id, "name": id, "layer": layer, "type": type, "op_kind": op_kind, "fq": fq}


NODES = [N("loc", "landing", "external_location"), N("stage", "ingestion", "stage"), N("load", "raw", "operation", "load"),
         N("dobj", "raw", fq="DB.RAW.DOBJ"), N("other", "raw", fq="DB.RAW.OTHER"), N("integ", "other", "integration"),
         N("b_src", "transform", "operation", "dbt_build"), N("src", "transform"),
         N("w", "transform", "operation", "database_write"), N("w_t", "transform"),
         N("b_srv", "serve", "operation", "dbt_build"), N("srv", "serve")]
E = lambda f, t, k: {"from": f, "to": t, "kind": k, "confidence": "observed"}
EDGES = [E("loc", "stage", "lands_in"), E("stage", "load", "reads"), E("load", "dobj", "writes"), E("stage", "integ", "uses"),
         E("dobj", "b_src", "reads"), E("b_src", "src", "writes"), E("dobj", "w", "reads"), E("w", "w_t", "writes"),
         E("src", "b_srv", "reads"), E("b_srv", "srv", "writes"), E("other", "b_src", "reads")]
TEST = """with
obj as (
    select obj_id from {{ source('acme_raw', 'dobj') }}
    where obj_id = 1
),
expected (check_name, expected) as (
    select * from values
        ('DOBJ rows', '1'),
        ('OBJ_NAME', 'X'),
        ('OTHER rows', '0'),
        ('GONE rows', '0')
),
actual (check_name, actual) as (
              select 'DOBJ rows', count(*)::varchar from obj
    union all select 'OBJ_NAME', max(obj_name) from obj
    union all select 'OTHER rows', count(*)::varchar from {{ source('acme_raw', 'other') }} where id = 1
    union all select 'GONE rows', count(*)::varchar from {{ source('acme_raw', 'gone') }} where id = 1
)"""
TRACE = {"id": "obj-1", "name": "X", "tables": ["DB.RAW.DOBJ", "DB.RAW.GONE"], "test": "docs:t.sql", "target": "tn-raw",
         "runs": [{"against": "DB.RAW", "date": "2026-10-22", "result": "passed", "failed": 0}]}
VIEW = {"layers": list(CURRENT_LAYERS), "nodes": NODES, "edges": EDGES}


def one(t=None, files=None, **kw):
    return traces(VIEW, [t or TRACE], files or {}, **kw)[0]


def test_the_route_is_upstream_of_the_raw_tables_then_the_dbt_nodes_up_to_the_layer():
    t = one(files={"docs:t.sql": {"text": TEST}})
    g = t["groups"]
    assert (g["Source and stage"], g["Raw loads"], g["Raw tables"]) == (["loc", "stage"], ["load"], ["dobj"])
    assert (g["dbt builds"], g["dbt tables"]) == (["b_src"], ["src"])   # not the database write, not the serve layer, not the access relation
    assert t["route"] == ["loc", "stage", "dobj", "load", "b_src", "src"]   # in layer order, then by ID; the map orders it by its layout
    assert (t["name"], t["missing"], t["through"]) == ("X", ["DB.RAW.GONE"], "transform")
    # each check gets the node of the table that it reads: through a step ("from obj") or a source; GONE is not on the map
    assert t["checks"] == [("DOBJ rows", "1", "dobj"), ("OBJ_NAME", "X", "dobj"), ("OTHER rows", "0", None), ("GONE rows", "0", None)]


def test_through_takes_the_route_to_a_later_layer_and_a_trace_with_no_test_has_no_checks():
    t = one({**TRACE, "through": "serve", "runs": []})
    assert t["groups"]["dbt builds"] == ["b_src", "b_srv"] and "srv" in t["route"]
    assert t["runs"] == [] and t["checks"] == []
    assert one({**TRACE, "through": "nowhere"})["through"] == "transform"


COLUMNS = {"dobj": ["OBJ_ID", "OBJ_NAME", "OBJ_USER", "OBJ_PROP_USER", "OBJ_CR_USER_ID", "USERNAME_HINT"]}


def test_a_trace_table_gets_a_read_only_query_without_the_user_columns():
    t = one({**TRACE, "rows": {"db.raw.dobj": "OBJ_ID = 1", "DB.RAW.GONE": "ID = 1"}}, columns=COLUMNS)
    assert list(t["queries"]) == ["dobj"]                                  # a table that is not on the map gets no query
    q = t["queries"]["dobj"]
    assert q["left_out"] == ["OBJ_USER", "OBJ_PROP_USER", "OBJ_CR_USER_ID"] and "_USER" not in q["sql"].split("\n", 1)[1]
    assert "select OBJ_ID, OBJ_NAME, USERNAME_HINT\nfrom DB.RAW.DOBJ\nwhere OBJ_ID = 1\nlimit 100;" in q["sql"]


def query(filt, columns=COLUMNS):
    return one({**TRACE, "rows": {"DB.RAW.DOBJ": filt}}, columns=columns)["queries"]["dobj"]


def test_a_filter_that_is_not_one_read_only_condition_on_the_table_gets_no_query():
    assert "sql" in query("OBJ_ID = 1 and trim(OBJ_NAME) = 'a b-c'")
    for bad in ("OBJ_ID = 1; drop table T", "OBJ_ID = 1 -- x", "OBJ_ID = 1 or OBJ_ID in (select 1)", "OBJ_ID = 1 /* x */"):
        assert "read-only" in query(bad)["error"], bad
    assert "OTHER" in query("OTHER = 1")["error"]                          # a column that the table does not have
    assert "not known" in query("OBJ_ID = 1", columns={})["error"]        # no columns: the user columns cannot be left out


def test_each_route_node_knows_where_the_data_of_the_object_comes_from_and_goes():
    r = one(files={"docs:t.sql": {"text": TEST}})["roles"]
    assert r["dobj"] == {"from": [["load", "writes"]], "to": [["b_src", "reads"]]}   # not the database write: it is not on the route
    assert r["stage"]["from"] == [["loc", "lands_in"]] and "integ" not in r   # the access relation is not on the route


LOAD = """{% macro load(batch_id) %}
  {% for t in var('tables') %}
    {% set rel = batch_id | replace('-', '/') ~ '/' ~ t.file %}
    {% set h = run_query("select distinct metadata$file_content_key from @DB.L.LANDING/" ~ rel) %}
    {% do run_query("copy into DB.L." ~ t.table ~ " (A, BATCH_ID, SOURCE_FILE, SOURCE_LINE) from (select $1, '" ~ batch_id ~ "', metadata$filename, metadata$file_row_number from @DB.L.LANDING/" ~ rel ~ ")") %}
    {% do run_query("insert into DB.L.MANIFEST select '" ~ rel ~ "'") %}
  {% endfor %}
{% endmacro %}"""


def test_the_target_walk_comes_from_a_dry_run_of_the_proposed_load():
    moves = {"loc": ["tn-landing"], "stage": ["tn-stage"], "load": ["tn-load"], "dobj": ["tn-load", "tn-raw"], "src": ["tn-models"]}
    files = {"docs:t.sql": {"text": TEST + "{{ var('batch_id', none) }}"}, "docs:load.sql": {"ref": "docs:load.sql", "text": LOAD},
             "docs:load.yml": {"ref": "docs:load.yml", "text": "tables: [{table: DOBJ, file: E1/DOBJ.csv.gz}, {table: OTHER, file: OTHER.csv.gz}]"}}
    t = {**TRACE, "next_batch": "2026-06-03", "rows": {"DB.RAW.DOBJ": "ID = 1 or ID = 2"}, "source": {"file": "s3://b/OLD/E1/DOBJ.csv.gz", "line": 7},
         "dry_run": {"component": "tn-load", "macro": "docs:load.sql", "vars": "docs:load.yml", "call": "load('{batch}')", "landing": "s3://b/acme/"}}
    w = one(t, files, moves=moves)["walk"]
    assert w["roles"] == {"tn-landing": "landing", "tn-stage": "stage", "tn-load": "load", "tn-raw": "raw", "tn-models": "route"}
    f = w["tables"]["DOBJ"][0]   # OTHER is not a table of the trace
    assert list(w["tables"]) == ["DOBJ"] and (f["rel"], f["inbatch"], f["object_file"]) == ("2026/06/03/E1/DOBJ.csv.gz", "E1/DOBJ.csv.gz", True)
    assert f["added"]["BATCH_ID"] == "2026-06-03" and f["added"]["SOURCE_FILE"] == "2026/06/03/E1/DOBJ.csv.gz" and f["added"]["SOURCE_LINE"].startswith("7 ")
    assert [x.split()[0] for x in f["statements"]] == ["select", "copy", "insert"] and w["object_folder"] == "E1"
    assert w["raw"]["DOBJ"] == {"table": "DB.L.DOBJ", "filter": "(ID = 1 or ID = 2) and BATCH_ID = '2026-06-03'"}
    assert w["test_command"] == 'dbt test --select t --vars "{batch_id: 2026-06-03}"'


def test_a_trace_without_a_dry_run_has_no_walk_and_a_failed_dry_run_says_why():
    assert one()["walk"] == {}
    t = {**TRACE, "next_batch": "2026-06-03", "dry_run": {"component": "tn-load", "macro": "docs:gone.sql", "vars": "docs:gone.yml", "call": "load('{batch}')"}}
    assert "not found" in one(t)["walk"]["error"]


def test_walk_routes_for_example_trace():
    """A versioned path that no pattern matches is not shown."""
    fdir = Path(__file__).resolve().parent / "fixtures" / "dryrun"
    files = {
        "repo:macros/load/load_raw.sql": {"text": (fdir / "load_raw.sql").read_text(encoding="utf-8")},
        "repo:dbt_project.yml": {"text": (fdir / "dbt_project.yml").read_text(encoding="utf-8")},
        "repo:models/source/legislation/_legislation__sources.yml": {"text": (fdir / "_legislation__sources.yml").read_text(encoding="utf-8")},
    }
    t = {
        "id": "inforce-version",
        "name": "A new version of an instrument in force",
        "tables": ["RAW_DB.LEGISLATION.INFORCE_XML"],
        "target": "tn-raw",
        "dry_run": {
            "component": "tn-load",
            "macro": "repo:macros/load/load_raw.sql",
            "vars": "repo:dbt_project.yml",
            "sources": ["repo:models/source/legislation/_legislation__sources.yml"],
            "call": "load_raw()",
            "landing": "s3://example-legislation-landing/legislation/",
            "stop_at": "raw",
            "now": "2026-10-27T14:30:00+10:00",
            "landing_paths": [
                "reference/inforce/act-1994-001.xml",
                "act-1994-001/2026-10-27/history/act-1994-001.xml",
                "rss/epub/epub_20261027_011000.xml",
                "act-1994-001/2026-10-27/act-1994-001.xml",
            ],
        },
    }
    w = one(t, files)["walk"]
    assert w["routes"] == [
        {"path": "reference/inforce/act-1994-001.xml", "tables": ["INFORCE_XML"], "result": "routed"},
        {"path": "act-1994-001/2026-10-27/history/act-1994-001.xml", "tables": ["HISTORY_XML"], "result": "routed"},
        {"path": "rss/epub/epub_20261027_011000.xml", "tables": ["FEED_XML"], "result": "routed"},
        {"path": "act-1994-001/2026-10-27/act-1994-001.xml", "tables": [], "result": "unrouted"},
    ]


def test_path_matching_two_tables_is_ambiguous():
    """A file loads into two raw tables."""
    macro = """{% macro load() %}
      {% do run_query("copy into DB.S.T1 (A) from (select $1 from @S) files = ('dup.xml')") %}
      {% do run_query("copy into DB.S.T2 (A) from (select $1 from @S) files = ('dup.xml')") %}
    {% endmacro %}"""
    files = {"macro.sql": {"text": macro}, "vars.yml": {"text": "{}\n"}}
    t = {
        "id": "t-dup", "name": "Dup", "tables": ["DB.S.T1"], "target": "tn-raw",
        "dry_run": {
            "component": "tn-load", "macro": "macro.sql", "vars": "vars.yml",
            "call": "load()", "landing": "s3://b/", "landing_paths": ["dup.xml"],
        },
    }
    w = one(t, files)["walk"]
    assert w["routes"] == [{"path": "dup.xml", "tables": ["T1", "T2"], "result": "ambiguous"}]


def test_path_in_fail_gives_manifest_failed_and_quarantine_insert_and_warning():
    """The dry run hides the D-020 path."""
    fdir = Path(__file__).resolve().parent / "fixtures" / "dryrun"
    files = {
        "macro.sql": {"text": (fdir / "load_raw.sql").read_text(encoding="utf-8")},
        "vars.yml": {"text": (fdir / "dbt_project.yml").read_text(encoding="utf-8")},
        "src.yml": {"text": (fdir / "_legislation__sources.yml").read_text(encoding="utf-8")},
    }
    t = {
        "id": "t-fail", "name": "Fail", "tables": ["RAW_DB.LEGISLATION.INFORCE_XML"], "target": "tn-raw",
        "next_batch": "20261027-143000",
        "dry_run": {
            "component": "tn-load", "macro": "macro.sql", "vars": "vars.yml", "sources": ["src.yml"],
            "call": "load_raw()", "landing": "s3://example-legislation-landing/legislation/", "now": "2026-10-27T14:30:00+10:00",
            "landing_paths": ["reference/inforce/act-1994-001.xml"],
            "fail": ["reference/inforce/act-1994-001.xml"],
        },
    }
    w = one(t, files)["walk"]
    stmts = w["tables"]["INFORCE_XML"][0]["statements"]
    assert any("insert into" in s.lower() and "batch_manifest" in s.lower() and "'failed'" in s for s in stmts)
    assert any("insert into" in s.lower() and "inforce_xml_quarantine" in s.lower() for s in stmts)
    assert any("failed, in quarantine" in m for m in w.get("warnings", []))


def test_tables_exist_false_gives_error_naming_missing_tables():
    """A dry run passes when the owner role has not made the tables."""
    fdir = Path(__file__).resolve().parent / "fixtures" / "dryrun"
    files = {
        "macro.sql": {"text": (fdir / "load_raw.sql").read_text(encoding="utf-8")},
        "vars.yml": {"text": (fdir / "dbt_project.yml").read_text(encoding="utf-8")},
        "src.yml": {"text": (fdir / "_legislation__sources.yml").read_text(encoding="utf-8")},
    }
    t = {
        "id": "t-tables", "name": "Tables", "tables": ["RAW_DB.LEGISLATION.INFORCE_XML"], "target": "tn-raw",
        "dry_run": {
            "component": "tn-load", "macro": "macro.sql", "vars": "vars.yml", "sources": ["src.yml"],
            "call": "load_raw()", "landing": "s3://b/", "tables_exist": False,
        },
    }
    w = one(t, files)["walk"]
    assert "error" in w
    assert "these tables do not exist" in w["error"]
    assert "BATCH_MANIFEST" in w["error"]


def test_stop_at_raw_has_no_test_command():
    """The new layer stop breaks the current trace."""
    moves = {"loc": ["tn-landing"], "stage": ["tn-stage"], "load": ["tn-load"], "dobj": ["tn-load", "tn-raw"], "src": ["tn-models"]}
    files = {"docs:t.sql": {"text": TEST + "{{ var('batch_id', none) }}"}, "docs:load.sql": {"ref": "docs:load.sql", "text": LOAD},
             "docs:load.yml": {"ref": "docs:load.yml", "text": "tables: [{table: DOBJ, file: E1/DOBJ.csv.gz}, {table: OTHER, file: OTHER.csv.gz}]"}}
    t = {**TRACE, "next_batch": "2026-06-03", "rows": {"DB.RAW.DOBJ": "ID = 1"}, "source": {"file": "s3://b/OLD/E1/DOBJ.csv.gz", "line": 7},
         "dry_run": {"component": "tn-load", "macro": "docs:load.sql", "vars": "docs:load.yml", "call": "load('{batch}')", "landing": "s3://b/acme/",
                     "stop_at": "raw"}}
    w = one(t, files, moves=moves)["walk"]
    assert "test_command" not in w


def test_stop_at_invalid_layer_gives_error_listing_valid_layers():
    """A typing error stops at a wrong layer with no message."""
    t = {**TRACE, "dry_run": {"component": "tn-load", "macro": "m.sql", "vars": "v.yml", "call": "load()", "stop_at": "invalid_layer"}}
    w = one(t, {})["walk"]
    assert "error" in w
    assert "not a target layer" in w["error"]
    assert "Valid layers:" in w["error"] and "transform" in w["error"]
