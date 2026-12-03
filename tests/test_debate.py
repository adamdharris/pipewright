"""The debate must cite only what exists, break a tie by the rules, never decide alone, and leave the decision to the
pull request approval. Each test names the failure that it catches."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import debate as D  # noqa: E402
import render_pr as RP  # noqa: E402
import sync_policy as SP  # noqa: E402
from check_repo import check as check_repo  # noqa: E402
from pipewright import autonomy as A  # noqa: E402
from pipewright import policy as P  # noqa: E402
from pipewright.core import Workspace  # noqa: E402
from pipewright.run import Run  # noqa: E402

AREAS = {"access", "consumers", "content", "controls", "environments", "governance", "landing", "load", "orchestration",
         "ownership", "raw_storage", "retire", "serve", "transform", "ci"}

PAPER = """# Pipeline paper

## Proposed conventions

1. One source model for each raw table. No `SELECT *`.
2. Use the schemas **SRC**, **STG**, INT and DW.

## Decision 3: name of the clean, typed layer

Keep **3A, `STG`**, after a clean-up. `PREP` is the fallback.

```
## not a heading
```
"""

POLICY = {
    "tp.yml": {"source": "TP", "kind": "team_paper", "doc": "docs-repo:paper.md", "status": "draft",
               "rules": [{"id": "TP-C1", "anchor": "proposed-conventions", "text": "SRC models.", "areas": ["transform"]},
                         {"id": "TP-C2", "anchor": "proposed-conventions", "text": "Layer names.", "areas": ["transform"], "defers_to": "LP"}]},
    "lp.yml": {"source": "LP", "kind": "team_paper", "doc": "docs-repo:paper.md", "status": "draft",
               "rules": [{"id": "LP-D3", "anchor": "decision-3-name-of-the-clean-typed-layer", "text": "STG.", "areas": ["transform"]}]},
    "prac.yml": {"source": "PRAC", "kind": "practice", "doc": "docs-repo:wow.md", "status": "draft",
                "rules": [{"id": "PRAC-2", "anchor": "layers", "text": "RAW, PREP, PROD.", "areas": ["transform"]}]},
}

TARGET = """system: toy
sources:
  TP: {doc: "docs-repo:paper.md", status: draft}
  PF: {doc: "analysis/toy/PREFLIGHT.md", status: answers}
items:
  - id: T-TRN-2
    area: transform
    target: "Layer schemas SRC, PREP, INT and DW."
    status: proposed
    question: "STG or PREP?"
    source: ["TP#decision-3-name-of-the-clean-typed-layer"]
  - id: T-RET-1
    area: retire
    target: "Not stated."
    status: open
    source: ["PF#4"]
