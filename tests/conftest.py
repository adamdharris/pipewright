"""Each test has its own run index, so that no test reads or changes ~/.modernise/runs.json."""
import pytest


@pytest.fixture(autouse=True)
def run_index(tmp_path, monkeypatch):
    f = tmp_path / "run-index" / "runs.json"
    monkeypatch.setenv("PIPEWRIGHT_RUN_INDEX", str(f))      # a script started with subprocess gets it too
    monkeypatch.setenv("PIPEWRIGHT_SNAPSHOTS", str(tmp_path / "snapshots"))   # git snapshots of the target refs (refsnap.py)
    monkeypatch.delenv("PIPEWRIGHT_PACKS", raising=False)   # no test reads the content packs of the person who runs it (packs.py)
    return f
