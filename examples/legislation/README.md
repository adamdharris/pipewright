# Case study: a legislation graph

A public, runnable example for pipewright. It is a small data pipeline that a team might want to modernise. It takes public legislation from two jurisdictions, lands it in an S3 bucket, transforms it with dbt, and loads a Neo4j graph of acts, provisions, citations and amendments.

```mermaid
flowchart LR
    UK["legislation.gov.uk<br/>CLML XML + changes feed"] --> F
    QLD["legislation.qld.gov.au<br/>XML"] --> F
    F["fetch.py"] --> S3[("S3 landing bucket<br/>raw XML")]
    S3 --> P["parse.py<br/>acts, provisions,<br/>citations, amendments"]
    P --> DBT["dbt<br/>staging and marts"]
    DBT --> G[("Neo4j<br/>legislation graph")]
```

The same example is three things: the walkthrough in the main README, the test fixtures, and a demo that you can run on your own computer with no cloud account.

## Status

| Part | State |
|---|---|
| `sample/`: the pinned legislation files, with their licences | done |
| `pipeline/fetch.py`: fetch the sources and record their sha256 | done |
| `pipeline/parse.py`: one shape for both jurisdictions | done |
| `pipeline/s3_steps.py`: land the sample in S3, extract it back | done |
| `dbt/`: source models and graph marts, on DuckDB (Snowflake optional) | done |
| `graph/load_neo4j.py`: load Neo4j, or write the load to a file | done |
| `infra/main.tf`: the bucket, the Snowflake integration and stage (an example, not applied) | done |
| `workspace.py`, `warehouse/`, `run/TARGET.yml`: a pipewright run on the example, ASSESS to REPORT, with no database | done |
| Screenshots of the report, in the main README (`docs/images/`) | done |

## Run it

You need Python 3.10 or later. Docker is optional.

```bash
python -m pip install boto3 "moto[server]" dbt-duckdb neo4j pyyaml
```

```bash
python examples/legislation/run.py
```

`run.py` starts a local S3 server (moto), lands the sample in the bucket, extracts it, runs `dbt build` on DuckDB, and loads the graph. Everything it writes goes in `examples/legislation/.demo/`. No cloud account is needed.

To load a real graph, start Neo4j with Docker (`docker compose -f examples/legislation/compose.yml up -d`) and set `NEO4J_URI=bolt://localhost:7687`, `NEO4J_USER=neo4j` and `NEO4J_PASSWORD=legislation-demo` before you run it. Without `NEO4J_URI`, the load is written to `.demo/load.cypher.jsonl`.

To use real AWS, set `S3_ENDPOINT_URL` to nothing and give your own credentials and `LEGISLATION_BUCKET`. The team's own dbt profile, `dbt/profiles.yml`, runs the same models on Snowflake once `infra/main.tf` is applied; the demo uses `dbt/local/profiles.yml` instead. The Snowflake path has not been run.

## Run pipewright on it

Make a workspace outside this repository (pipewright does not read its own folder as evidence), then run the steps:

```bash
python examples/legislation/workspace.py ../legislation-workspace
```

```bash
python scripts/modernise.py legislation --workspace ../legislation-workspace
```

Or open the workspace in Claude Code or VS Code and run `/pipewright:run legislation`. The workspace has:

- `legislation-pipeline/`: a git repository with the example code, the dbt project at its root;
- `.modernise/analysis/legislation/SCOPE.yml`: the scope, with `offline: warehouse/inventory.json`, so ASSESS replays the example warehouse through the Offline adapter instead of connecting to Snowflake;
- `.modernise/analysis/legislation/TARGET.yml`: the target of the modernisation ([run/TARGET.yml](run/TARGET.yml)), seven items.

`warehouse/inventory.json` is the Snowflake metadata that the dbt dev target would have built: the raw tables, the source views, the graph tables, the landing stage and its storage integration, grants, and load and access history. `warehouse/build_inventory.py` makes it by answering each statement that pipewright's discovery sends; run it again when discovery changes (`--check` tells you).

## What pipewright finds

