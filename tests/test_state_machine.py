"""Structural checks on the three Step Functions definitions (no AWS needed)."""
import json
import re
from pathlib import Path

import pytest

DEFINITIONS = Path(__file__).resolve().parents[1] / "modules" / "step-functions" / "definitions"
NAMES = ["stream", "batch", "gold", "gold_redshift"]
FILLED = {"pipeline_label": "X", "silver_job": "job-a", "gold_job": "job-g", "crawler_name": "my-crawler",
          "extractor_function": "extractor", "gold_state_machine_arn": "arn:aws:states:eu-west-2:1:stateMachine:gold",
          "topic_arn": "arn:aws:sns:eu-west-2:1:topic", "region": "eu-west-2", "gold_database": "db_gold",
          "redshift_workgroup": "wg", "redshift_database": "pm", "redshift_secret_arn": "arn:secret",
          "redshift_role_arn": "arn:role", "redshift_sqls_json": json.dumps(["SELECT 1"])}


def load(name):
    text = (DEFINITIONS / f"{name}.asl.json").read_text()
    for k, v in FILLED.items():
        text = text.replace("${" + k + "}", v)
    assert "${" not in text, f"{name}: unfilled template variable"
    return json.loads(text)


@pytest.fixture(params=NAMES)
def machine(request):
    return load(request.param)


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


def test_failure_path_ends_in_a_failed_execution(machine):
    assert machine["States"]["NotifyFailure"]["Next"] == "PipelineFailed"
    assert machine["States"]["PipelineFailed"]["Type"] == "Fail"


def test_every_template_variable_is_supplied_by_the_root_module():
    """A variable used in a definition but missing from main.tf would fail at plan time."""
    main = (Path(__file__).resolve().parents[1] / "main.tf").read_text()
    supplied = {}
    for name in ("stream_pipeline", "batch_pipeline", "gold_pipeline"):
        block = re.search(r'module "%s" \{(.*?)\n\}\n' % name, main, re.S).group(1)
        body = re.search(r"definition_vars = \{(.*?)\n  \}", block, re.S).group(1)
        supplied[name] = set(re.findall(r"^\s*(\w+)\s*=", body, re.M))
    uses = {"stream_pipeline": ["stream"], "batch_pipeline": ["batch"], "gold_pipeline": ["gold", "gold_redshift"]}
    for module_name, files in uses.items():
        for f in files:
            needed = set(re.findall(r"\$\{(\w+)\}", (DEFINITIONS / f"{f}.asl.json").read_text()))
            assert needed <= supplied[module_name], f"{f}: missing {sorted(needed - supplied[module_name])}"


# ── Stream and batch pipelines ──
@pytest.mark.parametrize("name,first,job_step", [("stream", "StreamToSilver", "StreamToSilver"),
                                                 ("batch", "ExtractFromApi", "BatchToSilver")])
def test_silver_job_runs_and_waits_for_the_job(name, first, job_step):
    m = load(name)
    assert m["StartAt"] == first
    step = m["States"][job_step]
    assert step["Resource"].endswith("glue:startJobRun.sync")
    assert step["Parameters"]["JobName"] == "job-a"
    assert step["Next"] == "StartSilverCrawler"


def test_batch_extracts_from_the_api_before_the_silver_job():
    states = load("batch")["States"]
    assert states["ExtractFromApi"]["Resource"].endswith("lambda:invoke")
    assert states["ExtractFromApi"]["Parameters"]["FunctionName"] == "extractor"
    assert states["ExtractFromApi"]["Next"] == "BatchToSilver"
    assert any("Lambda.ServiceException" in r["ErrorEquals"] for r in states["ExtractFromApi"]["Retry"])


@pytest.mark.parametrize("name", ["stream", "batch"])
def test_crawler_polling_loop_exists(name):
    s = load(name)["States"]
    assert s["IsCrawlerFinished"]["Default"] == "WaitForCrawler"
    assert s["WaitForCrawler"]["Next"] == "GetCrawlerState"


@pytest.mark.parametrize("name", ["stream", "batch"])
def test_gold_starts_after_the_crawler_unless_the_caller_says_not_to(name):
    s = load(name)["States"]
    assert s["DidCrawlSucceed"]["Default"] == "ShouldRunGold"
    choice = s["ShouldRunGold"]
    assert choice["Default"] == "StartGold"
    assert choice["Choices"][0]["Next"] == "Done"
    assert {"Variable": "$.trigger_gold", "BooleanEquals": False} in choice["Choices"][0]["And"]
    start = s["StartGold"]
    assert start["Resource"].endswith("states:startExecution")          # asynchronous: the pipelines stay separate
    assert not start["Resource"].endswith(".sync")
    assert start["Parameters"]["StateMachineArn"].endswith("stateMachine:gold")


@pytest.mark.parametrize("name", ["stream", "batch"])
def test_stream_and_batch_only_email_on_failure(name):
    s = load(name)["States"]
    assert "NotifySuccess" not in s


# ── Gold pipeline ──
def test_gold_runs_the_job_then_reports_success():
    s = load("gold")["States"]
    assert load("gold")["StartAt"] == "SilverToGold"
    assert s["SilverToGold"]["Resource"].endswith("glue:startJobRun.sync")
    assert s["SilverToGold"]["Parameters"]["JobName"] == "job-g"
    assert s["SilverToGold"]["Next"] == "NotifySuccess"
    assert s["NotifySuccess"]["End"] is True


def test_gold_retries_when_two_pipelines_start_it_together():
    retry = load("gold")["States"]["SilverToGold"]["Retry"][0]
    assert "Glue.ConcurrentRunsExceededException" in retry["ErrorEquals"]


def test_redshift_gold_loads_the_warehouse_before_reporting_success():
    m = load("gold_redshift")
    s = m["States"]
    assert s["SilverToGold"]["Next"] == "LoadRedshiftSchema"
    assert s["LoadRedshiftSchema"]["Parameters"]["Sql"].startswith("CREATE EXTERNAL SCHEMA IF NOT EXISTS gold_lake")
    assert s["LoadRedshiftTables"]["Resource"].endswith("redshiftdata:batchExecuteStatement")
    assert s["LoadRedshiftTables"]["Parameters"]["Sqls"] == ["SELECT 1"]
    assert s["CheckLoad"]["Choices"][0]["Next"] == "NotifySuccess"
    assert s["RedshiftFailed"]["Next"] == "NotifyFailure"
    for poll in ("Schema", "Load"):                                     # both statements are polled to completion
        assert s[f"Check{poll}"]["Default"] == f"Wait{poll}"
