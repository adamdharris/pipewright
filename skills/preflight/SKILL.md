---
name: preflight
description: Run this first for a Database Modernisation run. It asks 8 questions about the source (new, a proof of concept or a production pipeline, and where it is; delivery; history; consumers; landing; sensitivity; off limits; who decides), searches the repositories and the database for prior work, checks the tools and access, drafts SCOPE.yml and writes PREFLIGHT.md with a verdict for each step. Use for "preflight legislation", "start a modernisation run for <source>", "is <source> new or existing", or when a script says "No scope file".
---

# Preflight: before the first ASSESS

For: the person who starts a run, for example a data engineer. The agent asks the questions and runs the checks.

The preflight reads. It writes only in `.modernise/analysis/<system>/` of the workspace, and in the run index (`~/.modernise/runs.json`). Do not change a repository, a database or a document.

The workspace is the target repository: the run lives with the pipeline that it builds. A repository is current or target, not both.

## The rules

- **Ask only the 8 questions** in `preflight/questions.yml`, and the follow-up of question 1 when the script gives it. Do not add one. "Don't know" is a good answer.
- **Do not answer a question yourself**, and do not recommend an answer to question 1. The preflight compares the answer with the prior-work search. A led answer makes that check useless.
- **A proposal comes only from the script.** `preflight.py prefill` reads the existing repository and proposes answers that its code shows. `preflight.py questions` marks them "(Recommended)" with their evidence. The person confirms or changes each one. Do not add a proposal of your own.
- **Keep the answers word for word.** Do not shorten an answer, and do not remove a caveat.
- **A conflict is for the person.** If the answer and the evidence do not agree, show both. Do not choose.
- Write in ASD-STE100: short sentences, active voice, no contractions.

## Inputs

The scripts are in `<plugin>/scripts/`. Resolve the plugin root `<plugin>` by ascending two levels (parent.parent) from the actual directory of this loaded `SKILL.md` file. The environment variable `${CLAUDE_PLUGIN_ROOT}` is optional and is not guaranteed in terminal executions or Markdown interpolation. Never resolve `<plugin>` from the shell working directory, and do not confuse it with `--workspace`. Always use quoted absolute script paths for `<plugin>/scripts/...`.

1. **The system name**: lowercase words with hyphens, for example `legislation`.
2. **The ticket**, if the team uses one: the ticket key of the plan, for example `ABC-123`. Give `--ticket <key>`. Branches, commits and pull requests in the target repositories start with it. The run branch is then `run_branch` of `conventions.yml` (by default `<ticket>-<system>-modernisation-run`), unless the person names another branch. A ticket is optional unless the conventions of a content pack require one; then, if there is no ticket yet, say that commits in the target repository need one, and continue without it.
3. **The target repository**: ask this with the ticket, because the run lives in it. It is an input, not one of the 8 questions. Give the person three choices:
   - **An existing repository**: get its path or its GitHub URL. Give `--target-repo "<path or url>"`, and `--target-ref <branch>` only if the branch is not the run branch of the ticket. This repository is the workspace.
   - **A new repository, not created yet**: get the GitHub organisation and the name. Give `--target-repo new:<org>/<name>`. The preflight does not create it. The person creates it.
   - **Not decided**: give `--target-repo undecided`.

   For a new or an undecided repository, the run waits in a holding workspace. Propose `<search root>/database-modernisation-workspace`, and give it with `--workspace` when the person agrees. When the repository exists, move `.modernise/analysis/<system>/` into it and run the check again with `--target-repo`.
4. **The target infrastructure**: ask if the target needs Terraform (databases, schemas, stages, integrations, roles, grants), and which repository, for example `https://github.com/example-org/platform-terraform`. Give `--target-infra "<path or url>"` (and `--target-infra-ref <branch>` only for another branch), or `--target-infra none`. A shared platform repository can also be a current repository: then give it with `--repo` too.

   A URL goes to `<clone root>/<organisation>/<name>`, for example `~/src/example-org/platform-terraform`. The clone root is the first search root, or `--clone-root`. If a repository is not there, tell the person where it will go, and ask before you add `--clone`. The preflight clones only with `--clone`.
