"""Tests for the Critic finding lifecycle, through the interface of pipewright.critic_findings."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import critic  # noqa: E402
from pipewright import critic_findings as cf  # noqa: E402
from pipewright.core import Workspace  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "critic"
DAY = "2026-10-30"


def probe(lens="cut-over", item="T-1", severity="high", what="gap"):
    return {"lens": lens, "probe": f"P-{lens}", "items": [item], "severity": severity, "what": what, "change": "fix it"}


def one(findings):
    assert len(findings) == 1
    return findings[0]


@pytest.mark.parametrize("verdict, readiness, status, tracked_by", [
    ({"real": True}, None, "kept", None),
    ({"real": False, "tracked_by": "T-9"}, None, "tracked", "T-9"),
    ({"real": False, "tracked_by": "T-1"}, {"T-1": "ready"}, "split", None),
    ({"real": False, "tracked_by": "T-1"}, {"T-1": "blocked"}, "tracked", "T-1"),
    ({"real": False}, None, "split", None),
    ({"real": None}, None, "unverified", None),
])
def test_a_refuter_verdict_sets_the_status_of_a_high_finding(verdict, readiness, status, tracked_by):
    """Catch when a refuter outcome does not give the status of the outcomes table."""
    fs = cf.refresh([], [probe()], None)
    f = one(cf.judge(fs, [dict(verdict, id=fs[0]["id"], reason="r")], readiness, None))
    assert f["status"] == status
    assert f.get("tracked_by") == tracked_by


def test_a_high_finding_with_no_verdict_is_unverified_and_keeps_its_severity():
    """Catch when a candidate with no verdict is not unverified."""
    f = one(cf.judge(cf.refresh([], [probe()], None), [], None, None))
    assert (f["status"], f["severity"], f["refuter"]["real"]) == ("unverified", "high", None)


def test_the_refuter_does_not_judge_medium_or_low_findings():
    """Catch when a verdict on a medium finding is accepted."""
    fs = cf.refresh([], [probe(severity="medium")], None)
    with pytest.raises(cf.LifecycleError, match="medium or low"):
        cf.judge(fs, [{"id": fs[0]["id"], "real": True}], None, None)
    assert one(cf.judge(fs, [], None, None))["status"] == "candidate"


def test_a_human_decision_survives_a_refresh_and_a_later_refuter_round():
    """Catch when a probe refresh or a refuter round overwrites the decision of a person."""
    fs = cf.refresh([], [probe()], None)
    fs = cf.decide(fs, fs[0]["id"], "drop", "Ana", DAY, note="out of scope")
    fs = cf.refresh(fs, [probe()], None)
    fs = cf.judge(fs, [{"id": fs[0]["id"], "real": True}], None, None)
    f = one(fs)
    assert f["status"] == "dropped" and f["decision"]["by"] == "Ana" and f["refuter"] is None


def test_a_target_link_wins_over_a_human_decision_on_the_next_refresh():
    """Catch when a TARGET critic link does not make a decided finding tracked."""
    fs = cf.refresh([], [probe()], None)
    fs = cf.decide(fs, fs[0]["id"], "keep", "Ana", DAY)
    target = {"items": [{"id": "T-7", "critic": [fs[0]["id"]]}]}
    f = one(cf.refresh(fs, [probe()], target))
    assert (f["status"], f["tracked_by"], f["decision"]["verdict"]) == ("tracked", "T-7", "keep")


def test_a_finding_that_the_probes_no_longer_give_stays():
    """Catch when a refresh deletes a finding with a verdict."""
    fs = cf.judge(cf.refresh([], [probe()], None), [], None, None)
    assert one(cf.refresh(fs, [], None))["status"] == "unverified"


def test_the_first_finder_finding_with_an_id_wins():
    """Catch when a finder finding replaces a known finding."""
    fs = cf.add([], [probe(what="first")], None)
    fs = cf.add(fs, [dict(probe(what="second"), severity="blocker")], None)
    assert (one(fs)["what"], one(fs)["status"]) == ("first", "candidate")


def test_the_lifecycle_does_not_change_its_input():
    """Catch when a transition changes the findings that the caller passed."""
    fs = cf.refresh([], [probe()], None)
    snap = json.dumps(fs, sort_keys=True)
    cf.judge(fs, [{"id": fs[0]["id"], "real": True}], None, None)
    cf.decide(fs, fs[0]["id"], "park", "Ana", DAY)
    cf.refresh(fs, [], {"items": [{"id": "T-2", "critic": [fs[0]["id"]]}]})
    assert json.dumps(fs, sort_keys=True) == snap


@pytest.mark.parametrize("args, message", [
    (("maybe", "Ana"), "verdict must be"),
    (("keep", ""), "--by is required"),
    (("tracked", "Ana"), "--item is required"),
])
def test_a_bad_decision_is_rejected(args, message):
    """Catch when an invalid human decision is recorded."""
    fs = cf.refresh([], [probe()], None)
    with pytest.raises(cf.LifecycleError, match=message):
        cf.decide(fs, fs[0]["id"], args[0], args[1], DAY)


@pytest.mark.parametrize("severity, hard", [("blocker", True), ("high", True), ("medium", False)])
def test_a_kept_finding_is_a_critic_blocker_of_its_items(severity, hard):
    """Catch when PLAN gets the wrong blocker for a kept finding."""
    fs = cf.decide(cf.refresh([], [probe(severity=severity)], None), cf.finding_id(probe()), "keep", "Ana", DAY)
    [b] = cf.blockers(fs, {"id": "T-1"})
    assert (b["kind"], b["finding"], b["severity"], cf.is_hard(b)) == ("critic", fs[0]["id"], severity, hard)


def test_no_critic_blocker_for_low_unkept_other_or_listed_findings():
    """Catch when a finding that does not block an item gives it a critic blocker."""
    low = cf.decide(cf.refresh([], [probe(severity="low")], None), cf.finding_id(probe()), "keep", "Ana", DAY)
    assert cf.blockers(low, {"id": "T-1"}) == []
    split = cf.judge(cf.refresh([], [probe()], None), [{"id": cf.finding_id(probe()), "real": False}], None, None)
    assert cf.blockers(split, {"id": "T-1"}) == []
    kept = cf.decide(cf.refresh([], [probe()], None), cf.finding_id(probe()), "keep", "Ana", DAY)
    assert cf.blockers(kept, {"id": "T-2"}) == []
    assert cf.blockers(kept, {"id": "T-1", "critic": [kept[0]["id"]]}) == []


def test_split_and_unverified_findings_are_for_a_person_to_decide():
    """Catch when PLAN does not list the findings that a person must decide."""
    fs = cf.refresh([], [probe(lens="a"), probe(lens="b"), probe(lens="c")], None)
    ids = [f["id"] for f in fs]
    fs = cf.judge(fs, [{"id": ids[0], "real": False}, {"id": ids[1], "real": True}], None, None)
    assert sorted(d["status"] for d in cf.to_decide(fs)) == ["split", "unverified"]


def test_a_decision_through_the_commands_survives_pack_and_a_refuter_round(tmp_path, capsys, monkeypatch):
    """Catch when the commands pack, record and decide disagree on who wins."""
    routes = json.loads((FIXTURES / "routes.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(critic, "_load_routes", lambda ws, scope: (routes, []))
    ws = Workspace(tmp_path, "critic")
    shutil.copytree(FIXTURES, ws.dir, dirs_exist_ok=True)
    args = ["critic", "--workspace", str(tmp_path)]
    fid = "CF-orchestration-3cb9e1"

    def finding():
        return next(f for f in json.loads((ws.path("CRITIC.json")).read_text(encoding="utf-8"))["findings"] if f["id"] == fid)

    critic.main(["pack", *args])
    critic.main(["decide", "critic", fid, "--verdict", "keep", "--by", "Ana", "--workspace", str(tmp_path)])
    critic.main(["pack", *args])
    vf = tmp_path / "v.json"
    vf.write_text(json.dumps([{"id": fid, "real": False, "reason": "no"}]), encoding="utf-8")
    critic.main(["record", *args, "--verdicts", str(vf)])
    assert (finding()["status"], finding()["refuter"]) == ("kept", None)

    target = yaml.safe_load((ws.dir / "TARGET.yml").read_text(encoding="utf-8"))
    item = target["items"][0]
    item["critic"] = [fid]
    (ws.dir / "TARGET.yml").write_text(yaml.safe_dump(target), encoding="utf-8")
    critic.main(["pack", *args])
    capsys.readouterr()
    assert (finding()["status"], finding()["tracked_by"], finding()["decision"]["by"]) == ("tracked", item["id"], "Ana")
