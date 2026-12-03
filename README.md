# pipewright

Plan the modernisation of a database and its data pipelines from evidence, not from memory.

pipewright is a plugin for Claude Code (and for VS Code and the GitHub Copilot CLI, which read the same package). You point it at the repositories of a data system and at its database. It reads the code and runs a **read-only** scan of the database, then builds a model of what exists today: where the data lands, what loads it, what transforms it and what reads it. From that model and a target that you write, it makes a plan of the work, in phases, with every claim linked to the evidence behind it. The target is the shape the system should have, for example a dbt project on Snowflake.

![The report of a pipewright run on the legislation case study: the plan is blocked on one open decision, 8 of 20 checks fired, and every evidence record is accounted for](docs/images/report.png)

*The HTML report of a run on the [public case study](examples/legislation): a legislation pipeline from S3 through dbt to Neo4j.*

```mermaid
flowchart LR
    subgraph evidence["Evidence (read only)"]
        R["Repositories<br/>pipeline code, dbt, Terraform"]
        D[("Database<br/>metadata scan")]
    end
    P["PREFLIGHT<br/>questions, scope, readiness"]
    A["ASSESS<br/>model, checks, claims"]
    M["MAP<br/>current and target lineage"]
    T["TARGET.yml<br/>the shape you want"]
    PL["PLAN<br/>work items, phases, open decisions"]
    G["grill-me / debate<br/>a person decides"]
    RE["REPORT<br/>Markdown + one HTML file"]
    R --> P
    D --> P
    P --> A --> M --> PL --> RE
    T --> PL
    PL --> G --> T
```

## Why

Modernising a data platform usually starts from what people remember: which job loads a table, who reads it, and what breaks if it moves. That memory is incomplete, and a plan built on it is hard to check. pipewright starts from evidence. Every claim in the plan names the code line, the database object or the answer that supports it. Every open decision is listed with the person who must make it. A reviewer can follow each item back to its source.

> Status: early (0.x). The steps below work today. The skill names, the run folder layout and the content pack format can still change between minor versions.

## Try it on the example

The [legislation case study](examples/legislation) is a small, public pipeline built the way many first pipelines are: it lands UK and Queensland legislation in S3, transforms it with dbt and loads a Neo4j graph. It has six design flaws on purpose, and pipewright finds all six. It needs no cloud account: the database is replayed from a saved inventory.

```bash
python examples/legislation/workspace.py ../legislation-workspace
```

```bash
python scripts/modernise.py legislation --workspace ../legislation-workspace
```

Then open `../legislation-workspace/.modernise/analysis/legislation/html/index.html`.

![The current-state pipeline map of the case study: the landing bucket, the storage integration and stage, the load, the raw tables, the dbt builds, the graph tables and the graph database](docs/images/pipeline-map.png)

*The pipeline map that MAP draws from the evidence. Click a node to see what it is and the evidence for it.*

## What a run does

A run is for one system, for example `orders`. It lives in the workspace, in `.modernise/analysis/<system>/`. Each step reads the output of the step before it.

| Step | What it does | What it writes |
|---|---|---|
| **PREFLIGHT** | Asks 8 questions about the source. It searches the repositories and the database for prior work, checks the tools and the access, and drafts the scope. | `SCOPE.yml`, `PREFLIGHT.md`, with a verdict for each step |
| **ASSESS** | Reads the repositories, and scans the database for metadata only. It runs the checks of `checks/catalogue.yml` and writes claims, each with its evidence. | `ASSESSMENT.md`, `data/model.json`, `data/claims.json`, `data/checks.json`, `data/run.json` |
| **MAP** | Draws the current pipeline and the target as lineage views. | `data/topology.*.json`, Mermaid diagrams |
| **PLAN** | Compares the current state with your target (`TARGET.yml`) and makes the work items, phases and open decisions. | `PLAN.md`, `data/plan.json` |
| **REPORT** | Puts it all in one report, and in one self-contained HTML file that needs no network. | `REPORT.md`, `html/index.html`, `html/pipeline-map.html` |

pipewright knows when a step is stale. If a repository, the database evidence or the target changes, `status` tells you which steps to run again and gives the exact command.

## Skills

Call each skill as `/pipewright:<skill>`.

