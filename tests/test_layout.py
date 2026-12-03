"""The run folder layout: a name in the run and its path convert both ways, and Run reads and writes through the layout.

The tests patch LAYOUT with a small layout of the same shape, so that they do not depend on the full table.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import core  # noqa: E402
from pipewright.core import Workspace, layout_name, layout_path, read_evidence  # noqa: E402
from pipewright.run import Run, input_hashes  # noqa: E402

PLANNED = {"model.json": "data", "plan.json": "data", "run.json": "data", "evidence": "raw"}


@pytest.fixture
def layout(monkeypatch):
    monkeypatch.setattr(core, "LAYOUT", dict(PLANNED))


def test_an_empty_layout_keeps_every_file_at_the_top_level(monkeypatch):
    # Catches: a resolver that moves a file that LAYOUT does not name.
    monkeypatch.setattr(core, "LAYOUT", {})
    assert layout_path("model.json") == "model.json"
    assert layout_path("evidence/db.jsonl") == "evidence/db.jsonl"
    assert layout_name("model.json") == "model.json"


@pytest.mark.parametrize("name, path", [("model.json", "data/model.json"), ("evidence/db.jsonl", "raw/evidence/db.jsonl"),
                                        ("REPORT.md", "REPORT.md"), ("debates/S-020/T-1.json", "debates/S-020/T-1.json")])
def test_a_name_and_its_path_convert_both_ways(layout, name, path):
    # Catches: a file that a writer puts in data/ but a reader looks for at the top level, or the reverse.
    assert layout_path(name) == path
    assert layout_name(path) == name


def test_a_file_of_the_same_name_in_another_folder_does_not_move(layout):
    # Catches: a key that matches by file name alone, for example debates/S-020/plan.json.
    assert layout_path("debates/S-020/plan.json") == "debates/S-020/plan.json"
    assert layout_name("data/REPORT.md") == "data/REPORT.md"


def test_run_writes_and_reads_an_artefact_in_its_subfolder(layout, tmp_path):
    # Catches: Run.write or Run.read that joins the run folder and the name itself.
    ws = Workspace(tmp_path, "toy")
    Run(ws).write("plan.json", {"items": []})
    assert (ws.dir / "data" / "plan.json").exists() and not (ws.dir / "plan.json").exists()
    assert Run(ws).read("plan.json") == {"items": []}
    assert Run(ws).read(ws.dir / "data" / "plan.json") == {"items": []}   # an absolute path gives the name back


def test_the_recorded_input_hashes_keep_the_name(layout, tmp_path):
    # Catches: a move that changes the keys of inputs.files, so that every step turns stale with no change of content.
    ws = Workspace(tmp_path, "toy")
    ws.path("model.json").write_text("{}", encoding="utf-8")
    assert (ws.dir / "data" / "model.json").exists()
    assert input_hashes(ws, "map")["model.json"] is not None


def test_the_evidence_is_read_from_its_subfolder(layout, tmp_path):
    # Catches: evidence that ASSESS writes to raw/ but the map page and --skip-db cannot find.
    ws = Workspace(tmp_path, "toy")
    ws.path("evidence", "db.jsonl").write_text('{"id": "E-1"}\n', encoding="utf-8")
    assert (ws.dir / "raw" / "evidence" / "db.jsonl").exists()
    assert [e["id"] for e in read_evidence(ws)] == ["E-1"]
