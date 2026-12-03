---
name: explain
description: Answer a question about a Database Modernisation run from its artefacts, in plain STE, with the ID of each source. Use when someone asks "tell me about T-LOAD-1", "what is F-stale-raw-layer", "why is T-RAW-4 blocked", "who reads GRAPH_ACT_NODES", "what breaks if we move ACTS", "what is open in phase 1", or any question about a plan item, claim, check, target component, table, operation or path of a run.
---

# Explain a Database Modernisation run

For: business analysts, SMEs and engineers who ask about an assessment, a map or a plan.

The answer comes only from the artefacts of the run. Do not query a database. Do not edit a file. Do not run ASSESS, MAP or PLAN again unless the person asks.

## Find the run

1. Find the workspace. It is the folder that holds `.modernise/analysis/<system>/data/plan.json`. If the person names no system and the workspace has one, use it. If it has more than one, ask which. A run lives in the target repository of its system. The run index `~/.modernise/runs.json` gives the folder of each run on this computer.
2. The script is `scripts/explain.py` in this plugin. Resolve the plugin root `<plugin>` by ascending two levels (parent.parent) from the actual directory of this loaded `SKILL.md` file. The environment variable `${CLAUDE_PLUGIN_ROOT}` is optional and is not guaranteed in terminal executions or Markdown interpolation. Never resolve `<plugin>` from the shell working directory, and do not confuse it with `--workspace`. Always use quoted absolute script paths for `<plugin>/scripts/explain.py`.

## Get the facts

Run the script for each ID or name in the question:

```bash
python "<plugin>/scripts/explain.py" <system> --workspace "<workspace>" "<id or name>"
```

- An ID gives one card: a plan item (`T-…`), a claim (`F-…`, `A-…`, `U-…`), a check, a target component (`tn-…`), a constraint (`C-…`) or a model ID (`obj:…`).
- A name, for example `ACTS`, can match more than one object. Then the script lists the IDs. Pick the one in the lineage, or ask the person.
- Add `--impact` for "what breaks if" and "who uses" questions. It lists what is downstream.
- For a question about a phase, readiness or all open decisions, read `plan.json` (`phases`, `decisions`, `items`). For "what is open", "who must answer" or "the board", read `plan.json` `questions`: one card for each question, with its column, owner and items. For a path, read the data in `html/pipeline-map.html`, or `topology.current.json`.

## Answer

Write in ASD-STE100: short sentences, active voice, no contractions.

1. Start with one or two sentences that answer the question.
2. Then give the details as bullets. Put the ID in brackets after each statement, for example "Nothing runs the pipeline (F-no-orchestration)."
3. Keep the class of each statement:
   - A FINDING is established by evidence. You can state it as a fact.
   - An ASSUMPTION rests on a basis. Say "the assessment assumes", and give what happens if it is wrong.
   - An UNKNOWN is not established. Say that it is not known, and say how to find out.
   - A plan item with status `proposed` is not agreed. A `decided` item has a record. Say which.
4. If the artefacts do not hold the answer, say so. Name the open question, the UNKNOWN or the step that would find it. Do not guess.
5. Use the business names of the target components when they exist, for example "the legislation export files". Give the technical name once, in code format.
6. Keep the answer short. Offer more detail, for example the code files or the evidence locations, only if the person asks.