5. If `.modernise/analysis/<system>/SCOPE.yml` exists in the workspace, the preflight uses it. Go to "Run the checks".
6. If it does not exist, get these from the person in one chat message:
   - the keywords: whole words that name the source in code and in object names, for example `legislation, bill`. Include known misspellings if they are in object names.
   - the hints: literal text that names the source, for example a host name such as `legislation.qld.gov.au`.
   - the search roots: the folders that hold the repositories, for example `~/src`.
   - optional: the repositories to scope now, the Snowflake connection and databases, and a sample file of the source.

## Run the checks

Send the first pop-up and the check in the same message, so that the search runs while the person answers:

```bash
python "<plugin>/scripts/preflight.py" check <system> --ticket <KEY-123> --target-repo "<path or url>" --target-infra "<path or url>" [--clone] --keywords <a,b> --hints <h1,h2> --search-root "<dir>" [--repo "<path>"] [--connection <name> --databases <D1,D2>] [--sample "<file>"]
```

For a new or an undecided target, give `--target-repo new:<org>/<name>` or `--target-repo undecided`, and `--workspace "<holding workspace>"`. Do not give the target repository with `--repo`: `--repo` names a current repository. The Terraform repository is the exception: a shared platform repository is current and target.

When `SCOPE.yml` exists, give only `<system>` and `--workspace` (the target repository, or the holding workspace). Add `--skip-db` only if the person asks. The check:

- tests Python, git and the database client
- checks the target repository: it exists, it is the workspace, its branch exists, and it is not also in `repositories`. It says if the repository is green field (no files yet) or scaffolded. A repository that is current and target fails the check, and ASSESS stops.
- checks the target infrastructure: it exists (or `--clone` clones it), and its branch exists. If it is also a current repository, the target branch must not be the checked-out branch, because ASSESS reads the checked-out branch as the current state.
- checks the ticket, if there is one: a key in the pattern of `conventions.yml`, such as `ABC-123`. grill-me starts each commit message with it.
- tests each connection with one read-only statement
- searches the search roots and the scoped repositories for the keywords and the hints. It groups the hits by repository, and skips git worktrees, virtual environments and secret files.
- searches the database account for tables, views, stages and integrations whose names contain a keyword (metadata only)
- records the format of each sample file
- writes a draft `SCOPE.yml` if none exists, with `ticket`, `target.repository` and `target.infrastructure`. Repositories with hits that are not in scope are added as comments, for the person to confirm.
- adds the run to the run index, so that the pipeline selector of the pages and `compare_runs.py` find it.

## Ask the questions

Ask the questions with the structured question tool available in the current client:
- In VS Code: use `vscode_askQuestions`.
- In Copilot CLI: use `ask_user` if available.
- In Claude Code: use `AskUserQuestion`.

If no suitable question tool is available in the environment, stop explicitly and explain the limitation. Do not print the questions in chat as a fallback, and do not make up answers.

The questions come in three pop-up batches, with the follow-up of question 1 between the first two. Use the `header`, `question` and `options` as the script gives them. If the client tool limits questions per call, split each batch into smaller compliant calls while keeping the question order. Do not assume that the client tool automatically appends an "Other" option. Allow free-text answers (for example, keep freeform text enabled in `vscode_askQuestions` or provide an explicit free-choice option when required by the tool). Keep the person's exact words.

1. **Pop-up batch 1: question 1 alone.** Get it with `python "<plugin>/scripts/preflight.py" questions`. It is the first list. Send it with the check.
2. **The follow-up**, after the check is done:

   ```bash
   python "<plugin>/scripts/preflight.py" follow-up <system> --workspace "<workspace>" --answer "<the answer to question 1>"
   ```

   If it prints `"ask": true`, send its pop-up. Its options are the repositories of the prior-work search, the best one first. If it prints `"ask": false`, do not ask it. If the answer to question 1 is not one of the options, ask the person which option they mean, and keep their words.
