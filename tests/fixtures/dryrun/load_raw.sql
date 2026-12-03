{% macro load_raw(tables=none) %}
  {% set clock = modules.datetime.datetime.now(modules.pytz.timezone('Australia/Brisbane')) %}
  {% set batch_id = clock.strftime('%Y%m%d-%H%M%S') %}
  {% set cfg = var('legislation_raw') %}
  {% set schema = cfg.database ~ '.' ~ cfg.schema %}
  {% set stage = '@' ~ schema ~ '.' ~ cfg.stage %}
  {% set manifest = schema ~ '.' ~ cfg.manifest %}
  {% set targets = raw_targets(tables) %}

  {% set required = [manifest] %}
  {% for t in targets %}
    {% do required.append(schema ~ '.' ~ t.table) %}
    {% do required.append(schema ~ '.' ~ t.table ~ cfg.quarantine_suffix) %}
  {% endfor %}
  {% set absent = [] %}
  {% for name in required if not raw_table_exists(name) %}{% do absent.append(name) %}{% endfor %}
  {% if absent %}
    {{ exceptions.raise_compiler_error("load_raw: these tables do not exist: " ~ absent | join(', ')) }}
  {% endif %}

  {% set base = raw_stage_url(schema ~ '.' ~ cfg.stage) %}
  {% set failures = [] %}
  {% for t in targets %}
    {% set found = raw_list_files(stage, base, t) %}
    {% set done = raw_loaded_files(manifest, t.table) %}
    {% set todo = [] %}
    {% for path in found | sort if (path ~ '|' ~ found[path]) not in done %}{% do todo.append(path) %}{% endfor %}
    {% do log('load_raw ' ~ batch_id ~ ' ' ~ t.table ~ ': ' ~ todo | length ~ ' of ' ~ found | length ~ ' files to load', info=true) %}
    {% if todo %}
      {% set copy_sql %}
        copy into {{ schema }}.{{ t.table }} (SOURCE_FILE, XML, FILE_LAST_MODIFIED, BATCH_ID, LOADED_AT)
        from (
          select metadata$filename, $1, metadata$file_last_modified, '{{ batch_id }}', current_timestamp()
          from {{ stage }}
        )
        files = ({% for path in todo %}{{ raw_quote(path) }}{{ ", " if not loop.last }}{% endfor %})
        file_format = (format_name = '{{ schema }}.{{ t.file_format }}')
        on_error = skip_file
        force = true
      {% endset %}
      {% for r in run_query(copy_sql).rows if raw_field(r, 'file') is not none %}
        {% set full = raw_field(r, 'file') | string %}
        {% set path = full[base | length:] if full.startswith(base) else full %}
        {% set outcome = 'loaded' if (raw_field(r, 'status') | string | upper) == 'LOADED' else 'failed' %}
        {% set reason = raw_field(r, 'first_error') %}
        {% do run_query(raw_manifest_insert(manifest, batch_id, t.table, path, found.get(path), raw_field(r, 'rows_loaded') or 0, outcome, reason)) %}
        {% if outcome == 'failed' %}
          {% do run_query("insert into " ~ schema ~ "." ~ t.table ~ cfg.quarantine_suffix ~ " (BATCH_ID, SOURCE_FILE, FIRST_ERROR) select '" ~ batch_id ~ "', " ~ raw_quote(path) ~ ", " ~ raw_quote(reason)) %}
          {% do failures.append(t.table ~ ' ' ~ path ~ ': ' ~ reason) %}
        {% endif %}
      {% endfor %}
    {% endif %}
  {% endfor %}
  {% for line in failures %}{% do exceptions.warn('load_raw ' ~ batch_id ~ ' ' ~ line ~ ': failed, in quarantine') %}{% endfor %}
{% endmacro %}


{% macro raw_targets(tables=none) %}
  {% set wanted = (tables or []) | map('upper') | list %}
  {% set out = [] %}
  {% for node in graph.sources.values() if node.source_name == 'legislation_raw' %}
    {% set load = (node.config.meta or {}).get('load') %}
    {% if load and (not wanted or node.identifier | upper in wanted) %}
      {% do out.append({'table': node.identifier | upper, 'prefix': load.prefix or '', 'pattern': load.pattern, 'file_format': load.file_format | upper}) %}
    {% endif %}
  {% endfor %}
  {% if not out %}{{ exceptions.raise_compiler_error("load_raw: no source table has config.meta.load") }}{% endif %}
  {{ return(out) }}
{% endmacro %}


{% macro raw_list_files(stage, base, t) %}
  {% set files = {} %}
  {% for row in run_query("list " ~ stage ~ "/" ~ t.prefix ~ " pattern = " ~ raw_quote('.*' ~ t.pattern)).rows %}
    {% set full = row[0] | string %}
    {% set path = full[base | length:] if full.startswith(base) else full %}
    {% if modules.re.fullmatch(t.pattern, path) %}{% do files.update({path: row[2] | string}) %}{% endif %}
  {% endfor %}
  {{ return(files) }}
{% endmacro %}


{% macro raw_loaded_files(manifest, table) %}
  {% set seen = [] %}
  {% if raw_table_exists(manifest) %}
    {% for row in run_query("select source_file, file_md5 from " ~ manifest ~ " where table_name = '" ~ table ~ "' and status = 'loaded'").rows %}
      {% do seen.append(row[0] ~ '|' ~ row[1]) %}
    {% endfor %}
  {% endif %}
  {{ return(seen) }}
{% endmacro %}


{% macro raw_stage_url(stage_name) %}
  {% for row in run_query("desc stage " ~ stage_name).rows if (row[1] | string | upper) == 'URL' %}
    {% set url = row[3] | string | replace('[', '') | replace(']', '') | replace('"', '') | trim %}
    {{ return(url if url.endswith('/') else url ~ '/') }}
  {% endfor %}
  {{ exceptions.raise_compiler_error("load_raw: stage " ~ stage_name ~ " has no URL") }}
{% endmacro %}


{% macro raw_table_exists(table) %}
  {% set p = table.split('.') %}
  {% set r = run_query("select count(*) from " ~ p[0] ~ ".information_schema.tables where table_schema = '" ~ p[1] ~ "' and table_name = '" ~ p[2] ~ "'") %}
  {{ return(r.rows[0][0] > 0) }}
{% endmacro %}


{% macro raw_manifest_insert(manifest, batch_id, table, path, md5, rows, outcome, reason) %}
  insert into {{ manifest }} (BATCH_ID, TABLE_NAME, SOURCE_FILE, FILE_MD5, ROWS_LOADED, STATUS, NOTE)
  select '{{ batch_id }}', '{{ table }}', {{ raw_quote(path) }}, {{ raw_quote(md5) }}, {{ rows }}, '{{ outcome }}', {{ raw_quote(reason) }}
{% endmacro %}


{% macro raw_field(row, name) %}
  {% for key in [name, name | upper] %}{% if key in row.keys() %}{{ return(row[key]) }}{% endif %}{% endfor %}
  {{ return(none) }}
{% endmacro %}


{% macro raw_quote(value) %}
  {% if value is none %}{{ return('null') }}{% endif %}
  {{ return("'" ~ (value | string | replace("\\", "\\\\") | replace("'", "''")) ~ "'") }}
{% endmacro %}