| Skill | Use it to |
|---|---|
| `preflight` | Start a run: the questions, the scope and the readiness checks. Run this first. |
| `run` | Run ASSESS, MAP, PLAN and REPORT: all of them, only the stale ones, or one step. It asks before ASSESS queries the database. |
| `status` | See where a run is, why a step is stale, and the next command. |
| `explain` | Ask a question about a run, for example "why is T-RAW-4 blocked". The answer cites the ID of each source. |
| `grill-me` | Close the open decisions of a plan in a structured interview. Each answer is recorded, and each round is a git checkpoint. |
| `debate` | Close open decisions without an interview. Two agents argue from the policy rules, a script checks every citation, and the answers go to one pull request for a person to approve. |
| `plan-critic` | Review the plan through data-pipeline lenses (replay, late files, schema drift, cut-over, least privilege, cost and more). |
| `architecture-review` | Give an architecture review of the target dbt repository the constraints of the run, and keep its results in the run. |
| `compare-runs` | Compare the runs of two or more systems, and propose which checks have been seen often enough to confirm. |

## Safety

- **The database scan is read-only.** Every statement goes through a guard (`scripts/pipewright/readonly.py`) that allows metadata reads only and refuses anything else before it reaches the database. The session checks its role first (`scripts/pipewright/roles.py`), and every statement is logged.
- **The data profile is separate and limited.** It reads aggregates from samples, through its own guard (`scripts/pipewright/profileguard.py`).
- **ASSESS asks first.** The `run` skill tells you why ASSESS needs the database, and asks before it queries it. `--skip-db` reuses the evidence of the last run.
- **Decisions belong to people.** `grill-me` and `debate` propose answers. A person approves them in a pull request or in the interview.

## Requirements

- Python 3.10 or later, with `pyyaml` and `markdown`:

  ```bash
  python -m pip install pyyaml markdown
  ```

- git.
- Database access: Snowflake today, through `snowflake-connector-python` or the `snow` CLI, with a read-only role. Without live access, ASSESS can replay a saved inventory (the `Offline` adapter in `scripts/pipewright/session.py`).

## Install

### Claude Code

```bash
claude plugin marketplace add adamdharris/pipewright
```

```bash
claude plugin install pipewright@pipewright
```

In a session, `/plugin marketplace add adamdharris/pipewright` and `/plugin install pipewright@pipewright` do the same. To try a local checkout without installing it, start Claude Code with `claude --plugin-dir <path to this folder>`.

### VS Code (GitHub Copilot chat)

VS Code reads the same Claude-format package as an agent plugin. You do not need an extension.

1. Turn on the setting `chat.plugins.enabled`.
2. Run **Chat: Install Plugin from Source**, and give `https://github.com/adamdharris/pipewright`.

### GitHub Copilot CLI

```bash
copilot plugin marketplace add adamdharris/pipewright
```

```bash
copilot plugin install pipewright@pipewright
```

## Use it

In the workspace of the system, which is usually its target repository:

```text
/pipewright:preflight orders
/pipewright:run orders
/pipewright:status orders
```

Then write or refine `TARGET.yml`, run the stale steps again, and close the open decisions with `grill-me` or `debate`.

## Make it fit your team: content packs

The plugin ships neutral content: vendor best practice (`policy/vendor.yml`), the checks, the plan phases, the preflight questions and the conventions (`conventions.yml`). A team keeps its own rules in a **content pack**. A pack is a folder with the same layout (`policy/`, `checks/`, `plan/`, `preflight/`, `conventions.yml`). A run lays the pack over the plugin's content:

- a pack item replaces the plugin item with the same `id`, and a new `id` is added;
- a pack policy file adds a source (`kind: team_paper`, `practice` or `vendor`);
- a pack can require a ticket key, set its pattern and the run branch, and name more infrastructure folders;
- a pack can make the autonomy rules stricter, never weaker.

Name your packs in `PIPEWRIGHT_PACKS` (folders separated by `;` on Windows and `:` elsewhere), or in `packs:` in `SCOPE.yml`. Each run records the packs it read, with a hash of each, in `data/run.json`. See [policy/README.md](policy/README.md) and the "Content pack" entry in [GLOSSARY.md](GLOSSARY.md).

## For contributors

```bash
python -m pip install pyyaml markdown jinja2 pytest ruff
```

```bash
python -m pytest tests -q
```

The scripts are in `scripts/` (the shared package is `scripts/pipewright/`), the skills in `skills/<name>/SKILL.md`, and the plugin manifests in `.claude-plugin/`. [GLOSSARY.md](GLOSSARY.md) defines the terms that the code and the skills use. Use them as they are defined there.

## Licence

MIT, see [LICENSE](LICENSE). The vendored Mermaid build in `assets/` is also MIT-licensed (see [assets/README.md](assets/README.md)), and the legislation sample keeps its own licences (see [examples/legislation/ATTRIBUTION.md](examples/legislation/ATTRIBUTION.md)).

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) and [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).
