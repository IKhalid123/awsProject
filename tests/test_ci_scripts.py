import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import plan_summary  # noqa: E402
import run_pipeline  # noqa: E402


def rc(address, *actions):
    return {"address": address, "change": {"actions": list(actions)}}


def test_plan_counts_match_terraform_semantics():
    plan = {"resource_changes": [
        rc("a.new", "create"),
        rc("b.edit", "update"),
        rc("c.replace", "delete", "create"),
        rc("d.gone", "delete"),
        rc("e.same", "no-op"),
    ]}
    s = plan_summary.summarise(plan)
    assert (s["add"], s["change"], s["destroy"]) == (2, 1, 2)
    assert s["destroyed"] == ["c.replace", "d.gone"]


def test_summary_text_lists_destroys():
    text = plan_summary.format_summary({"add": 14, "change": 0, "destroy": 1, "destroyed": ["x.y"]})
    assert text.startswith("Plan: 14 to add, 0 to change, 1 to destroy")
    assert "  - x.y" in text


def test_summary_without_destroys_is_one_line():
    text = plan_summary.format_summary({"add": 1, "change": 0, "destroy": 0, "destroyed": []})
    assert "\n" not in text


class FakeSfn:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.calls = 0

    def describe_execution(self, executionArn):
        self.calls += 1
        return {"status": self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]}


def test_wait_returns_when_execution_finishes():
    client = FakeSfn(["RUNNING", "RUNNING", "SUCCEEDED"])
    desc = run_pipeline.wait_for_execution(client, "arn", sleep=lambda s: None)
    assert desc["status"] == "SUCCEEDED" and client.calls == 3


def test_wait_reports_failure():
    desc = run_pipeline.wait_for_execution(FakeSfn(["RUNNING", "FAILED"]), "arn", sleep=lambda s: None)
    assert desc["status"] == "FAILED"


def test_wait_times_out():
    t = {"now": 0.0}

    def sleep(s):
        t["now"] += s

    with pytest.raises(TimeoutError):
        run_pipeline.wait_for_execution(FakeSfn(["RUNNING"]), "arn", timeout=30, poll=10,
                                        sleep=sleep, clock=lambda: t["now"])


def test_destroys_mode_prints_only_the_count(monkeypatch, capsys):
    import io
    import json
    plan = {"resource_changes": [rc("a", "delete", "create"), rc("b", "create"), rc("c", "delete")]}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(plan)))
    monkeypatch.setattr(sys, "argv", ["plan_summary.py", "--destroys"])
    plan_summary.main()
    assert capsys.readouterr().out.strip() == "2"


def test_destroys_mode_prints_zero_for_a_safe_plan(monkeypatch, capsys):
    import io
    import json
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"resource_changes": [rc("a", "create"), rc("b", "update")]})))
    monkeypatch.setattr(sys, "argv", ["plan_summary.py", "--destroys"])
    plan_summary.main()
    assert capsys.readouterr().out.strip() == "0"
