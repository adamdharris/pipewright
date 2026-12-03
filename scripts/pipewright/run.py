"""The artefacts of one run, and the rules that read them.

A run is the folder of one system in a workspace (see GLOSSARY.md). ARTEFACTS lists its JSON
artefacts, with the step that writes each one and the value of a missing one. Only Run reads
and writes them: a step reads with Run.read (or a property such as Run.model), stops with
Run.require when an input is missing, and writes with Run.write. Run reads each artefact the
first time that a caller asks for it, and keeps it. A missing file gives its default, and its
name goes in Run.missing. The rules (fired, addresses, readiness, the counts, valid,
the Stale step of MAP, PLAN, REPORT and the critic, a lineage view from an older MAP and the
first blocked phase) are only in this module, so that each page and each command gives the
same answer. A reader does not compute them from the artefacts itself. A step records the
inputs that it read with input_hashes (REPORT: record_report); Run.stale compares them.

Preflight results, decision reviews, conformance, policy locks, shadow results, the review candidate log
(reviews/candidates.json) and JSON files
of debates/S-NNN/ use the same read/write seam. judged_debates selects only the judged items,
not the cases or briefs beside them. read_text/write_text own run text, including SCOPE.yml
and the selected target (TARGET). Writes and removal invalidate derived properties, including
those inherited by CardRun. External answers, cases, verdicts and policy source documents are
inputs to commands, not registered run artefacts.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path


from . import packs
from .core import Workspace, layout_name, read_evidence, read_json, read_target, sha16, write_json
from .graph import Graph

# the readiness of a plan item (see GLOSSARY.md). PLAN sets it; readers only read it.
READY, NEEDS_AGREEMENT, BLOCKED = "ready", "needs agreement", "blocked"
READINESS = (READY, NEEDS_AGREEMENT, BLOCKED)


def fired(claim: dict, checks: dict[str, dict]) -> bool:
    """The fired rule: a FINDING with at least one linked check that fired. PLAN uses it too."""
    return claim.get("class") == "FINDING" and any(checks.get(k, {}).get("status") == "fired" for k in claim.get("checks", []))


def addresses(item: dict) -> list[dict]:
    """The findings of a plan item that it states as its reason, and that fired when PLAN ran."""
    return [f for f in item.get("findings", []) if "stated" in f.get("basis", []) and f.get("check_result") == "fired"]


def touches(item: dict) -> list[dict]:
    """The findings of a plan item that fired when PLAN ran, but that the item does not state."""
    return [f for f in item.get("findings", []) if "stated" not in f.get("basis", []) and f.get("check_result") == "fired"]


# ---------------------------------------------------------------- stale steps (see GLOSSARY.md: Stale step)

TARGET = "<target>"   # the target file that SCOPE.yml names (TARGET.yml if it names none)

# The run files that each step reads. A step is stale when one of them changed after the step ran.
# ASSESS is not here: its inputs are SCOPE.yml, the repositories and the database, which status.py checks with git.
# SCOPE.yml is not an input of MAP or PLAN: a change to it makes ASSESS stale, or is for a person to check.
# CRITIC.json is not an input of PLAN, though PLAN reads it: CRITIC reads plan.json, and each would make the other stale.
STEP_INPUTS: dict[str, tuple[str, ...]] = {
    "map": ("model.json", "claims.json", TARGET),
    "plan": ("model.json", "claims.json", "claims.validation.json", "checks.json", "run.json", TARGET),
    "report": ("plan.json", "run.json", "topology.current.json", "topology.target.json", "SCOPE.yml", "claims.json", "checks.json",
               "coverage.json", "descriptions.generated.yml", "DECISION_REVIEWS.json", TARGET),
    "critic": ("plan.json", TARGET),
}
# The outputs of each step. A step ran when all of its outputs exist.
STEP_OUTPUTS: dict[str, tuple[str, ...]] = {
    "map": ("topology.current.json", "topology.target.json"),
    "plan": ("plan.json",),
    "report": ("REPORT.md", "html/index.html", "html/pipeline-map.html"),
    "critic": ("CRITIC.json",),
}
REPORT_RECORD = "report.json"   # REPORT writes Markdown and HTML, so its inputs go in a file of their own, one entry for each output
SLACK = 1.0   # seconds: in the fallback to file times, an output of the same run can have a time a little before an input


def _target_file(ws: Workspace) -> Path:
    return Run(ws).target_file


def content_hash(data: bytes) -> str:
    """The hash of a text input with CRLF line ends read as LF. A git checkout with core.autocrlf can change the line
    ends of a file and nothing else; that is not a change of its content, so it does not make a step stale."""
    return sha16(data.replace(b"\r\n", b"\n"))


def input_hashes(ws: Workspace, step: str, raw: bool = False) -> dict[str, str | None]:
    """The hash of each input of a step now, by file name (content_hash). None for a file that does not exist.
    raw: the hash of the bytes as they are, as the steps recorded it before content_hash."""
    out = {}
    for name in STEP_INPUTS[step]:
        f = _target_file(ws) if name == TARGET else ws.file(name)
        out[f.name if name == TARGET else name] = ((sha16 if raw else content_hash)(f.read_bytes())) if f.exists() else None
    return out


def record_report(ws: Workspace, output: str) -> None:
    """Record the inputs of one output of REPORT (for example "REPORT.md") in report.json. Call it when the output is written."""
    r = Run(ws)
    rec = r.read(REPORT_RECORD)
    rec.setdefault("outputs", {})[output] = {"files": input_hashes(ws, "report")}
    r.write(REPORT_RECORD, rec)


@dataclass(frozen=True)
class Blocked:
    """The first blocked phase: its number, its title and the decisions that block it, in item order."""
    phase: int
    title: str | None
    decisions: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Artefact:
    """A JSON artefact of a run: the step that writes it, and the value that a reader gets when it is missing."""
    step: str
    default: dict | list


# The JSON artefacts of a run. Only Run reads and writes them: a script names an artefact here, not a path.
ARTEFACTS: dict[str, Artefact] = {
    "repo_inventory.json": Artefact("assess", []),
    "model.json": Artefact("assess", {}),
    "coverage.json": Artefact("assess", {}),
    "checks.json": Artefact("assess", {}),
    "claims.json": Artefact("assess", {}),
    "claims.validation.json": Artefact("assess", {}),
    "run.json": Artefact("assess", {}),
    "topology.current.json": Artefact("map", {}),
    "topology.target.json": Artefact("map", {}),
    "plan.json": Artefact("plan", {}),
    "plan.validation.json": Artefact("plan", {}),
    "CRITIC.json": Artefact("critic", {}),
    "preflight.json": Artefact("preflight", {}),
    "DECISION_REVIEWS.json": Artefact("debate", {}),
    "conformance.json": Artefact("conformance", {}),
    "policy.lock.json": Artefact("debate", {}),
    "shadow.json": Artefact("debate", {}),
    "reviews/candidates.json": Artefact("review", {}),
    REPORT_RECORD: Artefact("report", {}),
}


def _artefact(name: str) -> Artefact:
    if name in ARTEFACTS:
        return ARTEFACTS[name]
    if re.fullmatch(r"debates/S-\d{3}/(?:briefs/)?[\w.-]+\.json", name):
        return Artefact("debate", [] if name.endswith(("/constraints.json", "/round.json")) else {})
    raise KeyError(f"not an artefact of a run: {name}")


class Run:
    """The artefacts of one run. Each file is read on first use, then kept. Run.write replaces the kept value."""

    def __init__(self, ws: Workspace):
        self.ws = ws
        self.dir = ws.dir
        self.missing: list[str] = []   # the files that were not found, in the order that they were asked for
        self._read: dict[str, object] = {}

    def _name(self, name: str | Path) -> str:
        p = Path(name)
        if p.is_absolute():
            p = p.relative_to(self.dir)
        if ".." in p.parts:
            raise ValueError(f"not a path in the run: {name}")
        return layout_name(p)

    def _invalidate(self) -> None:
        for cls in type(self).__mro__:
            for k, v in vars(cls).items():
                if isinstance(v, cached_property):
                    self.__dict__.pop(k, None)

    def read(self, name: str | Path):
        """A registered artefact (fixed or debate-session JSON), or its default if missing or null."""
        name = self._name(name)
        spec = _artefact(name)
        if name not in self._read:
            f = self.ws.file(name)
            value = read_json(f) if f.exists() else None
            if not f.exists():
                self._miss(name)
            self._read[name] = copy.deepcopy(spec.default) if value is None else value
        return self._read[name]

    def require(self, *names: str) -> None:
        """Stop the script when an artefact is missing or empty, and name the step that writes it."""
        gone = [n for n in names if not self.read(n)]
        if gone:
            steps = " and ".join(dict.fromkeys(_artefact(self._name(n)).step.upper() for n in gone))
            raise SystemExit(f"missing artefacts: {', '.join(gone)}. Run {steps} first.")

    def write(self, name: str | Path, value) -> None:
        """Write a registered artefact. A reader of this Run then gets the new value."""
        name = self._name(name)
        _artefact(name)
        write_json(self.ws.path(name), value)
        self._read[name] = value
        if name in self.missing:
            self.missing.remove(name)
        self._invalidate()

    def read_text(self, name: str | Path) -> str:
        """Read run text; TARGET names the target file selected by SCOPE.yml. Missing text raises."""
        if name == TARGET:
            self.target   # use the same duplicate-key check as every parsed target reader
        f = self.target_file if name == TARGET else self.ws.file(self._name(name))
        return f.read_bytes().decode("utf-8")

    def write_text(self, name: str | Path, text: str) -> None:
        """Write run text without changing its newlines, then invalidate derived values."""
        f = self.target_file if name == TARGET else self.ws.file(self._name(name))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(text.encode("utf-8"))
        key = self._name(name) if name != TARGET else f.name
        self._read.pop(key, None)
        if key in self.missing:
            self.missing.remove(key)
        self._invalidate()

    def remove(self, name: str | Path) -> None:
        """Remove a run file, including its kept value. A missing file raises."""
        name = self._name(name)
        self.ws.file(name).unlink()
        self._read.pop(name, None)
        self._invalidate()
        if name in self.missing:
            self.missing.remove(name)

    def judged_debates(self, session: str | None = None) -> dict[str, dict]:
        """Judged items only, in file order; cases and briefs are not judgements."""
        if session is not None and not re.fullmatch(r"S-\d{3}", session):
            raise SystemExit("--session S-NNN is required: start a grill session first (grill_session.py start)")
        folder = self.dir / "debates"
        files = (folder / session).glob("*.json") if session else folder.glob("S-*/*.json")
        return {self._name(f): self.read(f) for f in sorted(files)
                if re.fullmatch(r"T-[A-Z]{2,4}-\d+\.json", f.name)}

    def _miss(self, name: str) -> None:
        if name not in self.missing:
            self.missing.append(name)

    # ------------------------------------------------------------ the artefacts

    @cached_property
    def scope(self) -> dict:
        """SCOPE.yml with its defaults, or {} if the run has no scope file."""
        if not self.ws.file("SCOPE.yml").exists():
            self._miss("SCOPE.yml")
            return {}
        return self.ws.scope()

    def require_scope(self) -> dict:
        """The scope for a command that cannot run before preflight has drafted it."""
        return self.scope if self.ws.file("SCOPE.yml").exists() else self.ws.scope()

    @cached_property
    def model(self) -> dict:
        m = self.read("model.json")
        m.setdefault("entities", [])
        m.setdefault("relations", [])
        return m

    @cached_property
    def graph(self) -> Graph:
        return Graph(self.model)

    @cached_property
    def claims(self) -> dict[str, dict]:
        return {c["id"]: c for c in self.read("claims.json").get("claims", [])}

    @cached_property
    def checks(self) -> dict[str, dict]:
        return {r["check"]: r for r in self.read("checks.json").get("results", [])}

    @cached_property
    def plan(self) -> dict:
        return self.read("plan.json")

    @cached_property
    def items(self) -> dict[str, dict]:
        return {i["id"]: i for i in self.plan.get("items", [])}

    @cached_property
    def run_record(self) -> dict:
        """run.json: what ASSESS ran, and if it succeeded."""
        return self.read("run.json")

    @cached_property
    def coverage(self) -> dict:
        return self.read("coverage.json")

    @cached_property
    def claims_validation(self) -> dict:
        return self.read("claims.validation.json")

    @cached_property
    def plan_validation(self) -> dict:
        return self.read("plan.validation.json")

    @cached_property
    def lineage(self) -> dict:
        """The lineage view, topology.current.json. MAP sets the layer and the group of each node; readers only read them."""
        v = self.read("topology.current.json")
        for k in ("nodes", "edges", "layers"):
            v.setdefault(k, [])
        return v

    @cached_property
    def target_topology(self) -> dict:
        return self.read("topology.target.json")

    @cached_property
    def target_file(self) -> Path:
        """The target path selected by SCOPE.yml; shared by readers and text editors."""
        return self.ws.target_file(self.scope)

    @cached_property
    def target(self) -> dict:
        """The target file that SCOPE.yml names (TARGET.yml if it names none)."""
        f = self.target_file
        if not f.exists():
            self._miss(f.name)
            return {}
        return read_target(f)

    @cached_property
    def evidence(self) -> dict[str, dict]:
        return {e["id"]: e for e in read_evidence(self.dir)}

    @cached_property
    def check_questions(self) -> dict[str, str | None]:
        """The question of each check in the plugin catalogue."""
        cat = packs.load("checks/catalogue.yml", self.scope, self.ws.root)
        return {c["id"]: c.get("question") for c in (cat.get("checks") if isinstance(cat, dict) else cat) or []}

    # ------------------------------------------------------------ the rules

    def fired(self, claim: dict) -> bool:
        """A FINDING with at least one linked check that fired, from checks.json."""
        return fired(claim, self.checks)

    def addresses(self, item: dict) -> list[dict]:
        return addresses(item)

    def touches(self, item: dict) -> list[dict]:
        return touches(item)

    def addressed_by(self, claim_id: str) -> list[str]:
        """The IDs of the plan items that address a finding, in plan order."""
        return [i["id"] for i in self.items.values() if any(f["claim"] == claim_id for f in self.addresses(i))]

    @cached_property
    def fired_findings(self) -> list[dict]:
        """The Fired findings, in claims order."""
        return [c for c in self.claims.values() if self.fired(c)]

    def disposition(self, claim_id: str) -> dict | None:
        """The reason that PLAN recorded for no action on a fired finding, or None."""
        return next((f for f in self.plan.get("findings_dispositioned", []) if f["claim"] == claim_id), None)

    @property
    def finding_counts(self) -> dict[str, int]:
        """The Fired findings: how many fired, are addressed by an item, have a reason for no action, or are not addressed."""
        ids = [c["id"] for c in self.fired_findings]
        addressed = [i for i in ids if self.addressed_by(i)]
        reasoned = [i for i in ids if i not in addressed and self.disposition(i)]
        return {"fired": len(ids), "addressed": len(addressed), "dispositioned": len(reasoned),
                "unaddressed": len(ids) - len(addressed) - len(reasoned)}

    def items_with(self, readiness: str) -> list[dict]:
        """The plan items with this readiness, in plan order."""
        return [i for i in self.items.values() if i.get("readiness") == readiness]

    @property
    def blocked_items(self) -> list[dict]:
        return self.items_with(BLOCKED)

    @property
    def readiness_counts(self) -> dict[str, int]:
        return {k: len(self.items_with(k)) for k in READINESS}

    def ran(self, step: str) -> bool:
        """A step ran when all of its outputs exist: "map", "plan", "report" or "critic"."""
        return all(self.ws.file(o).exists() for o in STEP_OUTPUTS[step])

    def stale(self, step: str) -> list[str]:
        """Why a step is stale (see GLOSSARY.md: Stale step): an input of the step changed after it ran. Empty when the
        step is current, or did not run. The step compares the hashes that it recorded with the hashes now. An output
        from before the steps recorded hashes falls back to what was recorded then: file times for MAP and REPORT."""
        if not self.ran(step):
            return []
        name, why = step.upper(), []
        now = input_hashes(self.ws, step)
        raw = input_hashes(self.ws, step, raw=True)   # a record from before content_hash has the hash of the bytes
        for recorded, outputs in self._records(step):
            if recorded is None:
                why += self._stale_before_hashes(step, outputs)
                continue
            changed = [n for n in dict.fromkeys([*now, *recorded]) if recorded.get(n) not in (now.get(n), raw.get(n))]
            if changed:
                why.append(f"{', '.join(changed)} changed after {name}")
        if step == "plan" and self.plan_validation.get("valid") is False:
            why.append("PLAN is not valid: see plan.validation.json")
        if step == "map":
            why += self.map_stale
        return list(dict.fromkeys(why))

    def _records(self, step: str) -> list[tuple[dict | None, tuple[str, ...]]]:
        """The inputs that a step recorded, with the outputs that they are for. None: the output recorded no hashes."""
        def files(value) -> dict | None:
            return ((value or {}).get("inputs") or {}).get("files")
        if step == "map":
            return [(files(self.target_topology), STEP_OUTPUTS["map"])]
        if step == "plan":
            return [(files(self.plan), ("plan.json",))]
        if step == "critic":
            return [(files(self.read("CRITIC.json")), ("CRITIC.json",))]
        outs = self.read(REPORT_RECORD).get("outputs") or {}
        return [((outs.get(o) or {}).get("files"), (o,)) for o in STEP_OUTPUTS["report"]]

    def _stale_before_hashes(self, step: str, outputs: tuple[str, ...]) -> list[str]:
        """The stale rule for an output from before the steps recorded the hash of each input."""
        name, target = step.upper(), _target_file(self.ws)
        if step == "plan":
            inp, why = self.plan.get("inputs") or {}, []
            if target.exists() and inp.get("target_sha256") != sha16(target.read_bytes()):
                why.append(f"{target.name} changed after PLAN")
            if self.run_record and inp.get("assess_finished_at") != self.run_record.get("finished_at"):
                why.append("ASSESS ran again after PLAN")
            return why
        if step == "critic":
            inp = self.read("CRITIC.json").get("inputs") or {}
            plan, why = self.ws.file("plan.json"), []
            if inp.get("plan_sha") != (sha16(plan.read_bytes()) if plan.exists() else ""):
                why.append("plan.json changed after CRITIC")
            if inp.get("target_sha") != (sha16(target.read_bytes()) if target.exists() else ""):
                why.append(f"{target.name} changed after CRITIC")
            return why
        oldest = min(self.ws.file(o).stat().st_mtime for o in outputs)
        paths = [target if n == TARGET else self.ws.file(n) for n in STEP_INPUTS[step]]
        changed = [p.name for p in paths if p.exists() and p.stat().st_mtime > oldest + SLACK]
        return [f"{', '.join(changed)} changed after {name} (file times: this {name} recorded no hashes)"] if changed else []

    @property
    def plan_stale(self) -> list[str]:
        """Why PLAN is stale. Empty when PLAN is current, or did not run."""
        return self.stale("plan") if self.plan else []

    @property
    def map_stale(self) -> list[str]:
        """Why the lineage view of MAP cannot be read: a view from an older MAP has no layer or no group on a node.
        Empty when the view is current, or when MAP did not run. stale("map") includes it."""
        if any(not n.get("layer") or not n.get("group") for n in self.lineage["nodes"]):
            return ["topology.current.json is from an older MAP: run MAP again"]
        return []

    @property
    def problems(self) -> list[str]:
        """Why the run is not valid. An empty list means that the run is valid."""
        out = []
        if not self.ws.file("run.json").exists():
            self._miss("run.json")
            out.append("missing: run.json")
        elif not self.run_record.get("ok"):
            out.append("ASSESS failed: see run.json")
        for name, v in (("claims.validation.json", "claims_validation"), ("plan.validation.json", "plan_validation")):
            if not self.ws.file(name).exists():
                self._miss(name)
                out.append(f"missing: {name}")
            elif not getattr(self, v).get("valid"):
                out.append(f"{name}: not valid")
        if not self.ws.file("topology.target.json").exists():
            self._miss("topology.target.json")
            out.append("missing: topology.target.json")
        elif self.target_topology.get("errors"):
            out.append(f"topology.target.json: {len(self.target_topology['errors'])} target errors")
        if not self.ws.file("coverage.json").exists():
            self._miss("coverage.json")
            out.append("missing: coverage.json")
        else:
            n = (self.coverage.get("summary") or {}).get("unaccounted")
            if n is None:
                out.append("coverage.json: no count of unaccounted evidence records")
            elif n:
                out.append(f"coverage.json: {n} evidence records unaccounted")
        return out

    @property
    def valid(self) -> bool:
        return not self.problems

    @property
    def first_blocked(self) -> Blocked | None:
        """The lowest phase with a blocked item, with the decisions of that phase. None if no item is blocked."""
        decisions = self.plan.get("decisions") or []
        if not decisions:
            return None
        ph = min(d["phase"] for d in decisions)
        these = sorted((d for d in decisions if d["phase"] == ph), key=lambda d: d["item"])
        title = these[0].get("phase_title") or next((p.get("title") for p in self.plan.get("phases", []) if p.get("phase") == ph), None)
        return Blocked(ph, title, these)
