#!/usr/bin/env python3
"""Make a pipewright workspace for the legislation case study, so that you can run pipewright on the example.

usage: python examples/legislation/workspace.py <folder>

The folder must be outside this repository: pipewright does not read its own folder as evidence. It gets:
  <folder>/legislation-pipeline/   a git repository with the code of the example pipeline: the dbt project at its
                                   root, as most dbt repositories have it, and infra/, pipeline/ and graph/ beside it
  <folder>/.modernise/analysis/legislation/SCOPE.yml   the scope of the run, with the offline database inventory
  <folder>/.modernise/analysis/legislation/TARGET.yml  the target of the modernisation (run/TARGET.yml)
  <folder>/warehouse/inventory.json   the Snowflake metadata of the example warehouse, for the Offline adapter

Then, in the folder: /pipewright:run legislation, or
  python <plugin>/scripts/modernise.py legislation --workspace <folder>
The database is replayed from the inventory, so no Snowflake account is needed.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parents[1]
SYSTEM = "legislation"
REPO = "legislation-pipeline"
CODE = ["infra", "pipeline", "graph", "compose.yml", "README.md", "ATTRIBUTION.md"]
IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "target", "logs", ".user.yml", ".demo", "extracted", "sample")

SCOPE = """# Scope of the pipewright run on the legislation case study. examples/legislation/workspace.py wrote it.
system: {system}
title: "Legislation graph: S3 landing, dbt, Neo4j"

seeds:
  keywords: [legislation, provisions, amendments, citations, acts]
  hints: ["legislation.gov.uk", "legislation.qld.gov.au"]

source:
  samples: []

repositories:
  - name: {repo}
    path: {repo_path}
    role_hint: "the current pipeline: S3 landing, dbt transformation, Neo4j load, Terraform"

databases:
  - connection: example
    engine: snowflake
    databases: [RAW_DB]
    schemas: [LEGISLATION, SRC, GRAPH]
    account_level: true
    role_keywords: [LEGISLATION]
    pipeline_roles: [TRANSFORM_ROLE]
    # The example has no live warehouse: ASSESS replays this saved inventory (the Offline adapter).
    offline: warehouse/inventory.json

search_roots: []

target:
  file: TARGET.yml
"""


def git(path: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True)


def make(folder: Path) -> Path:
    folder = folder.resolve()
    if folder == PLUGIN_ROOT or PLUGIN_ROOT in folder.parents:
        raise SystemExit(f"{folder} is inside the plugin repository. Give a folder outside it.")
    repo = folder / REPO
    if repo.exists():
        raise SystemExit(f"{repo} exists. Give a new folder, or remove it first.")
    repo.mkdir(parents=True)
    for src in sorted((HERE / "dbt").iterdir()):            # the dbt project is the root of the repository
        if src.name not in ("target", "logs", ".user.yml"):
            (shutil.copytree(src, repo / src.name, ignore=IGNORE) if src.is_dir() else shutil.copy2(src, repo / src.name))
    for name in CODE:
        src = HERE / name
        if src.is_dir():
            shutil.copytree(src, repo / name, ignore=IGNORE)
        elif src.is_file():
            shutil.copy2(src, repo / name)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=pipewright example", "-c", "user.email=example@example.invalid",
        "commit", "-q", "-m", "The legislation pipeline before modernisation")
    run = folder / ".modernise" / "analysis" / SYSTEM
    run.mkdir(parents=True, exist_ok=True)
    (run / "SCOPE.yml").write_text(SCOPE.format(system=SYSTEM, repo=REPO, repo_path=repo.as_posix()), encoding="utf-8")
    shutil.copy2(HERE / "run" / "TARGET.yml", run / "TARGET.yml")
    (folder / "warehouse").mkdir(exist_ok=True)
    shutil.copy2(HERE / "warehouse" / "inventory.json", folder / "warehouse" / "inventory.json")
    return folder


def main(argv: list[str]) -> int:
    if not argv:
        raise SystemExit(__doc__)
    folder = make(Path(argv[0]))
    print(f"workspace: {folder}\nnext: python \"{PLUGIN_ROOT / 'scripts' / 'modernise.py'}\" {SYSTEM} --workspace \"{folder}\"")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
