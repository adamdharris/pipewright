"""A run folder for the tests: a toy model, one claim and one plan item, which a test can change."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipewright.core import Workspace, layout_path  # noqa: E402


def ent(i, t, name, **a):
    return {"id": i, "type": t, "name": name, "status": "exists", "attrs": a, "evidence": [], "in_pipeline": True}


def toy_artefacts() -> dict:
    """The artefacts of a toy run: two tables named T, an operation that loads one, an unknown and a blocked item."""
    model = {"system": "toy", "entities": [ent("obj:DB.RAW.T", "table", "T", fq="DB.RAW.T"), ent("obj:DB.OLD.T", "table", "T", fq="DB.OLD.T"),
                                           ent("op:load", "operation", "load T", op_kind="load")],
             "relations": [{"id": "w", "type": "writes", "from": "op:load", "to": "obj:DB.RAW.T", "confidence": "observed"}]}
    claims = {"claims": [{"id": "U-1", "class": "UNKNOWN", "statement": "Who loads T is not known.", "entities": ["obj:DB.RAW.T"], "resolve_by": "Ask."}]}
    item = {"id": "T-RAW-1", "area": "raw", "target": "Move T.", "target_status": "proposed", "source": ["P1"], "readiness": "blocked",
            "gap": "change", "phase": 2, "current": [{"id": "obj:DB.RAW.T", "name": "T", "type": "table", "status": "exists"}], "contained": 0,
            "downstream": [], "code_to_review": [], "consumers": [], "findings": [], "assumptions": [],
            "unknowns": [{"claim": "U-1", "statement": "Who loads T is not known.", "resolve_by": "Ask."}],
            "blockers": [{"kind": "unknown", "text": "Who loads T is not known."}], "approach": {"label": "exploratory analysis", "answers": []}}
    return {"model.json": model, "claims.json": claims, "checks.json": {"results": []},
            "plan.json": {"items": [item], "coverage": {"rows": []}}, "topology.target.json": {"nodes": [], "transition": []}}


def runfile(run_dir: Path, name: str) -> Path:
    """The path of a run file by its name in the run, in a run folder that a test builds itself; its folder exists."""
    p = run_dir / layout_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def make_run_folder(tmp: Path, artefacts: dict | None = None, system: str = "toy") -> Workspace:
    """Write the artefacts (name in the run -> JSON value, or text for a .yml file) to the run folder, and return its workspace."""
    ws = Workspace(tmp, system)
    ws.dir.mkdir(parents=True, exist_ok=True)
    for name, data in (toy_artefacts() if artefacts is None else artefacts).items():
        ws.path(name).write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return ws
