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


def test_disabled_schedules_are_fine_and_an_enabled_one_is_flagged():
    for state, expected in (("DISABLED", OK), ("ENABLED", WARN)):
        events = SimpleNamespace(describe_rule=lambda Name, s=state: {"State": s})
        results = oc.check_schedule(SimpleNamespace(events=events), N)
        assert len(results) == 2 and {r.status for r in results} == {expected}      # stream and batch


def test_only_the_enabled_schedule_is_flagged():
    events = SimpleNamespace(describe_rule=lambda Name: {"State": "ENABLED" if "stream" in Name else "DISABLED"})
    results = oc.check_schedule(SimpleNamespace(events=events), N)
    assert [r.status for r in results] == [WARN, OK]


def test_running_executions_are_flagged_and_stopped_only_when_asked():
    stopped = []
    machines = [{"name": name, "stateMachineArn": f"arn:{label}"} for label, name in N.state_machines.items()]
    sfn = SimpleNamespace(
        list_state_machines=lambda: {"stateMachines": machines},
        list_executions=lambda stateMachineArn, **k: {"executions": [{"executionArn": f"{stateMachineArn}:e1"}]},
        stop_execution=lambda **k: stopped.append(k["executionArn"]))
    results = oc.check_step_functions(SimpleNamespace(sfn=sfn), N, stop=False)
    assert len(results) == 3 and {r.status for r in results} == {WARN}
    assert stopped == []
    assert all(r.detail.endswith("stopped") for r in oc.check_step_functions(SimpleNamespace(sfn=sfn), N, stop=True))
    assert stopped == ["arn:stream:e1", "arn:batch:e1", "arn:gold:e1"]


def test_a_missing_state_machine_counts_as_idle():
    sfn = SimpleNamespace(list_state_machines=lambda: {"stateMachines": []})
    assert {r.status for r in oc.check_step_functions(SimpleNamespace(sfn=sfn), N)} == {OK}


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
    assert {k for k, _ in stopped} == {"job", "crawler"} and len(stopped) == 6   # 3 jobs and 3 crawlers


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