"""


def item(iid, area_kind="agreement", current=0, text="proposed in a source document"):
    return {"id": iid, "target": "t", "target_status": "proposed", "source": ["TP#decision-3-name-of-the-clean-typed-layer"],
            "readiness": "needs agreement", "gap": "change", "phase": 3, "current": [{"id": f"o{n}"} for n in range(current)],
            "downstream": [], "findings": [], "blockers": [{"kind": area_kind, "text": text}]}


@pytest.fixture
def run(tmp_path, monkeypatch):
    """A run folder with a target, a plan, a decision record, a source paper and a toy policy."""
    docs = tmp_path / "roots" / "docs-repo"
    docs.mkdir(parents=True)
    (docs / "paper.md").write_text(PAPER, encoding="utf-8")
    (docs / "wow.md").write_text("# WoW\n\n## Layers\n\nRAW, PREP and PROD.\n", encoding="utf-8")
    pol = tmp_path / "policy"
    pol.mkdir()
    for name, data in POLICY.items():
        (pol / name).write_text(yaml.safe_dump(data), encoding="utf-8")
    shutil.copy(ROOT / "policy" / "autonomy.yml", pol / "autonomy.yml")
    monkeypatch.setattr(P, "POLICY_DIR", pol)
    ws = Workspace(tmp_path / "ws", "toy")
    ws.dir.mkdir(parents=True)
    scope = {"system": "toy", "ticket": "ABC-1", "search_roots": [str(tmp_path / "roots")], "repositories": [], "databases": [],
             "deciders": [{"role": "data engineering lead", "github": ["@org/de-leads"], "areas": ["transform"]}]}
    (ws.dir / "SCOPE.yml").write_text(yaml.safe_dump(scope), encoding="utf-8")
    (ws.dir / "TARGET.yml").write_text(TARGET, encoding="utf-8")
    (ws.dir / "decisions").mkdir()
    (ws.dir / "decisions" / "D-001-old.md").write_text("# D-001: Old\n\n| Item | Value |\n|---|---|\n| Plan items | T-TRN-2 |\n\nWe keep RAW.\n", encoding="utf-8")
    plan = {"items": [item("T-TRN-2"), {**item("T-RET-1", "decision", current=28, text="Who decides?"), "readiness": "blocked"}],
            "phases": [{"phase": 3, "title": "Transform"}]}
    (ws.path("plan.json")).write_text(json.dumps(plan), encoding="utf-8")
    (ws.path("claims.json")).write_text(json.dumps({"claims": [{"id": "F-stale-raw"}]}), encoding="utf-8")
    return ws


def case(side, option, points, **kw):
    return {"item": "T-TRN-2", "side": side, "option": option, "points": points, **kw}


STG = "Use STG and stage/"
PREP = "Use PREP and staging/"


def checked_cases(c):
    a = D.cite(c, case("A", STG, [{"text": "LP says STG.", "cites": [{"ref": "LP-D3"}]},
                                  {"text": "Layer names defer to LP.", "cites": [{"ref": "TP-C2"}]}], reversal_cost="low", changes=1))
    b = D.cite(c, case("B", PREP, [{"text": "GitLab says PREP.", "cites": [{"ref": "PRAC-2"}]}], reversal_cost="high", changes=4))
    return a, b


# ------------------------------------------------------------------ policy


def test_slug_matches_github_anchors_so_that_target_sources_resolve():
    assert P.slug("Decision 3: name of the clean, typed layer") == "decision-3-name-of-the-clean-typed-layer"
    assert P.slug("2. Three data layers: RAW, PREP, PROD") == "2-three-data-layers-raw-prep-prod"
    assert P.slug("Layer names: keep the team names and take the guide rules") == "layer-names-keep-the-team-names-and-take-the-guide-rules"


def test_sections_ignore_headings_in_code_and_end_at_the_next_heading():
    s = P.sections(PAPER)
    assert "not-a-heading" not in s
    assert "PREP" not in s["proposed-conventions"]
    assert "fallback" in s["decision-3-name-of-the-clean-typed-layer"]


def test_quote_match_ignores_markdown_marks_so_that_a_true_quote_is_not_rejected():
    assert P.norm("keep 3A, STG, after a clean-up") in P.norm("Keep **3A, `STG`**, after a clean-up.")


def test_real_policy_loads_with_unique_ids_known_areas_and_a_place_to_check():
    pol = P.load(ROOT / "policy")
    assert set(pol.sources) == {"V"} and pol.sources["V"]["kind"] == "vendor"   # an organisation's sources come from a pack
    assert len(pol.rules) >= 10
    for rid, r in pol.rules.items():
        assert set(r.get("areas") or []) <= AREAS, f"{rid} has an area that TARGET.yml does not use"
        assert r.get("anchor") or r.get("url"), f"{rid} has no anchor and no URL"
        assert r["status"] in ("draft", "agreed", "superseded")


def test_a_duplicate_rule_id_stops_the_load(tmp_path):
    (tmp_path / "a.yml").write_text(yaml.safe_dump({"source": "TP", "kind": "team_paper", "rules": [{"id": "TP-R1"}]}), encoding="utf-8")
    (tmp_path / "b.yml").write_text(yaml.safe_dump({"source": "TP", "kind": "team_paper", "rules": [{"id": "TP-R1"}]}), encoding="utf-8")
    with pytest.raises(SystemExit):
        P.load(tmp_path)


def test_scope_can_make_autonomy_stricter_but_not_weaker():
    pol = P.load(ROOT / "policy")
    scope = {"autonomy": {"max_items": 99, "min_confidence": 0.1, "escalate": {"areas": ["transform"], "max_current_objects": 50}}}
    m = P.merged_autonomy(pol, scope)
    assert m["max_items"] == pol.autonomy["max_items"]
    assert m["min_confidence"] == pol.autonomy["min_confidence"]
    assert "transform" in m["escalate"]["areas"] and "retire" in m["escalate"]["areas"]
    assert m["escalate"]["max_current_objects"] == pol.autonomy["escalate"]["max_current_objects"]


# ------------------------------------------------------------------ sync_policy


def test_a_changed_paper_section_makes_the_items_that_cite_it_stale(run):
    pol = P.load()
    scope = run.scope()
    lock = {"rules": {k: v for k, v in SP.current(pol, scope, run.root).items() if "hash" in v}}
    paper = Path(scope["search_roots"][0]) / "docs-repo" / "paper.md"
    paper.write_text(PAPER.replace("Keep **3A, `STG`**", "Keep **3C, `PREP`**"), encoding="utf-8")
    diff = SP.compare(SP.current(pol, scope, run.root), lock)
    assert diff["changed"] == ["LP-D3"]
    assert SP.affected(pol, SP.target_of(run), diff["changed"], Run(run).judged_debates()) == {"T-TRN-2": ["LP-D3"]}


def test_a_moved_anchor_is_reported_as_missing_not_ignored(run):
    paper = Path(run.scope()["search_roots"][0]) / "docs-repo" / "paper.md"
    paper.write_text(PAPER.replace("## Proposed conventions", "## Conventions"), encoding="utf-8")
    diff = SP.compare(SP.current(P.load(), run.scope(), run.root), {"rules": {}})
    assert set(diff["missing"]) == {"TP-C1", "TP-C2"}


# ------------------------------------------------------------------ autonomy


def entry(iid, kind="agreement", text="", scope="0 current objects, 0 downstream", target="t"):
    return {"item": iid, "kind": kind, "text": text, "scope": scope, "target": target}


@pytest.mark.parametrize("e,t,action", [
    (entry("T-A-1", "fact", "Which column is the load time?"), {"area": "controls"}, A.CLOSE),
    (entry("T-A-2", "fact", "Who calls LEGISLATION_ASK?"), {"area": "consumers"}, A.ESCALATE),
    (entry("T-A-3"), {"area": "transform"}, A.PROPOSE),
    (entry("T-A-4", "decision"), {"area": "retire"}, A.ESCALATE),
    (entry("T-A-5", "decision", target="Drop the old tables."), {"area": "transform"}, A.ESCALATE),
    (entry("T-A-6", scope="28 current objects, 0 downstream"), {"area": "transform"}, A.ESCALATE),
    (entry("T-A-7", "decision", "Owner: the fetch owner agrees the path."), {"area": "load"}, A.ESCALATE),
])
def test_autonomy_closes_facts_proposes_conventions_and_escalates_the_rest(e, t, action):
    au = P.load(ROOT / "policy").autonomy
    assert A.classify(e, t, au)["action"] == action


def test_an_item_that_scope_escalates_never_goes_to_the_agent():
    au = P.merged_autonomy(P.load(ROOT / "policy"), {"autonomy": {"escalate": {"items": ["T-A-3"]}}})
    assert A.classify(entry("T-A-3"), {"area": "transform"}, au)["action"] == A.ESCALATE


def test_deciders_name_the_reviewer_by_item_then_area_then_default():
    scope = {"deciders": [{"role": "lead", "items": ["T-X-1"]}, {"role": "platform", "areas": ["access"]}, {"role": "team"}]}
    au = {"default_decider": "nobody"}
    assert A.decider("T-X-1", "access", scope, au)["role"] == "lead"
    assert A.decider("T-X-2", "access", scope, au)["role"] == "platform"
    assert A.decider("T-X-3", "load", scope, au)["role"] == "team"
    assert A.decider("T-X-3", "load", {}, au)["role"] == "nobody"


# ------------------------------------------------------------------ brief and cite


def test_brief_gives_rules_records_action_and_decider_for_each_item(run):
    c = D.Ctx(run)
    from frontier import frontier
    fr = frontier(json.loads((run.path("plan.json")).read_text()), c.target, {}, everything=True)
    briefs = {b["item"]: b for b in D.brief(c, fr["entries"], "S-001")}
    b = briefs["T-TRN-2"]
    assert b["action"] == A.PROPOSE and b["decider"]["role"] == "data engineering lead"
    assert [r["id"] for r in b["rules"]][:1] == ["LP-D3"]          # the cited rule first
    assert [d["id"] for d in b["decisions"]] == ["D-001"]
    assert briefs["T-RET-1"]["action"] == A.ESCALATE


def test_confirm_briefs_the_items_that_a_person_answered_as_proposed_and_only_with_the_flag(run):
    reviews = {"reviews": {"T-TRN-2": {"verdict": "proposed", "answer": "Keep PREP", "by": "dave"}}}
    (run.path("DECISION_REVIEWS.json")).write_text(json.dumps(reviews), encoding="utf-8")
    args = ["brief", "toy", "--workspace", str(run.root), "--session", "S-001", "--item", "T-TRN-2"]
    D.main(args)
    assert not (run.dir / "debates" / "S-001" / "briefs" / "T-TRN-2.json").exists()   # an answered item is not open
    D.main(["brief", "toy", "--workspace", str(run.root), "--session", "S-001", "--confirm"])
    assert (run.dir / "debates" / "S-001" / "briefs" / "T-TRN-2.json").exists()


def test_cite_removes_an_invented_quote_an_unknown_reference_and_a_missing_record(run):
    c = D.Ctx(run)
    out = D.cite(c, case("A", STG, [
        {"text": "true", "cites": [{"ref": "TP#decision-3-name-of-the-clean-typed-layer", "quote": "keep 3A, STG, after a clean-up"}]},
        {"text": "invented quote", "cites": [{"ref": "LP-D3", "quote": "the team agreed PREP"}]},
        {"text": "unknown", "cites": [{"ref": "Z-99"}]},
        {"text": "no record", "cites": [{"ref": "D-077"}]},
        {"text": "no anchor", "cites": [{"ref": "TP#nothing-here"}]},
        {"text": "claim", "cites": [{"ref": "F-stale-raw"}]}]))
    assert [p["text"] for p in out["points"]] == ["true", "claim"]
    assert len(out["removed"]) == 4


def test_a_quote_of_the_rule_text_itself_is_a_valid_citation_of_the_rule(run):
    c = D.Ctx(run)
    ok = D.check_cite(c, {"ref": "TP-C1", "quote": "SRC models."})
    in_paper = D.check_cite(c, {"ref": "TP-C1", "quote": "One source model for each raw table"})
    wrong = D.check_cite(c, {"ref": "TP-C1", "quote": "the team agreed PREP"})
    assert ok["valid"] and in_paper["valid"] and not wrong["valid"]


def test_a_rule_that_another_cited_rule_defers_to_ranks_above_a_draft_rule(run):
    c = D.Ctx(run)
    a, b = checked_cases(c)
    assert a["strength"]["best_rank"] == 3 and b["strength"]["best_rank"] == 5


# ------------------------------------------------------------------ judge


def brief_of(c, action=A.PROPOSE):
    return {"item": "T-TRN-2", "session": "S-001", "kind": "agreement", "area": "transform", "question": "STG or PREP?",
            "target": "t", "action": action, "reasons": ["r"], "decider": {"role": "lead", "github": []}}


def test_two_agreeing_confident_judges_decide(run):
    c = D.Ctx(run)
    a, b = checked_cases(c)
    d = D.judge(c, brief_of(c), [b, a], [{"winner": PREP, "confidence": 0.9}, {"winner": PREP, "confidence": 0.8}])
    assert d["verdict"]["winner"] == PREP and d["verdict"]["rule"] == "both judges agree" and d["action"] == A.PROPOSE


def test_split_judges_fall_to_the_stronger_source(run):
    c = D.Ctx(run)
    a, b = checked_cases(c)
    d = D.judge(c, brief_of(c), [a, b], [{"winner": STG, "confidence": 0.9}, {"winner": PREP, "confidence": 0.9}])
    assert d["verdict"]["winner"] == STG and d["verdict"]["rule"] == "tie rule: stronger source"
    assert d["verdict"]["dissent"]["option"] == PREP


def test_a_low_confidence_agreement_still_uses_the_tie_rule(run):
    c = D.Ctx(run)
    a, b = checked_cases(c)
    d = D.judge(c, brief_of(c), [a, b], [{"winner": PREP, "confidence": 0.9}, {"winner": PREP, "confidence": 0.4}])
    assert d["verdict"]["winner"] == STG


def test_equal_sources_fall_to_the_cheaper_reversal_then_no_verdict_escalates(run):
    c = D.Ctx(run)
    a = D.cite(c, case("A", STG, [{"text": "x", "cites": [{"ref": "TP-C1"}]}], reversal_cost="high"))
    b = D.cite(c, case("B", PREP, [{"text": "y", "cites": [{"ref": "LP-D3"}]}], reversal_cost="low"))
    assert D.judge(c, brief_of(c), [a, b], [])["verdict"]["winner"] == PREP
    a2, b2 = {**a, "reversal_cost": "low"}, {**b, "reversal_cost": "low"}
    d = D.judge(c, brief_of(c), [a2, b2], [])
    assert d["verdict"]["winner"] is None and d["action"] == A.ESCALATE


def test_an_escalated_item_stays_with_a_person_whatever_the_verdict(run):
    c = D.Ctx(run)
    a, b = checked_cases(c)
    d = D.judge(c, brief_of(c, A.ESCALATE), [a, b], [{"winner": STG, "confidence": 1}, {"winner": STG, "confidence": 1}])
    assert d["action"] == A.ESCALATE and d["recommendation"] == STG


def test_a_case_without_a_valid_citation_cannot_win(run):
    c = D.Ctx(run)
    a = D.cite(c, case("A", STG, [{"text": "x", "cites": [{"ref": "nothing"}]}]))
    b = D.cite(c, case("B", PREP, [{"text": "y", "cites": [{"ref": "nothing"}]}]))
    assert D.judge(c, brief_of(c), [a, b], [{"winner": STG, "confidence": 1}] * 2)["action"] == A.ESCALATE


# ------------------------------------------------------------------ record, ratify, commands


def judged(run, action=A.PROPOSE, item_id="T-TRN-2"):
    c = D.Ctx(run)
    a, b = checked_cases(c)
    d = D.judge(c, {**brief_of(c, action), "item": item_id}, [a, b], [{"winner": STG, "confidence": 0.9}] * 2)
    c.run.write(run.dir / "debates" / "S-001" / f"{item_id}.json", d)
    return c


def test_record_writes_a_proposed_record_never_a_decided_one(run):
    c = judged(run)
    entries = D.record(c, "S-001")
    assert entries[0]["verdict"] == "proposed"
    rec = (run.dir / entries[0]["record"]).read_text(encoding="utf-8")
    assert rec.startswith("# D-002:") and "Status: proposed to lead" in rec and "## Dissent" in rec
    r = json.loads((run.path("DECISION_REVIEWS.json")).read_text())["reviews"]["T-TRN-2"]
    assert r["verdict"] == "proposed" and r["by"] == "agent:debate S-001"
    assert "status: proposed" in (run.dir / "TARGET.yml").read_text()
    assert json.loads((run.dir / "debates" / "S-001" / "round.json").read_text())[0]["item"] == "T-TRN-2"
    assert (run.path("policy.lock.json")).exists()


def test_record_twice_does_not_write_a_second_record(run):
    c = judged(run)
    D.record(c, "S-001")
    assert D.record(D.Ctx(run), "S-001") == []
    assert len(list((run.dir / "decisions").glob("D-*.md"))) == 2


def test_ratify_edits_only_the_scope_selected_target_and_refreshes_the_run(run):
    rn = Run(run)
    original = rn.read_text("TARGET.yml")
    rn.write_text("proposal.yml", original)
    rn.write_text("SCOPE.yml", rn.read_text("SCOPE.yml") + "\ntarget: {file: proposal.yml}\n")
    c = judged(run)
    assert c.run.target["items"][0]["id"]
    D.record(c, "S-001")
    assert D.ratify(c, "S-001", "23", "Alex") == ["T-TRN-2"]
    assert c.run.read_text("TARGET.yml") == original
    item = next(i for i in c.run.target["items"] if i["id"] == "T-TRN-2")
    assert item["status"] == "decided" and item["record"].startswith("decisions/D-002")
    assert c.run.read("DECISION_REVIEWS.json")["reviews"]["T-TRN-2"]["verdict"] == "decided"


def test_debate_rejects_duplicate_keys_in_the_scope_selected_target(run):
    rn = Run(run)
    rn.write_text("SCOPE.yml", rn.read_text("SCOPE.yml") + "\ntarget: {file: proposal.yml}\n")
    rn.write_text("proposal.yml", "items: []\nitems: []\n")
    with pytest.raises(SystemExit, match="duplicate key"):
        D.Ctx(run)


def test_an_escalated_item_is_parked_as_discuss_with_the_role(run):
    c = judged(run, A.ESCALATE)
    e = D.record(c, "S-001")[0]
    assert e["verdict"] == "discuss" and "Escalated to lead" in e["note"] and not list((run.dir / "decisions").glob("D-002*"))


def test_record_and_the_pr_body_read_only_judged_items_when_cases_share_the_folder(run):
    c = judged(run)
    sd = run.dir / "debates" / "S-001"
    for name in ("T-TRN-2-a.json", "T-TRN-2-a.checked.json", "T-TRN-2-j1.json", "T-TRN-2-judge1-input.json"):
        (sd / name).write_text('{"item": "T-TRN-2", "points": []}', encoding="utf-8")
    assert list(Run(run).judged_debates("S-001")) == ["debates/S-001/T-TRN-2.json"]
    assert list(Run(run).judged_debates()) == ["debates/S-001/T-TRN-2.json"]
    assert [e["item"] for e in D.record(c, "S-001", shadow=True)] == ["T-TRN-2"]
    assert RP.main(["toy", "--workspace", str(run.root), "--session", "S-001"]) == 0


def test_a_changed_rule_marks_an_item_stale_through_the_rules_its_debate_cited(run):
    judged(run)
    hit = SP.affected(P.load(), {"items": []}, ["LP-D3"], Run(run).judged_debates())
    assert hit == {"T-TRN-2": ["LP-D3"]}


def test_files_of_the_debate_next_to_the_judged_item_do_not_break_record_or_shadow(run):
    c = judged(run)
    sd = run.dir / "debates" / "S-001"
    for name in ("T-TRN-2-a.json", "T-TRN-2-a.checked.json", "T-TRN-2-j1.json", "T-TRN-2-judge1-input.json"):
        (sd / name).write_text(json.dumps({"item": "T-TRN-2", "side": "A"}), encoding="utf-8")
    D.record(c, "S-001", shadow=True)
    assert D.shadow(c)["rows"][0]["item"] == "T-TRN-2"
    assert [e["item"] for e in D.record(c, "S-001")] == ["T-TRN-2"]


def test_shadow_mode_records_nothing(run):
    c = judged(run)
    D.record(c, "S-001", shadow=True)
    assert not (run.path("DECISION_REVIEWS.json")).exists() and not list((run.dir / "decisions").glob("D-002*"))


def test_ratify_decides_the_proposals_and_keeps_the_other_target_lines(run):
    c = judged(run)
    D.record(c, "S-001")
    before = (run.dir / "TARGET.yml").read_text()
    assert D.ratify(D.Ctx(run), "S-001", "42", "alice") == ["T-TRN-2"]
    after = (run.dir / "TARGET.yml").read_text()
    t = {i["id"]: i for i in yaml.safe_load(after)["items"]}
    assert t["T-TRN-2"]["status"] == "decided" and t["T-TRN-2"]["record"].startswith("decisions/D-002-")
    assert t["T-RET-1"] == {i["id"]: i for i in yaml.safe_load(before)["items"]}["T-RET-1"]
    r = json.loads((run.path("DECISION_REVIEWS.json")).read_text())["reviews"]["T-TRN-2"]
    assert r["verdict"] == "decided" and r["by"] == "alice" and "#42" in r["note"]
    assert "Approved by alice in pull request #42" in (run.dir / r["record"]).read_text()
    assert D.ratify(D.Ctx(run), "S-001", "42", "alice") == []


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def test_reject_restores_the_target_item_from_the_base_and_parks_it(run):
    git(run.root, "init", "-q", "-b", "main")
    git(run.root, "config", "user.email", "t@example.com")
    git(run.root, "config", "user.name", "t")
    git(run.root, "add", "-A")
    git(run.root, "commit", "-q", "-m", "base")
    base = git(run.root, "rev-parse", "HEAD")
    c = judged(run)
    D.record(c, "S-001")
    tf = run.dir / "TARGET.yml"
    tf.write_text(tf.read_text().replace("Layer schemas SRC, PREP, INT and DW.", "STG."), encoding="utf-8")
    msg = D.command(D.Ctx(run), "S-001", "/pipewright reject T-TRN-2 the platform team must agree it", "bob", base)
    assert "rejected" in msg
    assert "Layer schemas SRC, PREP, INT and DW." in tf.read_text()
    assert not list((run.dir / "decisions").glob("D-002*"))
    assert json.loads((run.path("DECISION_REVIEWS.json")).read_text())["reviews"]["T-TRN-2"]["verdict"] == "discuss"


def test_redo_records_the_constraint_and_the_next_brief_carries_it(run):
    c = judged(run)
    D.record(c, "S-001")
    D.command(D.Ctx(run), "S-001", "/pipewright redo T-TRN-2 keep the folder name stage/", "bob")
    assert not (run.dir / "debates" / "S-001" / "T-TRN-2.json").exists()
    from frontier import frontier
    c = D.Ctx(run)
    reviews = json.loads((run.path("DECISION_REVIEWS.json")).read_text())
    fr = frontier(json.loads((run.path("plan.json")).read_text()), c.target, reviews, everything=True)
    b = next(x for x in D.brief(c, fr["entries"], "S-001") if x["item"] == "T-TRN-2")
    assert b["constraints"][0]["text"] == "keep the folder name stage/"


def test_decide_by_a_reviewer_writes_a_decided_record_in_the_reviewer_name(run):
    c = judged(run)
    D.record(c, "S-001")
    msg = D.command(D.Ctx(run), "S-001", "/pipewright decide T-TRN-2 Use STG, and keep PREP as a view", "carol")
    assert "decided by carol" in msg
    t = {i["id"]: i for i in yaml.safe_load((run.dir / "TARGET.yml").read_text())["items"]}
    assert t["T-TRN-2"]["status"] == "decided"
    assert "| Decided by | carol" in (run.dir / t["T-TRN-2"]["record"]).read_text()


def test_a_command_without_text_or_for_an_unknown_item_changes_nothing(run):
    judged(run)
    assert "needs" in D.command(D.Ctx(run), "S-001", "/pipewright reject T-TRN-2", "bob")
    assert "not in debate" in D.command(D.Ctx(run), "S-001", "/pipewright reject T-ZZZ-9 x", "bob")
    assert "Not a command" in D.command(D.Ctx(run), "S-001", "please merge", "bob")


# ------------------------------------------------------------------ pull request body, shadow, status


def test_pr_body_shows_answers_dissent_people_items_commands_and_the_changed_readiness(run):
    judged(run)
    judged(run, A.ESCALATE, "T-RET-1")
    debates = [json.loads(f.read_text()) for f in sorted((run.dir / "debates" / "S-001").glob("T-*.json"))]
    after = json.loads((run.path("plan.json")).read_text())
    before = json.loads(json.dumps(after))
    after["items"][0]["readiness"] = "ready"
    title, body = RP.render(run, run.scope(), "S-001", debates, RP.unblocked(before, after), "abc")
    assert title == "ABC-1 pipewright debate S-001: 1 proposals, 0 facts, 1 for a person"
    assert "## Debate S-001" in body and "### Dissent" in body and "### Needs a person" in body
    assert "| T-TRN-2 | needs agreement | ready |" in body and "/pipewright reject" in body


def test_shadow_flags_a_different_human_answer_and_advises_escalation_over_the_threshold(run):
    judged(run)
    reviews = {"reviews": {"T-TRN-2": {"verdict": "decided", "answer": "Keep PREP for every domain", "by": "dave"}}}
    (run.path("DECISION_REVIEWS.json")).write_text(json.dumps(reviews), encoding="utf-8")
    s = D.shadow(D.Ctx(run))
    assert s["rows"][0]["result"] == "differs: check"
    assert s["by_area"]["transform"]["rate"] == 1.0 and s["by_area"]["transform"]["advice"] == "keep"   # 1 of 10 needed


def test_status_notes_a_policy_change_after_the_debate(run):
    import status
    pol = P.load()
    D.write_json(run.path("policy.lock.json"), {"locked_at": "2026-10-29", "rules": {k: v for k, v in SP.current(pol, run.scope(), run.root).items() if "hash" in v}})
    assert status.policy_notes(run, run.scope()) == []
    paper = Path(run.scope()["search_roots"][0]) / "docs-repo" / "paper.md"
    paper.write_text(PAPER.replace("PREP` is the fallback", "PREP` is out"), encoding="utf-8")
    notes = status.policy_notes(run, run.scope())
    assert len(notes) == 1 and "LP-D3" in notes[0] and "T-TRN-2" in notes[0]


def test_the_target_repo_templates_pass_the_repository_checks(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(ROOT / "assets" / "target-repo" / ".github", repo / ".github")
    shutil.copy(ROOT / "assets" / "target-repo" / "CODEOWNERS.example", repo / ".github" / "CODEOWNERS")
    res = {r["check"]: r["status"] for r in check_repo(repo)}
    for chk in ("codeowners-present", "pr-template-has-test-plan", "ci-builds-modified-and-dependants"):
        assert res[chk] == "pass", chk
