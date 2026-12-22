import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import overnight_check as oc  # noqa: E402
from verify_deployment import FAIL, OK, WARN, Names  # noqa: E402

N = Names("predictive-maintenance", "bucket", "eu-west-2", "123456789012")


class NotFound(Exception):
    pass


NotFound.__name__ = "EntityNotFoundException"


def test_disabled_schedule_is_fine_and_enabled_is_flagged():
    for state, expected in (("DISABLED", OK), ("ENABLED", WARN)):
        events = SimpleNamespace(describe_rule=lambda Name, s=state: {"State": s})
        assert oc.check_schedule(SimpleNamespace(events=events), N)[0].status == expected


def test_running_executions_are_flagged_and_stopped_only_when_asked():
    stopped = []
    sfn = SimpleNamespace(
        list_state_machines=lambda: {"stateMachines": [{"name": N.state_machine, "stateMachineArn": "arn:sm"}]},
        list_executions=lambda **k: {"executions": [{"executionArn": "arn:e1"}]},
        stop_execution=lambda **k: stopped.append(k["executionArn"]))
    assert oc.check_step_functions(SimpleNamespace(sfn=sfn), N, stop=False)[0].status == WARN
    assert stopped == []
    assert oc.check_step_functions(SimpleNamespace(sfn=sfn), N, stop=True)[0].detail.endswith("stopped")
    assert stopped == ["arn:e1"]


def test_a_missing_state_machine_counts_as_idle():
    sfn = SimpleNamespace(list_state_machines=lambda: {"stateMachines": []})
    assert oc.check_step_functions(SimpleNamespace(sfn=sfn), N)[0].status == OK


def make_glue(job_state, crawler_state, stopped):
    def runs(JobName, MaxResults):
        return {"JobRuns": [{"Id": "jr_1", "JobRunState": job_state}]}
    return SimpleNamespace(
        get_job_runs=runs,
        get_crawler=lambda Name: {"Crawler": {"State": crawler_state}},
        batch_stop_job_run=lambda **k: stopped.append(("job", k["JobName"])),
        stop_crawler=lambda **k: stopped.append(("crawler", k["Name"])))


def test_idle_glue_is_ok():
    results = oc.check_glue(SimpleNamespace(glue=make_glue("SUCCEEDED", "READY", [])), N)
    assert {r.status for r in results} == {OK}


def test_busy_glue_is_flagged_and_stopped_with_stop():
    stopped = []
    results = oc.check_glue(SimpleNamespace(glue=make_glue("RUNNING", "RUNNING", stopped)), N, stop=True)
    assert {r.status for r in results} == {WARN}
    assert {k for k, _ in stopped} == {"job", "crawler"} and len(stopped) == 4


def test_jobs_that_are_not_deployed_are_not_an_error():
    def get_job_runs(**k):
        raise NotFound("Job not found")
    glue = SimpleNamespace(get_job_runs=get_job_runs, get_crawler=lambda Name: (_ for _ in ()).throw(NotFound("x")))
    assert {r.status for r in oc.check_glue(SimpleNamespace(glue=glue), N)} == {OK}


def test_running_athena_queries_are_flagged():
    athena = SimpleNamespace(
        list_query_executions=lambda **k: {"QueryExecutionIds": ["q1", "q2"]},
        batch_get_query_execution=lambda **k: {"QueryExecutions": [
            {"QueryExecutionId": "q1", "Status": {"State": "RUNNING"}},
            {"QueryExecutionId": "q2", "Status": {"State": "SUCCEEDED"}}]},
        stop_query_execution=lambda **k: None)
    assert oc.check_athena(SimpleNamespace(athena=athena), N)[0].status == WARN


def test_a_check_that_cannot_run_is_reported_not_crashed():
    def boom(c, n, stop=False):
        raise PermissionError("denied")
    results = oc.run_checks(None, N, checks=[boom])
    assert results[0].status == FAIL and "PermissionError" in results[0].detail
