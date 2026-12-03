# D-020: A bad file goes to quarantine, the good files load, and the run does not fail

For: the people who build and review the change.

| Item | Value |
|---|---|
| Date | 28 Oct 2026 |
| Decided by | the data owner. Interview S-003. Status: decided |
| Plan items | T-LOAD-1, T-CTL-1 |
| Sources | P1#4-terraform-and-dbt-split, PC#recommendation, PC#proposed-conventions, D-002, D-009 |

## Context

`load_raw()` runs `COPY INTO` with `ON_ERROR = SKIP_FILE`, writes a failed file to the manifest and to `<table>_QUARANTINE`, and then fails the run. The rule was "do not build on a batch with a failed file". One row is one file (D-002), so a bad record is a bad file. The person asked for a load that is not brittle: quarantine the bad records, and load the good ones.

## Decision

- The owner role makes the raw tables with `create_raw_tables()`. `RAW_LOADER_ROLE` runs `load_raw()` as one dbt run-operation (D-009).
- The source YAML defines each raw table once: columns, types, load mode and file format.
- A file that fails to load goes to the manifest with the status `failed` and to `<table>_QUARANTINE`, with its first error.
- The good files of the same run load. The run does not fail, and `load_raw()` logs a warning for each failed file.
- A dbt test on the quarantine tables warns when they have rows.
- The next run loads a failed file again, because the manifest has no `loaded` row for it.

## Consequences

- Change to build: `load_raw()` no longer raises an error for a failed file. Add a warning test on each quarantine table.
- Change to `CLAUDE.md`: replace "Do not build on a batch with a failed file" with this rule.
- A file in quarantine stays out of the models until a later load succeeds. The warning test shows it.
- PC Q2 (one load operation for all sources) stays open for the team. This decision is for legislation.
