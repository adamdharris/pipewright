"""The dry run of a dbt macro: Jinja with mock queries. Nothing connects to a database."""
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.dryrun import DryRunError, Scenario, copy_columns, project_vars, run_macro, sources_graph  # noqa: E402

MACRO = """{% macro load(batch_id) %}
  {% set path = '@DB.S.LANDING/' ~ batch_id | replace('-', '/') ~ '/T.csv.gz' %}
  {% set h = run_query("select distinct metadata$file_content_key from " ~ path) %}
  {% if h.rows | length == 0 %}{{ exceptions.raise_compiler_error('missing') }}{% endif %}
  {% set seen = run_query("select count(*) from DB.S.MANIFEST") %}
  {% if seen.rows[0][0] > 0 %}{{ return('already') }}{% endif %}
  {% set r = run_query("copy into DB.S.T (A, B, BATCH_ID, SOURCE_FILE) from (select $1, $2, '" ~ batch_id ~ "', metadata$filename from " ~ path ~ ")") %}
  {% do run_query("insert into DB.S.MANIFEST select '" ~ batch_id ~ "', " ~ r.rows[0]['rows_loaded']) %}
  {{ return(var('raw').schema) }}
{% endmacro %}"""


def test_the_dry_run_records_the_statements_with_the_answers_of_a_first_load():
    st = run_macro(MACRO, {"raw": {"schema": "S"}}, "load('2026-06-03')")
    assert [s.split()[0] for s in st] == ["select", "select", "copy", "insert"]
    assert "@DB.S.LANDING/2026/06/03/T.csv.gz" in st[0] and st[3].endswith("'2026-06-03', <rows loaded>")


def test_the_columns_that_a_copy_adds_to_the_file_columns():
    st = run_macro(MACRO, {"raw": {"schema": "S"}}, "load('2026-06-03')")
    c = copy_columns(st[2])
    assert c == {"table": "DB.S.T", "path": "@DB.S.LANDING/2026/06/03/T.csv.gz", "added": {"BATCH_ID": "'2026-06-03'", "SOURCE_FILE": "metadata$filename"}}
    assert copy_columns("select 1") is None


def test_a_call_that_is_not_one_macro_call_or_a_compiler_error_stops_the_dry_run():
    with pytest.raises(DryRunError):
        run_macro(MACRO, {}, "load('x'); drop table T")
    with pytest.raises(DryRunError, match="compiler error|missing"):
        run_macro("{% macro m() %}{{ exceptions.raise_compiler_error('missing') }}{% endmacro %}", {}, "m()")


HEADER = """{% macro load(name) %}
  {% set path = '@S/' ~ name ~ '.csv.gz' %}
  {% set hc = run_query("select count(*), listagg(d) from table(infer_schema(location => '" ~ path ~ "'))") %}
  {% if hc.rows[0][0] > 0 %}{% do run_query("insert into M select 'failed', '" ~ hc.rows[0][1] ~ "'") %}{{ return('failed') }}{% endif %}
  {% do run_query("copy into T (A) from (select $1 from " ~ path ~ ")") %}
{% endmacro %}"""


def test_a_header_check_finds_no_difference_in_a_first_load():
    st = run_macro(HEADER, {}, "load('T')")
    assert [s.split()[0] for s in st] == ["select", "copy"]


def test_the_answer_hook_plays_a_file_whose_header_differs():
    bad = lambda sql: [[1, "extra C at 2"]] if "infer_schema" in sql else None
    st = run_macro(HEADER, {}, "load('T')", answer=bad)
    assert [s.split()[0] for s in st] == ["select", "insert"] and st[1].endswith("'extra C at 2'")   # no copy


# A macro that reads its tables from a dbt source, as load_raw() in the dbt layout does: the tables and the
# columns come from graph.sources, the names from var('raw') in dbt_project.yml.
FROM_SOURCE = """{% macro load(batch_id) %}
  {% for node in graph.sources.values() if node.source_name == 'raw' and node.config.meta.get('load') %}
    {% set cols = [] %}
    {% for c in node.columns.values() %}{% do cols.append(c.name | upper ~ ' ' ~ c.data_type ~ (' DEFAULT ' ~ c.config.meta.default if c.config.meta.get('default') else '')) %}{% endfor %}
    {% do run_query('create table if not exists ' ~ var('raw').schema ~ '.' ~ node.identifier | upper ~ ' (' ~ cols | join(', ') ~ ')') %}
  {% endfor %}
{% endmacro %}"""
SOURCES = {"version": 2, "sources": [{"name": "raw", "tables": [
    {"name": "dobj", "config": {"meta": {"load": {"file": "DOBJ.csv.gz"}}},
     "columns": [{"name": "obj_id", "data_type": "NUMBER(10,0)"},
                 {"name": "obj_flag", "data_type": "VARCHAR(1)", "config": {"meta": {"default": "' '"}}}]},
    {"name": "desc_entity"}]}]}


