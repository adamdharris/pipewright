---
name: compare-runs
description: Compare the Database Modernisation runs of two or more systems, and propose which candidate checks and plan files to promote to "confirmed". A person approves each change before it is written. Use for "compare the runs", "which checks are confirmed", "promote the checks", "observed_in", or after the ASSESS and PLAN of a second system.
disable-model-invocation: true
---

# Compare runs and promote candidates

For: the people who build the plugin and approve its checks.

A candidate is a check in `checks/catalogue.yml`, or the file `plan/approach.yml` or `plan/phases.yml`. It becomes "confirmed" when it is useful in two or more systems. The script proposes. A person decides each ID.

## Get the proposals

1. Each run lives in the target repository of its system, or in a holding workspace. The script finds the runs in the run index (`~/.modernise/runs.json`). A run is in the index after its preflight check or its pages.
2. Resolve the plugin root `<plugin>` by ascending two levels (parent.parent) from the actual directory of this loaded `SKILL.md` file. The environment variable `${CLAUDE_PLUGIN_ROOT}` is optional and is not guaranteed in terminal executions or Markdown interpolation. Never resolve `<plugin>` from the shell working directory, and do not confuse it with `--workspace`. Always use quoted absolute script paths for `<plugin>/scripts/compare_runs.py`.
3. Run the script. It changes no file.

```bash
python "<plugin>/scripts/compare_runs.py"
```

Name systems after the script to compare only those. With no system, it compares every run that has `checks.json`. To compare only the runs of one workspace, add `--workspace "<workspace>"`.

## Put the proposals to the person

Write in ASD-STE100: short sentences, active voice, no contractions.

1. Show the table of checks. For each proposal, say in which systems the check fired, and how many plan items act on its finding.
2. Show the list "For a person to judge". The script does not propose these:
   - A check that passed can still be useful. For example, column parity can show which repository made the raw tables, even when every column matches.
   - A check that fired, but that no plan item acts on yet.
   - A check in `observed_in` that did not fire in the run now.
3. For `approach` and `phases`, say that their rule is "change it when a second system shows a better rule". Use in a plan is not proof of a good rule.
4. Ask the person which IDs to approve. Do not approve an ID for them.

## Write the approved IDs

**Warning:** `--apply` changes plugin files. Name only the IDs that the person approved.

```bash
python "<plugin>/scripts/compare_runs.py" --apply <id>,<id>
```

- `--apply` refuses an ID that has no proposal, and then it writes nothing.
- It changes only the `status` and `observed_in` lines, and keeps the comments.
- Tell the person which files changed. Do not commit unless the person asks.