This pipeline works, but it was built quickly, the way many first pipelines are. Each flaw below is here on purpose. A test keeps them in place, and another test runs pipewright on the example and checks what it finds.

| Flaw | Where | Check | Found |
|---|---|---|---|
| The raw tables are loaded in a model `pre_hook`, so a table loads only when its model runs | `dbt/models/source/legislation/*.sql`, `dbt/macros/load_raw.sql` | `load-in-model-hook` | yes |
| The source models `select *` from the source | the same models | `source-model-select-star` | yes |
| The dbt project has no tests and no source freshness | `dbt/` | `no-data-quality-controls` | yes |
| The IAM role that Snowflake loads with can also write and delete in the landing bucket | `infra/main.tf` | `landing-integration-writable` | yes |
| Production is declared (`RAW_PROD_DB`), but nothing was ever built in it | `dbt/profiles.yml` | `single-environment` | yes |
| Each graph load deletes the whole graph and creates it again; the load recreates each raw table | `graph/load_neo4j.py`, `dbt/macros/load_raw.sql` | `non-incremental-operations` | yes |

pipewright also reports that nothing schedules the pipeline (`no-orchestration`), which is true of the example.

What the case study taught about pipewright itself, and what changed in pipewright because of it:

- **A graph load in a plain script.** A graph write counted as a full reload only inside a pipeline operation (for example a dbt Python model). Now a script that writes the graph is a graph load operation of its own, and its graph statements are part of the pipeline when the file names a seed keyword. Its `DETACH DELETE` is a full reload.
- **A templated `COPY INTO` target.** The load mode of `COPY INTO {{ table }}` was not read, and the target was not resolved, so the raw tables showed as having no producer (`object-without-producer`, `transform-sources-not-loaded-by-pipeline`). Now `{{ table }}` matches its `create or replace table {{ table }}`, and a variable set to `source('legislation', name)` resolves to the sources that the model hooks call the macro with.
- **dbt projects in a subfolder, and `+schema` names.** A folder's `+schema` applied only when the dbt project was at the root of its repository, and the name was used as it is written. Now the folder is read relative to the project, and the schema is `<target schema>_<custom>`, as dbt's default `generate_schema_name` makes it, unless the project defines its own. The example keeps its dbt project at the root of the workspace repository and has that override, as the team's project did.

## The sample

| Jurisdiction | Act | Licence |
|---|---|---|
| United Kingdom | Interpretation Act 1978, and the first page of its changes feed | Open Government Licence v3.0 |
| Queensland | Legislative Standards Act 1992 | CC BY 4.0 |

The files are committed, together with their sha256, so that the tests and the demo never call the legislation websites. See [ATTRIBUTION.md](ATTRIBUTION.md).

Check the files:

```bash
python examples/legislation/pipeline/fetch.py --check
```

Fetch them again. This also updates the sha256 values in the manifest, so review the change:

```bash
python examples/legislation/pipeline/fetch.py
```

The fetcher sends one request a second, with a User-Agent that names the project. Set `PIPEWRIGHT_FETCH_CONTACT` to add your own contact.

Queensland also has an [API service](https://www.legislation.qld.gov.au/api) that needs a free account. The fetcher uses the public XML view of each act, which needs no account.

## The shape

`parse.py` writes four JSON Lines files:

```bash
python examples/legislation/pipeline/parse.py --out extracted
```

| File | One row is |
|---|---|
| `acts.jsonl` | an act: in the sample, or a stub for an act that is only cited or that amends |
| `provisions.jsonl` | a section (or schedule paragraph) of an act in the sample |
| `citations.jsonl` | a provision cites an act or a provision. `via` is `text` (Queensland: a reference in the words) or `annotation` (UK: a note on the provision) |
| `amendments.jsonl` | an act changes a provision, or a part of the act: inserted, substituted, amended, omitted, excluded and more |

These become the nodes and relationships of the graph:

```text
(:Act)-[:HAS_PROVISION]->(:Provision)
(:Provision)-[:CITES {via}]->(:Act|:Provision)
(:Act)-[:AMENDS {type, in_force_date}]->(:Provision|:Act)
```
