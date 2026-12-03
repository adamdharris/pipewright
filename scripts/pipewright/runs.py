"""The run index: where each Database Modernisation run on this computer lives.

A run lives in the target repository of its system (<repo>/.modernise/analysis/<system>), or in a
holding workspace until the target repository is decided. So the runs are in different folders,
and no folder holds them all. The index records the analysis folder of each system. The pipeline
selector of the pages and compare_runs.py read it.

The index is on this computer only: ~/.modernise/runs.json, or the file that PIPEWRIGHT_RUN_INDEX names.
The pages are on this computer only too (html/ is not committed). preflight.py check and the two
page renderers add their run. A system has one entry: the last folder that registered it. A folder
that no longer exists is left out when the index is read.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path

INDEX_ENV = "PIPEWRIGHT_RUN_INDEX"


def index_file() -> Path:
    return Path(os.environ.get(INDEX_ENV) or Path.home() / ".modernise" / "runs.json")


def _read() -> dict:
    try:
        data = json.loads(index_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def register(system: str, analysis_dir: Path) -> None:
    """Add or move the entry of a system. The index is a convenience: a failed write does not stop the caller."""
    data = _read()
    data[system] = {"dir": Path(analysis_dir).resolve().as_posix(), "seen": dt.datetime.now().isoformat(timespec="seconds")}
    f = index_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(dict(sorted(data.items())), indent=2), encoding="utf-8")
        tmp.replace(f)
    except OSError as e:
        print(f"note: the run index {f} was not updated: {e}", file=sys.stderr)


def runs() -> dict[str, Path]:
    """System -> analysis folder, for each run in the index whose folder exists."""
    out = {}
    for system, entry in _read().items():
        d = Path(str((entry or {}).get("dir") or "")) if isinstance(entry, dict) else None
        if d and str(d) not in ("", ".") and d.is_dir():
            out[system] = d
    return dict(sorted(out.items()))
