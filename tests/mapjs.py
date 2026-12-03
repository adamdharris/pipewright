"""The browser code of the pipeline map (scripts/map/) in Node. The tests load the same files that the page inlines."""
import json
import shutil
import subprocess
from pathlib import Path

MAP = Path(__file__).resolve().parents[1] / "scripts" / "map"
NODE = shutil.which("node")
# The interface of the map state (state.js). The page inlines it with no exports; Node needs them.
STATE = ("FLOW", "ACCESS", "LAYER", "starts", "graphIndex", "reach", "neighbours", "scopeNodes", "trace", "visible", "counts",
         "describe", "encodeState", "decodeState", "filled", "hashChange")


def js(name: str) -> str:
    return (MAP / name).read_text(encoding="utf-8")


def _state_module(tmp_path: Path) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "state.js").write_text(js("state.js") + "\nmodule.exports = {" + ", ".join(STATE) + "};\n", encoding="utf-8")


def node_test(tmp_path: Path, tests: str) -> None:
    """Run node:test tests that require("./state.js")."""
    _state_module(tmp_path)
    (tmp_path / "map.test.js").write_text(tests, encoding="utf-8")
    r = subprocess.run([NODE, "--test", "map.test.js"], capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def node_eval(tmp_path: Path, page: dict, script: str):
    """Run script with M (the map state), P (the page data) and ids(set) in scope; it gives its result with out(x)."""
    _state_module(tmp_path)
    (tmp_path / "page.json").write_text(json.dumps(page, default=str), encoding="utf-8")
    (tmp_path / "eval.js").write_text('const M = require("./state.js"), P = require("./page.json");\n'
                                      "const ids = s => [...s].sort(), out = x => process.stdout.write(JSON.stringify(x));\n"
                                      + script, encoding="utf-8")
    r = subprocess.run([NODE, "eval.js"], capture_output=True, text=True, encoding="utf-8", cwd=tmp_path, timeout=60)
    assert r.returncode == 0, r.stderr[-4000:]
    return json.loads(r.stdout)
