---
name: status
description: Say where a Database Modernisation run is - the state of each step (ASSESS, MAP, PLAN, REPORT), why a step is stale, and the exact next command. Use when someone asks "where am I", "status of legislation", "what is stale", "do I need to run ASSESS again", "what next" or "is the report up to date".
---

# Status of a Database Modernisation run

For: the person who runs the plugin, for example a data engineer.

The status reads only. Do not query a database. Do not run a step unless the person asks.

## Get the status

1. Find the workspace. It is the folder that holds `.modernise/analysis/<system>/`. If the person names no system and the workspace has one, use it. If it has more than one, ask which. A run lives in the target repository of its system. The run index `~/.modernise/runs.json` gives the folder of each run on this computer.
2. Resolve the plugin root `<plugin>` by ascending two levels (parent.parent) from the actual directory of this loaded `SKILL.md` file. The environment variable `${CLAUDE_PLUGIN_ROOT}` is optional and is not guaranteed in terminal executions or Markdown interpolation. Never resolve `<plugin>` from the shell working directory, and do not confuse it with `--workspace`. Always use quoted absolute script paths for `<plugin>/scripts/status.py`.
3. Run:

```bash
python "<plugin>/scripts/status.py" <system> --workspace "<workspace>"
```

## Read the result

Each step has one state:

| State | Meaning |
|---|---|
| ok | Nothing that the step recorded has changed. |
| stale | An input changed after the step. Run the step again. A step after a stale step is stale too. |
| check | A person decides. For example, SCOPE.yml changed, but not in a key that run.json records. |
| not run | The step has no output. |

- ASSESS compares the recorded hashes and commits.
- MAP, PLAN, REPORT and the critic compare the recorded hash of each run file that the step read (`inputs.files`; for REPORT, `report.json`). The results are firm. A git checkout does not make a step stale when the content is the same.
- An output written before the steps recorded these hashes falls back to file times. The reason then says "file times". A file time can show "stale" when the content is the same, and can show "ok" after a checkout when the step is out of date. Run the step again to record the hashes.
- The notes say when a step used an older plugin commit. That is information, not a stale state.
- The line "Reviews" counts the candidates of the architecture reviews (`reviews/candidates.json`). A note names each provisional candidate: a person decides it before a Bolt builds on it (the architecture-review skill).

## Answer

Write in ASD-STE100: short sentences, active voice, no contractions.

1. Give the state in one sentence, for example "MAP, PLAN and REPORT are stale, because TARGET.yml changed after MAP."
2. List each "check" item. Say that a person must decide it, and what each choice costs.
3. Give the next command from the output.

**Warning:** ASSESS queries the database. Before you run ASSESS or `modernise.py --stale` from ASSESS, get the agreement of the person. Ask whether `--skip-db` is enough: it reuses the database evidence of the last run.

`modernise.py --stale` starts at the first step that is stale or not run. It runs every step after it. It does not run a step that is only marked "check". The person can run it with `/pipewright:run` in VS Code or Claude Code. In Copilot CLI, confirm the exact slash command with `/skills list` or `/skills info` rather than guessing aliases.
