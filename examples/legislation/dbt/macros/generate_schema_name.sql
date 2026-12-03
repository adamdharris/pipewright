{#- Build each folder into the schema that dbt_project.yml names (+schema), as it is, not "<target schema>_<name>". -#}
{% macro generate_schema_name(custom_schema_name, node) -%}
  {{ (custom_schema_name or target.schema) | trim }}
{%- endmacro %}
