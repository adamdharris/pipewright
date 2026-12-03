"""migrate_layout.py moves an older run folder to the current layout, and the steps stay as they were."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import migrate_layout  # noqa: E402
import status as st  # noqa: E402
from pipewright.core import LAYOUT, layout_path, old_layout  # noqa: E402
from pipewright.run import Run, input_hashes  # noqa: E402
from runfolder import make_run_folder, toy_artefacts  # noqa: E402


def old_run(tmp_path):
    """A run where MAP ran and recorded its input hashes, then moved back to the old flat layout."""
    a = {**toy_artefacts(), "run.json": {"ok": True, "finished_at": "t1"}, "TARGET.yml": "items: []\n", "SCOPE.yml": "title: toy\n",
         "topology.current.json": {"nodes": [], "edges": []}}
    ws = make_run_folder(tmp_path, a)
    top = json.loads(ws.file("topology.target.json").read_text(encoding="utf-8"))
    top["inputs"] = {"files": input_hashes(ws, "map")}
    ws.file("topology.target.json").write_text(json.dumps(top), encoding="utf-8")
    ws.path("evidence", "db.jsonl").write_text('{"id": "E-1"}\n', encoding="utf-8")
    for name in LAYOUT:                                       # the layout before this change: every file at the top level
        if ws.file(name).exists():
            ws.file(name).rename(ws.dir / name)
    return ws


def files(d: Path) -> dict[str, bytes]:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file() and ".git" not in p.parts}


def test_the_move_keeps_every_file_and_its_content(tmp_path):
    # Catches: a file that the move loses, changes or leaves at the top level.
    ws = old_run(tmp_path)
    before = files(ws.dir)
    assert migrate_layout.main(["toy", "--workspace", str(ws.root)]) == 0
    after = files(ws.dir)
    assert {layout_path(n): b for n, b in before.items()} == after
    assert old_layout(ws.dir) == []


def test_a_second_run_moves_nothing(tmp_path, capsys):
    # Catches: a move that is not safe to run again, for example after a stop.
    ws = old_run(tmp_path)
    migrate_layout.main(["toy", "--workspace", str(ws.root)])
    after = files(ws.dir)
    assert migrate_layout.main(["toy", "--workspace", str(ws.root)]) == 0
    assert files(ws.dir) == after and "Nothing to move" in capsys.readouterr().out


def test_a_file_in_both_places_stops_the_move_and_nothing_moves(tmp_path):
    # Catches: a move that overwrites a newer copy, or moves some files and then stops halfway.
    ws = old_run(tmp_path)
    ws.path("plan.json").write_text('{"newer": true}', encoding="utf-8")
    before = files(ws.dir)
    assert migrate_layout.main(["toy", "--workspace", str(ws.root)]) == 1
    assert files(ws.dir) == before


def test_a_dry_run_moves_nothing(tmp_path):
    # Catches: --dry-run that changes the run folder.
    ws = old_run(tmp_path)
    before = files(ws.dir)
    assert migrate_layout.main(["toy", "--workspace", str(ws.root), "--dry-run"]) == 0
    assert files(ws.dir) == before


def test_a_tracked_file_moves_as_a_git_rename(tmp_path):
    # Catches: a move that git sees as a delete and a new file, so that the history of the file stops.
    ws = old_run(tmp_path)
    git = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], capture_output=True, text=True, check=True).stdout
    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "old layout")
    assert migrate_layout.main(["toy", "--workspace", str(ws.root)]) == 0
    staged = git("status", "--porcelain")
    assert "R  .modernise/analysis/toy/model.json -> .modernise/analysis/toy/data/model.json" in staged


def test_after_the_move_the_recorded_hashes_still_match(tmp_path):
    # Catches: a move that makes MAP stale although no input changed.
    ws = old_run(tmp_path)
    migrate_layout.main(["toy", "--workspace", str(ws.root)])
    r = Run(ws)
    assert r.ran("map") and r.stale("map") == []


def test_status_names_the_move_for_an_old_run_and_shows_no_step_states(tmp_path, monkeypatch):
    # Catches: a status that calls every step "not run" for a run whose files are only at the old place.
    monkeypatch.setattr(st, "git", lambda repo, *a: "p1")
    ws = old_run(tmp_path)
    s = st.status(ws)
    assert s["layout"] == "old" and s["steps"] == [] and "migrate_layout.py" in s["next"]
    migrate_layout.main(["toy", "--workspace", str(ws.root)])
    assert "layout" not in st.status(ws)
