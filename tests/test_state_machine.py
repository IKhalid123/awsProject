"""Structural checks on the Step Functions definition (no AWS needed)."""
import json
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / "modules" / "step-functions" / "definition.asl.json"
VARS = {"${bronze_to_silver_job}": "job-a", "${silver_to_gold_job}": "job-b", "${crawler_name}": "my-crawler",
        "${topic_arn}": "arn:aws:sns:eu-west-2:1:topic"}


@pytest.fixture(scope="module")
def machine():
    text = PATH.read_text()
    for k, v in VARS.items():
        text = text.replace(k, v)
    assert "${" not in text, "unfilled template variable"
    return json.loads(text)


def targets(state):
    out = []
    if "Next" in state:
        out.append(state["Next"])
    out += [c["Next"] for c in state.get("Choices", [])]
    if "Default" in state:
        out.append(state["Default"])
    out += [c["Next"] for c in state.get("Catch", [])]
    return out


def test_all_transitions_point_at_real_states(machine):
    states = machine["States"]
    assert machine["StartAt"] in states
    for name, state in states.items():
        for t in targets(state):
            assert t in states, f"{name} -> {t}"


def test_every_state_is_reachable(machine):
    states, seen, todo = machine["States"], set(), [machine["StartAt"]]
    while todo:
        cur = todo.pop()
        if cur not in seen:
            seen.add(cur)
            todo += targets(states[cur])
    assert seen == set(states)


def test_every_path_ends(machine):
    for name, state in machine["States"].items():
        if state["Type"] in ("Task", "Pass", "Wait"):
            assert "Next" in state or state.get("End"), name
        if state["Type"] == "Choice":
            assert "Default" in state, name


def test_every_task_that_can_fail_reports_failure(machine):
    for name, state in machine["States"].items():
        if state["Type"] == "Task" and name not in ("NotifySuccess", "NotifyFailure"):
            assert any(c["Next"] == "NotifyFailure" for c in state["Catch"]), name


def test_both_job_steps_wait_for_their_job(machine):
    for step, job in (("BronzeToSilver", "job-a"), ("SilverToGold", "job-b")):
        assert machine["States"][step]["Resource"].endswith("glue:startJobRun.sync")
        assert machine["States"][step]["Parameters"]["JobName"] == job


def test_layers_run_in_medallion_order(machine):
    s = machine["States"]
    assert machine["StartAt"] == "BronzeToSilver"
    assert s["BronzeToSilver"]["Next"] == "StartSilverCrawler"
    assert s["DidCrawlSucceed"]["Default"] == "SilverToGold"
    assert s["SilverToGold"]["Next"] == "NotifySuccess"


def test_failure_path_ends_in_a_failed_execution(machine):
    assert machine["States"]["NotifyFailure"]["Next"] == "PipelineFailed"
    assert machine["States"]["PipelineFailed"]["Type"] == "Fail"


def test_crawler_polling_loop_exists(machine):
    assert machine["States"]["IsCrawlerFinished"]["Default"] == "WaitForCrawler"
    assert machine["States"]["WaitForCrawler"]["Next"] == "GetCrawlerState"
