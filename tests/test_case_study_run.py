"""pipewright on the legislation case study: ASSESS to REPORT with no database, and the flaws that the checks find.

The run replays the example warehouse (examples/legislation/warehouse/inventory.json) through the Offline adapter,
so it needs no network, no Snowflake and none of the example's own packages.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "examples" / "legislation"
sys.path.insert(0, str(CASE))
sys.path.insert(0, str(ROOT / "scripts"))
import discover_db  # noqa: E402
import workspace  # noqa: E402

# The flaws of the example (examples/legislation/README.md), and the check that finds each one.
FOUND = ["load-in-model-hook", "source-model-select-star", "no-data-quality-controls", "landing-integration-writable",
         "single-environment", "non-incremental-operations"]
# The checks that must not fire: the load macro writes the raw tables (COPY INTO {{ table }}, a source() of the hooks).
NOT_FIRED = ["object-without-producer", "transform-sources-not-loaded-by-pipeline"]


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    ws = workspace.make(tmp_path_factory.mktemp("case") / "ws")
    env = {**os.environ, "PIPEWRIGHT_RUN_INDEX": str(ws / "runs.json"), "PIPEWRIGHT_SNAPSHOTS": str(ws / "snapshots")}
    env.pop("PIPEWRIGHT_PACKS", None)
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "modernise.py"), workspace.SYSTEM, "--workspace", str(ws)],
                       env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-2000:]
    return ws / ".modernise" / "analysis" / workspace.SYSTEM


def data(run: Path, name: str):
    return json.loads((run / "data" / name).read_text(encoding="utf-8"))


def test_the_whole_run_completes_with_no_database_and_writes_the_report(run):
    for f in ("ASSESSMENT.md", "PLAN.md", "REPORT.md", "html/index.html", "html/pipeline-map.html"):
        assert (run / f).is_file(), f
    manifest = data(run, "run.json")
    assert manifest["ok"] is True
    assert data(run, "plan.validation.json") == {"valid": True, "errors": []}
    assert [i["id"] for i in data(run, "plan.json")["items"]] == ["T-LAND-1", "T-LOAD-1", "T-TRN-1", "T-TRN-2", "T-ENV-1",
                                                                  "T-SRV-1", "T-ORC-1"]


def test_the_checks_find_the_flaws_of_the_example(run):
    results = {r["check"]: r for r in data(run, "checks.json")["results"]}
    assert {c: results[c]["status"] for c in FOUND} == {c: "fired" for c in FOUND}
    assert {c: results[c]["status"] for c in NOT_FIRED} == {c: "pass" for c in NOT_FIRED}
    assert "RAW_PROD_DB" in results["single-environment"]["detail"]
    # both full reloads: the graph script deletes the whole graph, the load macro recreates each raw table
    how = {i["operation"]: i["how"] for i in results["non-incremental-operations"]["items"]}
    assert how["op:graph_load:legislation-pipeline:graph/load_neo4j.py"] == "all target data deleted before write"
    assert [h for o, h in how.items() if o.startswith("op:load:")] == ["replace (table recreated before load)"]


def test_the_inventory_is_up_to_date_with_discovery():
    p = subprocess.run([sys.executable, str(CASE / "warehouse" / "build_inventory.py"), "--check"], capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "not answered" not in p.stdout


def test_a_database_of_scope_can_name_its_offline_inventory(tmp_path):
    (tmp_path / "inv.json").write_text('{"show integrations": [[], null]}', encoding="utf-8")
    assert discover_db.offline_inventory([], {"offline": "inv.json"}, tmp_path) == {"show integrations": [[], None]}
    assert discover_db.offline_inventory([], {"connection": "live"}, tmp_path) is None
    assert discover_db.offline_inventory(["x", "--offline", str(tmp_path / "inv.json")], {}, Path("elsewhere"))
    with pytest.raises(SystemExit, match="No offline inventory"):
        discover_db.offline_inventory([], {"connection": "c", "offline": "missing.json"}, tmp_path)


def test_the_workspace_must_be_outside_the_plugin():
    with pytest.raises(SystemExit, match="inside the plugin repository"):
        workspace.make(CASE / ".demo" / "ws")
