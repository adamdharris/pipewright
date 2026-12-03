# D-004: Snowflake pushes the legislation graph to Neo4j, merges on a key and loads only the changes

For: the people who build and review the change.

| Item | Value |
|---|---|
| Date | 27 Oct 2026 |
| Decided by | the data owner, who approves the target (preflight question 8). Interview S-001. Status: decided |
| Plan items | T-SRV-1 |
| Sources | LM#models/semantic/legislation/*.py, LM#models/semantic/legislation/schema.yml, LM#env.yml, P1#2-roles |

## Context

The current dbt project has 8 Python models in models/semantic/legislation. They run in Snowflake and write to Neo4j Aura through the external access integration NEO4J_AURA_DEV_INT and the secret function ANALYTICS_DEV_DB.DBT.ANALYTICS_DEV_DB_AURA_INT_DEV_NEO4J_SECRET(). Each run deletes each label (MATCH ... DETACH DELETE), creates all nodes again, and then merges the edges. The target had no graph component. P1 names the Neo4j load as a reader of DW.

## Decision

- A dbt Python model in Snowflake pushes the graph to Neo4j, through NEO4J_AURA_<ENV>_INT and a Snowflake secret.
- It merges the nodes on a stable key, for example the clause GUID.
- It loads only the changes. It never deletes a whole label.

## Consequences

- The graph keeps its nodes during a load, so a failed run does not leave an empty label.
- The SQL models must give the changes (new, changed and deleted rows) for each label. The Python model reads only those.
- Each label needs a unique key and a Neo4j constraint on it. The build must confirm the key of each label.
- The dbt role needs USAGE on the integration and READ on the secret in each environment.
- The current config has a mismatch: dbt_project.yml names the test graph 50771dca with the dev user and NEO4J_AURA_DEV_INT. env.yml names the dev graph c2e5f9b0. The build uses one var for each environment.
