# D-009: Two roles for raw: an owner role makes the raw tables, RAW_LOADER_ROLE only loads

For: the people who build and review the change.

| Item | Value |
|---|---|
| Date | 27 Oct 2026 |
| Decided by | the data owner. Interview S-002. Status: decided |
| Plan items | T-LOAD-2, T-LOAD-1 |
| Sources | PC#roles-for-the-raw-load (option B), P1#2-roles, DL#recommendation |

## Context

The target had one role that writes to `ANALYTICS_RAW_DB`: `RAW_LOADER_ROLE`. In Snowflake, the owner of a table can replace or drop it, and a replace loses the data and the load history. PC recommends option B: an owner role makes and alters the raw tables, and `RAW_LOADER_ROLE` only loads. This repo already splits the DDL into `create_raw_tables()` and the load into `load_raw()`.

## Decision

| Action | Role |
|---|---|
| Make a raw table, add a column, change a type, with `create_raw_tables()` | An owner role for raw. The name is open, for example `RAW_OWNER_ROLE`. |
| Load files with `load_raw()` | `RAW_LOADER_ROLE`: USAGE on the database, schema and stage; INSERT and SELECT on the raw tables. |
| Read `ANALYTICS_RAW_DB`, write `ANALYTICS_<ENV>_DB` | `<ENV>_ETL_ROLE` |
| Make the database, schemas, stages, roles and grants | `INFRA_DEPLOY_ROLE` (Terraform) |

## Consequences

- The routine load cannot replace or drop a raw table.
- A schema change is a reviewed step with the owner role.
- The Security lead confirms the new owner role and its name. Terraform makes it and its grants.
