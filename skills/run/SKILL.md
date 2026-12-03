---
name: run
description: Run the steps of a Database Modernisation run (ASSESS, MAP, PLAN, REPORT) in order - the stale steps, the steps from one step, or one step only. It asks before ASSESS queries the database. Use for "run legislation", "run the stale steps", "run from MAP", "render the report again" or "run ASSESS".
disable-model-invocation: true
argument-hint: "[system] [--stale | --from <step> | --only <step>] [--skip-db]"
---

# Run the steps

For: the person who runs the plugin, for example a data engineer.

The steps are ASSESS, MAP, PLAN and REPORT. Each step reads the output of the step before it, so they run in that order. One script runs them: `modernise.py`. It stops at the first step that fails. The steps ask the person nothing: the questions are in the preflight, and the decisions are in grill-me.

## Inputs

1. **The system** and **the workspace**. The workspace is the folder that holds `.modernise/analysis/<system>/`: the target repository of the system, or a holding workspace. If the person names no system and the workspace has one, use it. If it has more than one, ask which. The run index `~/.modernise/runs.json` gives the folder of each run on this computer.
2. Resolve the plugin root `<plugin>` by ascending two levels (parent.parent) from the actual directory of this loaded `SKILL.md` file. The environment variable `${CLAUDE_PLUGIN_ROOT}` is optional and is not guaranteed in terminal executions or Markdown interpolation. Never resolve `<plugin>` from the shell working directory, and do not confuse it with `--workspace`. Always use quoted absolute script paths for `<plugin>/scripts/...`.
3. **Which steps.** Use the argument of the person:

| Argument | Runs |
|---|---|
| none, or `--stale` | the first step that is stale or not run, and every step after it |
| `--from <step>` | that step, and every step after it, for example `--from map` |
| `--only <step>` | that step only, for example `--only report` to render the pages again |

A step is `assess`, `map`, `plan` or `report`.

## Ask before ASSESS

ASSESS queries the database, and it takes minutes. First list the steps. This runs nothing:

```bash
python "<plugin>/scripts/modernise.py" <system> --workspace "<workspace>" <steps option> --list
```

If the list has ASSESS, tell the person why (the reasons that `--stale` prints), and ask before you run it. Ask whether `--skip-db` is enough: it reuses the database evidence of the last run, and it queries nothing. If the preflight said that ASSESS is not ready, for example because the connection uses an admin role, say so, and do not run ASSESS against the database.

If the list has no ASSESS, run the steps without asking.

## Run

```bash
python "<plugin>/scripts/modernise.py" <system> --workspace "<workspace>" <steps option> [--skip-db]
```

Run it in the background when it has ASSESS. Each step prints one line: ok or FAILED, and its last message. A failed step prints the end of its output.

## Tell the person

Write in ASD-STE100: short sentences, active voice, no contractions.

1. Say which steps ran, and which one failed, if one did. For a failure, give its message and the fix.
2. Run the status, and give its result in one sentence:

   ```bash
   python "<plugin>/scripts/status.py" <system> --workspace "<workspace>"
   ```

3. Give the next step from the status: a "check" item for the person to decide, an open decision for grill-me, or the report (`.modernise/analysis/<system>/html/index.html`).
