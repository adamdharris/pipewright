"""frontier.py must scope the questions and leave out parked items; decision_reviews.py must keep the log."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import pytest  # noqa: E402
from decision_reviews import add, load  # noqa: E402
from frontier import frontier, main as frontier_main  # noqa: E402
from runfolder import make_run_folder, toy_artefacts  # noqa: E402
from pipewright.run import Run  # noqa: E402


@pytest.fixture
def reviews(tmp_path):
    return Run(make_run_folder(tmp_path))


def item(i, phase, readiness, blockers, status="proposed"):
    return {"id": i, "phase": phase, "readiness": readiness, "blockers": blockers, "target": f"target {i}", "target_status": status,
            "source": ["P1"], "current": [], "downstream": [], "findings": []}


AGREE = {"kind": "agreement", "text": "not agreed"}
PLAN = {"items": [item("T-A-1", 1, "blocked", [{"kind": "decision", "text": "choose"}], "open"),
                  item("T-A-2", 1, "blocked", [{"kind": "conflict", "text": "sources differ"}, AGREE]),
                  item("T-A-3", 1, "needs agreement", [AGREE]), item("T-A-4", 1, "needs agreement", [AGREE]),
                  item("T-A-5", 1, "needs agreement", [AGREE]),
                  item("T-B-1", 2, "blocked", [{"kind": "unknown", "text": "who loads", "claim": "U-1"}, {"kind": "decision", "text": "pick"}], "open"),
                  item("T-C-1", 3, "ready", [], "decided")]}


def test_default_scope_is_the_lowest_blocked_phase_in_rounds_of_four():
    f = frontier(PLAN, {}, {})
    assert f["scope"] == "phase 1" and f["counts"] == {"fact": 0, "decision": 2, "agreement": 3} and f["rounds"] == 2
    assert [x["item"] for x in f["entries"] if x["round"] == 1] == ["T-A-1", "T-A-2", "T-A-3", "T-A-4"]


def test_a_conflict_gives_one_question_and_a_fact_comes_first():
    f = frontier(PLAN, {}, {}, items=["T-A-2", "T-B-1"])
    assert [(x["item"], x["kind"]) for x in f["entries"]] == [("T-A-2", "decision"), ("T-B-1", "fact"), ("T-B-1", "decision")]
    assert "round" not in f["entries"][1]


def test_parked_items_leave_the_frontier_and_come_back_with_discuss(reviews):
    add(reviews, "T-A-1", "discuss", question="choose?", note="needs the DBA")
    log = load(reviews)
    assert "T-A-1" not in [x["item"] for x in frontier(PLAN, {}, log)["entries"]]
    assert [x["item"] for x in frontier(PLAN, {}, log, parked_only=True)["entries"]] == ["T-A-1"]
    assert [x["item"] for x in frontier(PLAN, {}, log, items=["T-A-1"])["entries"]] == ["T-A-1"]
    assert "needs the DBA" in reviews.read_text("DECISION_REVIEWS.md")


def test_all_scope_skips_ready_items_and_a_decided_verdict_needs_a_record(reviews):
    assert "T-C-1" not in [x["item"] for x in frontier(PLAN, {}, {}, everything=True)["entries"]]
    try:
        add(reviews, "T-A-1", "decided", question="choose?")
        raise AssertionError("a decided verdict without a record must fail")
    except SystemExit:
        pass
    add(reviews, "T-A-1", "discuss", question="choose?")
    add(reviews, "T-A-1", "decided", question="choose?", record="decisions/D-001.md")
    e = reviews.read("DECISION_REVIEWS.json")["reviews"]["T-A-1"]
    assert e["verdict"] == "decided" and e["history"][0]["verdict"] == "discuss"


def test_a_skipped_item_comes_back_first_and_a_parked_item_does_not(reviews):
    add(reviews, "T-A-5", "skip", question="agree?")
    add(reviews, "T-A-1", "discuss", question="choose?")
    f = frontier(PLAN, {}, load(reviews))
    asks = [x["item"] for x in f["entries"] if x["kind"] == "agreement"]
    assert asks[0] == "T-A-5" and f["skipped"] == ["T-A-5"] and "T-A-1" not in [x["item"] for x in f["entries"]]
    assert "Skipped: asked again next time" in reviews.read_text("DECISION_REVIEWS.md")


def test_answered_items_leave_the_frontier_and_come_back_with_confirm(reviews):
    add(reviews, "T-A-3", "proposed", question="agree?", answer="yes", record="decisions/D-001.md")
    log = load(reviews)
    assert "T-A-3" not in [x["item"] for x in frontier(PLAN, {}, log)["entries"]]
    assert [x["item"] for x in frontier(PLAN, {}, log, confirm_only=True)["entries"]] == ["T-A-3"]


def test_a_phase_stays_in_scope_while_it_has_open_proposals(reviews):
    for i in ("T-A-1", "T-A-2"):
        add(reviews, i, "proposed", question="?", answer="yes", record="decisions/D-001.md")
    f = frontier(PLAN, {}, load(reviews))
    assert f["scope"] == "phase 1" and {x["item"] for x in f["entries"]} == {"T-A-3", "T-A-4", "T-A-5"}


def test_frontier_gives_kept_and_split_critic_findings_in_item_scope():
    """frontier.py gives a kept finding and a split finding as questions in the scope of their items."""
    kept_blocker = {"kind": "critic", "finding": "CF-kept-111111", "severity": "high",
                    "text": "unrouted landing files", "change": "add a raw table",
                    "recommendation": "add a raw table"}
    plan_with_critic = {
        "items": [
            item("T-A-1", 1, "blocked", [kept_blocker], "decided"),
            item("T-B-1", 2, "ready", [], "decided"),
        ],
        "critic_to_decide": [
            {"id": "CF-split-222222", "status": "split", "severity": "high",
             "items": ["T-B-1"], "what": "drift check missing", "change": "add drift test"}
        ],
        "phases": [{"phase": 1, "title": "Raw"}, {"phase": 2, "title": "Transform"}]
    }

    # Default scope is phase 1: shows the kept finding on T-A-1, but not the phase 2 item T-B-1
    f_p1 = frontier(plan_with_critic, {}, {})
    assert f_p1["scope"] == "phase 1 (Raw)"
    assert len(f_p1["entries"]) == 1
    e1 = f_p1["entries"][0]
    assert e1["item"] == "T-A-1" and e1["kind"] == "decision" and e1["blocker"] == "critic"
    assert e1["finding"] == "CF-kept-111111" and e1["text"] == "unrouted landing files"
    assert e1["recommendation"] == "add a raw table"

    # Scoped to phase 2: shows the split finding question on T-B-1
    f_p2 = frontier(plan_with_critic, {}, {}, phase=2)
    assert f_p2["scope"] == "phase 2 (Transform)"
    assert len(f_p2["entries"]) == 1
    e2 = f_p2["entries"][0]
    assert e2["item"] == "T-B-1" and e2["kind"] == "decision" and e2["blocker"] == "critic"
    assert e2["finding"] == "CF-split-222222"
    assert e2["text"] == "Keep or drop finding CF-split-222222?"

    # Scoped to items=["T-B-1"]: shows the split finding question
    f_item = frontier(plan_with_critic, {}, {}, items=["T-B-1"])
    assert len(f_item["entries"]) == 1
    assert f_item["entries"][0]["item"] == "T-B-1"

    # Scoped to all: shows both entries
    f_all = frontier(plan_with_critic, {}, {}, everything=True)
    assert len(f_all["entries"]) == 2
    assert [x["item"] for x in f_all["entries"]] == ["T-A-1", "T-B-1"]


def test_decided_item_with_kept_critic_blocker_gives_only_critic_question(reviews):
    """Critic questions on answered items are lost, or old questions come back."""
    add(reviews, "T-A-1", "decided", question="choose?", record="decisions/D-001.md")
    log = load(reviews)
    kept_blocker = {"kind": "critic", "finding": "CF-kept-111111", "severity": "high",
                    "text": "unrouted landing files", "change": "add a raw table",
                    "recommendation": "add a raw table"}
    plan = {
        "items": [
            item("T-A-1", 1, "blocked", [{"kind": "decision", "text": "choose"}, kept_blocker], "decided"),
        ],
        "phases": [{"phase": 1, "title": "Raw"}]
    }
    f = frontier(plan, {}, log)
    assert len(f["entries"]) == 1
    e = f["entries"][0]
    assert e["item"] == "T-A-1"
    assert e["kind"] == "decision"
    assert e["blocker"] == "critic"
    assert e["finding"] == "CF-kept-111111"
    assert e["text"] == "unrouted landing files"


def test_decided_item_with_split_critic_finding_gives_keep_or_drop_question(reviews):
    """A split finding on an answered item never reaches grill-me."""
    add(reviews, "T-A-1", "decided", question="choose?", record="decisions/D-001.md")
    log = load(reviews)
    plan = {
        "items": [
            item("T-A-1", 1, "ready", [], "decided"),
        ],
        "critic_to_decide": [
            {"id": "CF-split-222222", "status": "split", "severity": "high",
             "items": ["T-A-1"], "what": "drift check missing", "change": "add drift test"}
        ],
        "phases": [{"phase": 1, "title": "Raw"}]
    }
    f = frontier(plan, {}, log)
    assert len(f["entries"]) == 1
    e = f["entries"][0]
    assert e["item"] == "T-A-1"
    assert e["kind"] == "decision"
    assert e["blocker"] == "critic"
    assert e["finding"] == "CF-split-222222"
    assert e["text"] == "Keep or drop finding CF-split-222222?"


def test_open_item_with_fact_review_gives_decision_question_and_closed_item_gives_nothing(reviews):
    """A fact hides an open decision, or a closed item comes back."""
    add(reviews, "T-B-1", "fact", question="who loads?", answer="loader role", record="decisions/D-001.md")
    add(reviews, "T-C-1", "fact", question="who uses?", answer="consumers", record="decisions/D-001.md")
    log = load(reviews)
    f_open = frontier(PLAN, {}, log, phase=2)
    assert len(f_open["entries"]) == 1
    e = f_open["entries"][0]
    assert e["item"] == "T-B-1"
    assert e["kind"] == "decision"
    assert e["blocker"] == "decision"
    assert e["text"] == "pick"

    f_closed = frontier(PLAN, {}, log, phase=3)
    assert len(f_closed["entries"]) == 0


def test_parked_item_with_kept_critic_blocker_stays_out_of_default_scope_and_stays_in_discuss(reviews):
    """Parked items come back without a request."""
    add(reviews, "T-A-1", "discuss", question="choose?", note="needs DBA")
    log = load(reviews)
    kept_blocker = {"kind": "critic", "finding": "CF-kept-111111", "severity": "high",
                    "text": "unrouted landing files", "change": "add a raw table",
                    "recommendation": "add a raw table"}
    plan = {
        "items": [
            item("T-A-1", 1, "blocked", [kept_blocker], "open"),
            item("T-A-2", 1, "blocked", [{"kind": "decision", "text": "choose"}], "open"),
        ],
        "phases": [{"phase": 1, "title": "Raw"}]
    }
    f_default = frontier(plan, {}, log)
    assert "T-A-1" not in [x["item"] for x in f_default["entries"]]
    assert [x["item"] for x in f_default["entries"]] == ["T-A-2"]

    f_discuss = frontier(plan, {}, log, parked_only=True)
    assert [x["item"] for x in f_discuss["entries"]] == ["T-A-1"]
    assert f_discuss["entries"][0]["finding"] == "CF-kept-111111"


def test_frontier_stops_on_target_duplicate_key(tmp_path):
    """Grill-me asks wrong questions."""
    a = toy_artefacts()
    a["SCOPE.yml"] = "system: toy\nrepositories: []\n"
    a["TARGET.yml"] = "items:\n  - id: T-1\n    id: T-2\n"
    make_run_folder(tmp_path, a)
    with pytest.raises(SystemExit) as exc:
        frontier_main(["toy", "--workspace", str(tmp_path)])
    assert "duplicate key 'id'" in str(exc.value)
