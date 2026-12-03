{#
  Load one extracted file into its raw table, replacing what was there.
  On Snowflake it creates the table from the columns of the staged file and copies the file in by column name;
  on DuckDB it reads the local copy of the file.
  The models call it in a pre_hook, so a table is loaded only when its source model runs.
#}
{% macro load_raw(name) %}
  {% set table = source('legislation', name) %}
  {% if target.type == 'snowflake' %}
    create or replace table {{ table }} using template (
      select array_agg(object_construct(*))
      from table(infer_schema(location => '@RAW_DB.LEGISLATION.LANDING_STAGE/extracted/{{ name }}.jsonl',
                              file_format => 'RAW_DB.LEGISLATION.JSON_LINES')));
    copy into {{ table }} from @RAW_DB.LEGISLATION.LANDING_STAGE/extracted/{{ name }}.jsonl
      file_format = (format_name = 'RAW_DB.LEGISLATION.JSON_LINES')
      match_by_column_name = case_insensitive
  {% else %}
    create schema if not exists {{ table.schema }};
    create or replace table {{ table }} as
      select * from read_json_auto('{{ var("extracted_dir") }}/{{ name }}.jsonl')
  {% endif %}
{% endmacro %}
