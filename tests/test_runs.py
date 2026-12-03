"""The run index must find each run in its own folder, keep one entry for each system, and never stop a caller."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright import runs  # noqa: E402


def folder(p: Path) -> Path:
    p.mkdir(parents=True)
    return p


def test_a_registered_run_is_found_by_its_system(tmp_path, run_index):
    acme = folder(tmp_path / "acme-dbt" / ".modernise" / "analysis" / "acme")
    runs.register("acme", acme)
    assert runs.runs() == {"acme": acme.resolve()} and run_index.exists()


def test_a_system_has_one_entry_the_last_folder_that_registered_it(tmp_path):
    hold = folder(tmp_path / "hold" / ".modernise" / "analysis" / "acme")
    repo = folder(tmp_path / "acme-dbt" / ".modernise" / "analysis" / "acme")
    runs.register("acme", hold)
    runs.register("acme", repo)                        # the run moved from the holding workspace to its target repository
    assert runs.runs() == {"acme": repo.resolve()}


def test_a_folder_that_no_longer_exists_is_left_out(tmp_path):
    gone = folder(tmp_path / "old" / "acme")
    runs.register("acme", gone)
    gone.rmdir()
    assert runs.runs() == {}


def test_a_damaged_index_is_read_as_empty_and_written_again(tmp_path, run_index):
    run_index.parent.mkdir(parents=True)
    run_index.write_text("{not json", encoding="utf-8")
    assert runs.runs() == {}
    leg = folder(tmp_path / "leg")
    runs.register("legislation", leg)
    assert runs.runs() == {"legislation": leg.resolve()}


def test_a_failed_write_does_not_stop_the_caller(tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv(runs.INDEX_ENV, str(blocker / "runs.json"))     # its folder is a file
    runs.register("acme", folder(tmp_path / "acme"))
    assert "was not updated" in capsys.readouterr().err
