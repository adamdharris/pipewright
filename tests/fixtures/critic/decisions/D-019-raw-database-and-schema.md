# D-019: The raw tables are in ANALYTICS_RAW_DB.LEGISLATION, with the source table names

For: the people who build and review the change.

| Item | Value |
|---|---|
| Date | 28 Oct 2026 |
| Decided by | the data owner. Interview S-003. Status: decided |
| Plan items | T-RAW-1 |
| Sources | PF#5-landing, P1#1-databases-and-schemas, DL#current-position (lines 151 and C4), DL#recommendation, D-010 |

## Context

Today the raw tables are in the `RAW` schema of each environment database, for example `ANALYTICS_DEV_DB.RAW.RAW_LEGISLATION_XML`. P1 and DL propose one raw database `ANALYTICS_RAW_DB` with one schema for each source, and raw tables with the source table name. D-010 gives each Snowflake account its own `ANALYTICS_RAW_DB`.

## Decision

- One raw database `ANALYTICS_RAW_DB` in each Snowflake account, with one schema for each source.
- The legislation schema is `LEGISLATION`.
- Raw tables have the source table name, with no `RAW_` prefix, for example `INFORCE_XML` and `FEED_XML`.

## Consequences

- The `legislation_raw` source and `var('legislation_raw')` already use these names.
- The current tables in `ANALYTICS_DEV_DB.RAW` retire after the cut-over.