def test_a_dbt_project_gives_its_vars_and_a_vars_file_is_used_as_it_is():
    assert project_vars({"name": "acme_model", "vars": {"raw": {"schema": "S"}}, "models": {}}) == {"raw": {"schema": "S"}}
    assert project_vars({"raw": {"schema": "S"}, "tables": []}) == {"raw": {"schema": "S"}, "tables": []}
    assert project_vars(None) == {}


def test_graph_sources_give_the_tables_and_columns_of_a_source_in_file_order():
    g = sources_graph([SOURCES, None])
    assert list(g["sources"]) == ["source.raw.dobj", "source.raw.desc_entity"] and g["nodes"] == {}
    assert list(g["sources"]["source.raw.dobj"]["columns"]) == ["obj_id", "obj_flag"]
    st = run_macro(FROM_SOURCE, project_vars({"name": "p", "vars": {"raw": {"schema": "S"}}}), "load('2026-06-03')", graph=g)
    assert st == ["create table if not exists S.DOBJ (OBJ_ID NUMBER(10,0), OBJ_FLAG VARCHAR(1) DEFAULT ' ')"]   # desc_entity has no load


def test_with_no_graph_a_macro_finds_no_source():
    assert run_macro(FROM_SOURCE, {"raw": {"schema": "S"}}, "load('2026-06-03')") == []


def test_run_macro_renders_load_raw_fixture_with_scenario_and_copies():
    """The context lacks pytz, warn or a mock answer."""
    fixture_dir = Path(__file__).resolve().parent / "fixtures" / "dryrun"
    macro_text = (fixture_dir / "load_raw.sql").read_text(encoding="utf-8")
    proj = yaml.safe_load((fixture_dir / "dbt_project.yml").read_text(encoding="utf-8"))
    sources = yaml.safe_load((fixture_dir / "_legislation__sources.yml").read_text(encoding="utf-8"))
    graph = sources_graph([sources])
    variables = project_vars(proj)
    sc = Scenario(
        landing="s3://example-legislation-landing/legislation/",
        landing_paths=[
            "reference/inforce/act-1994-001.xml",
            "act-1994-001/2026-10-27/history/h.xml",
            "rss/epub/epub_20261027_011000.xml",
            "act-1994-001/2026-10-27/act-1994-001.xml",
        ],
        now="2026-10-27T14:30:00+10:00",
    )
    st = run_macro(macro_text, variables, "load_raw()", scenario=sc, graph=graph)
    copies = [copy_columns(s) for s in st if s.strip().lower().startswith("copy into")]
    tables = [c["table"].upper().rsplit(".", 1)[-1] for c in copies if c]
    assert tables == ["INFORCE_XML", "HISTORY_XML", "FEED_XML"]


def test_two_renders_with_same_now_give_same_statements_and_batch_id():
    """The batch ID uses the real clock."""
    fixture_dir = Path(__file__).resolve().parent / "fixtures" / "dryrun"
    macro_text = (fixture_dir / "load_raw.sql").read_text(encoding="utf-8")
    proj = yaml.safe_load((fixture_dir / "dbt_project.yml").read_text(encoding="utf-8"))
    sources = yaml.safe_load((fixture_dir / "_legislation__sources.yml").read_text(encoding="utf-8"))
    graph = sources_graph([sources])
    variables = project_vars(proj)
    sc1 = Scenario(
        landing="s3://example-legislation-landing/legislation/",
        landing_paths=["reference/inforce/act-1994-001.xml"],
        now="2026-10-27T14:30:00+10:00",
    )
    sc2 = Scenario(
        landing="s3://example-legislation-landing/legislation/",
        landing_paths=["reference/inforce/act-1994-001.xml"],
        now="2026-10-27T14:30:00+10:00",
    )
    st1 = run_macro(macro_text, variables, "load_raw()", scenario=sc1, graph=graph)
    st2 = run_macro(macro_text, variables, "load_raw()", scenario=sc2, graph=graph)
    assert st1 == st2
    copies = [copy_columns(s) for s in st1 if s.strip().lower().startswith("copy into")]
    assert copies and copies[0]["added"]["BATCH_ID"] == "'20261027-143000'"


def test_copy_columns_gives_paths_in_files_list():
    """The walk cannot see the files of a COPY with a FILES list."""
    sql = "copy into DB.S.T (A, B) from (select $1, metadata$filename from @STAGE) files = ('f1.csv', 'f2.csv') on_error = skip_file"
    c = copy_columns(sql)
    assert c is not None
    assert c["files"] == ["f1.csv", "f2.csv"]