3. **Prefill** from the repository of the follow-up, if one is named:

   ```bash
   python "<plugin>/scripts/preflight.py" prefill <system> --workspace "<workspace>" --repo <name or path>
   ```

   It reads the code of the repository and writes its proposals to `preflight.json`.
4. **Pop-up batches 2 and 3**: get them again, with the proposals, with `python "<plugin>/scripts/preflight.py" questions <system> --workspace "<workspace>"`. They are the second and the third list. A proposed option says "(Recommended)" and its description gives the evidence.

Then write the answers to a temporary JSON file outside the workspace. `preflight.json` keeps them after the report. Each key is the question `id`, or `source_repo` for the follow-up. Each value is the answer as the person gave it: the option label, followed by any text that they typed. Leave out a question that has no answer.

```json
{"source_status": "Proof of concept", "source_repo": "legislation-pipeline", "decision_owner": "Don't know"}
```

## Write the report

```bash
python "<plugin>/scripts/preflight.py" report <system> --workspace "<workspace>" --answers "<answers.json>" --by "<name or role>"
```

It writes `.modernise/analysis/<system>/PREFLIGHT.md` and adds the answers to `preflight.json`. A question with no answer becomes an open item. It also adds `source_status` to `SCOPE.yml` if the answer to question 1 is one of the options. Under each question it gives the evidence of the existing repository. It checks that the repository of the follow-up is a current repository of `SCOPE.yml`, not the target, and it says when that repository does not have its main branch checked out. An answer that the evidence does not show is a note for the person.

## Tell the person

1. Give the source status answer and what the search found, in two sentences.
2. Give each conflict first, if there is one. Show the answer, the evidence and the locations. Ask the person to settle it. Do not change `SCOPE.yml` for them.
3. List the repositories that the search proposes for the scope. The person confirms each one. Then remove the `#` in front of its lines in `SCOPE.yml`, and run the check again.
4. Ask if the pipeline has roles other than the connection role and the dbt profile roles, for example the loader role `RAW_LOADER_ROLE` that is the only writer on `RAW_DB`. Write them in `databases[].pipeline_roles` of `SCOPE.yml`, as a name or as `{role: <name>, why: <reason>}`. The check `write-access-outside-pipeline-roles` does not report these roles.
5. Give the readiness table and the single most important fix. If `--repair` can make the fix, show its dry run (see "Repair").
6. Give the next step: ASSESS, with `python "<plugin>/scripts/assess.py" <system> --workspace "<workspace>"`, or all steps with `/pipewright:run` in VS Code or Claude Code. In Copilot CLI, confirm the exact slash command with `/skills list` or `/skills info` rather than guessing aliases.

## Repair

Some findings have a mechanical fix. `check --repair` makes these fixes in an existing `SCOPE.yml`:

- It moves the workspace, or the target repository, from `repositories` to `target.repository`.
- It writes `ticket` from `--ticket`, and `target.infrastructure` from `--target-infra`. It does not invent a value.
- It clones a missing Terraform repository.
- It creates a missing run branch in a target repository from `--base` (default `main`), without a checkout. To create `dev` from `main` first, add `--base dev --create-base`.

```bash
python "<plugin>/scripts/preflight.py" check <system> --workspace "<workspace>" --repair [--ticket <KEY-123>] [--target-infra "<url or path>"] [--base dev --create-base]
```

Without `--yes`, the repair is a dry run. It prints the diff of `SCOPE.yml` and the git commands, and it changes nothing. Show the diff and the commands to the person, and ask before you run it again with `--yes`. With `--yes`, it applies them and runs the check. It keeps the comments of `SCOPE.yml`. It does not commit or push.

The repair does not answer a question, add a proposed repository, move a run folder or change the database role. These stay for the person.

## Run again

Run `check` again after a change to `SCOPE.yml`. It keeps the answers. Then run `report` again without `--answers` to update `PREFLIGHT.md` from the kept answers. To change one answer, give an answers file with all the answers that still apply.
