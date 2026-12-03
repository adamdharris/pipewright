## Scope

<!-- What changes, and the plan item (T-…) or decision (D-…) it delivers. Start the title with the Jira key. -->

## Test plan

<!-- Write the tests before the change (WOW-14). Each test states the failure that it catches. -->

- [ ] `dbt parse` passes.
- [ ] `dbt build --select state:modified+` passes in the clone of this pull request.
- [ ] A changed macro or UDF: all models that use it were built and tested (PC-C10).
- [ ] A changed seed: loaded again with a full refresh.
- [ ] New or changed models have a contract, tests and a description (T-CTL-1, WOW-18).

## Environment

<!-- The target and the roles that this change needs, for example dev with DEV_ETL_ROLE. No credentials here. -->

## Review

- [ ] A code owner reviewed the change.
- [ ] Docs changed in this pull request where the change needs it.
