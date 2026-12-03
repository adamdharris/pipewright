# Templates for a target repository

For: the data engineer who sets up the pull request review of a debate in a target repository.

These files are templates. The plugin does not copy them. A person copies them into the target repository, in a reviewed pull request. `.github/workflows/` is a protected path in the target repositories: get approval first.

| File | Copy to | Job |
|---|---|---|
| `gitignore.example` | add its lines to `.gitignore` | Keeps the raw data of the run folder (`raw/`: evidence, database inventory, query logs) and the HTML pages out of git. The workflow below runs `git add` on the run folder. |
| `CODEOWNERS.example` | `.github/CODEOWNERS` | The accountable reviewers of the run folder, the decision records and the shared code (PC Appendix A, PC-SR). |
| `.github/pull_request_template.md` | `.github/pull_request_template.md` | A test plan in each pull request (WOW-14). |
| `.github/workflows/dbt-ci.yml` | `.github/workflows/dbt-ci.yml` | Parse, run the Python tests, then build and test the changed models and their dependants in one schema for each pull request (PC-C10, WOW-1, WOW-14). |
| `.github/workflows/pipewright-pr-commands.yml` | `.github/workflows/pipewright-pr-commands.yml` | Runs the `/pipewright` commands of a debate pull request, and ratifies the proposals when a code owner approves. |

Settings for `pipewright-pr-commands.yml`:

- Variable `PIPEWRIGHT_PLUGIN_REPO`: the GitHub repository of the plugin, for example `acme/database-modernisation`. Variable `PIPEWRIGHT_SYSTEM`: the system of the run, for example `legislation`.
- Secret `PIPEWRIGHT_PLUGIN_TOKEN`: a read-only token for the plugin repository, if it is private.
- Branch protection on the default branch: required review from code owners, so that only the accountable reviewer can approve a debate.

The workflow needs no Snowflake access: the debate reads the evidence of the last ASSESS. It writes only to the branch of the pull request, and only in the run folder.

Settings for `dbt-ci.yml`, in the GitHub environment Development (a pull request job uses Development; only `main` deploys to Test):

- Secrets `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER` (the CI service user), `SNOWFLAKE_PRIVATE_KEY` and `SNOWFLAKE_WAREHOUSE`.
- Variables `PIPEWRIGHT_SYSTEM` (for example `LEGISLATION`), `SNOWFLAKE_CI_ROLE` and `SNOWFLAKE_CI_DATABASE`. The CI role owns only the schemas that it makes. Terraform makes the role, the warehouse and the user.
- The target repository has a `profiles.yml.example` that reads each value with `env_var()`. The build writes to the schema `CI_<PIPEWRIGHT_SYSTEM>_PR_<n>`.
- The build fails when a secret or a variable is not set. The compare state is the manifest of the base branch, from `dbt parse` in a worktree. No production artifact is needed.

## Branches and pull requests

Copy this section to the `README.md` or `CLAUDE.md` of the target repository. Both pilot repositories moved to it on 30 Oct 2026, because a stack of Bolt branches made each low change rebase every branch above it.

- One parent branch for each Unit of Work, named for its Jira key, for example `ACME-1515-build-layers`, from `dev`.
- One branch and one pull request for each Bolt, into the parent branch. Squash merge.
- The pull request title and each commit start with the Jira key, for example `ACME-1515 Give raw file state one definition`.
- When the Unit of Work is done, one pull request from the parent branch into `dev`.

## Protected paths

Copy this list to the `README.md` of the target repository, and keep it current. Each review and each Bolt reads it before it starts. A change to a protected path needs approval before the agent makes it.

- `macros/load/`: the raw load.
- The source YAML of the raw tables, for example `models/source/<system>/_<system>__sources.yml`: the shape of each raw table (PC-C1).
- `dbt_project.yml`.
- `.github/workflows/` and `.github/CODEOWNERS`.

Limits:

- The `ratify` job runs on an approval by any member or collaborator. Only the merge checks code ownership. Make "Require review from Code Owners" a branch rule, so that a pull request with a ratification by a person who is not an owner cannot merge.
- `dbt-ci.yml` builds only the changed models and their parents and dependants. A unit test of a model that did not change does not run in the pull request, because its parents are not built in the schema of the pull request.
- `dbt-ci.yml` does not clone the layer schemas, as DL-R2 says. It builds the parents of the changed models in the empty schema of the pull request, as ACME decided (D-042), because the CI role has no grant to clone. When the CI role can clone, add a clone step and use `--defer`. Tell the owner of the DL paper which way the team went.

After you copy the files, `check_repo.py` shows the checks `codeowners-present`, `pr-template-has-test-plan`, `ci-builds-modified-and-dependants` and `python-tests-run-in-ci` as passed.
