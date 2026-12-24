#!/usr/bin/env python3
"""Is anything running, or scheduled to run, that would carry on overnight?

Checks the two EventBridge schedules (stream and batch), the three Step Functions executions, Glue job runs and
crawlers, and Athena queries. Prints OK when idle and WARN for anything active.
Exits 0 only if everything is idle.

With --stop it also stops running Step Functions executions, Glue job runs, crawlers
and Athena queries. It never changes the schedule: that is controlled by Terraform
(`stream_schedule_enabled` and `batch_schedule_enabled`), and changing it by hand would put it out of step with the code.

This does not stop things that live elsewhere: the Jenkins job, a replay running in a
terminal, or QuickSight (see the reminders it prints).

Usage:
    python scripts/overnight_check.py --bucket <bucket> --profile <sso_profile> [--stop]
"""
from __future__ import annotations

import argparse
import sys
from types import SimpleNamespace

from verify_deployment import FAIL, OK, WARN, Names, Result, render

BUSY_JOB = {"STARTING", "RUNNING", "STOPPING", "WAITING"}
BUSY_CRAWLER = {"RUNNING", "STOPPING"}
BUSY_QUERY = {"QUEUED", "RUNNING"}

REMINDERS = """
Not checked here:
  - Jenkins: builds start on new commits. To pause, open the job and choose Disable Project
    (or stop the Jenkins container).
  - A replay running in a terminal: Ctrl+C.
  - QuickSight: check it has no scheduled SPICE refresh (Datasets > the dataset > Refresh), and remember
    the subscription itself bills until it is cancelled.
  - Redshift Serverless (if enabled): it pauses itself when idle, but to remove it completely set
    enable_redshift = false and apply."""


def check_schedule(c, n, stop=False):
    out = []
    for rule in n.schedules:
        try:
            state = c.events.describe_rule(Name=rule)["State"]
        except Exception as err:
            if type(err).__name__ == "ResourceNotFoundException":
                out.append(Result("Schedules", rule, OK, "not deployed"))
                continue
            raise
        if state == "DISABLED":
            out.append(Result("Schedules", rule, OK, "DISABLED"))
        else:
            out.append(Result("Schedules", rule, WARN,
                              "ENABLED: set stream_schedule_enabled / batch_schedule_enabled = false and apply"))
    return out


def check_step_functions(c, n, stop=False):
    found = {m["name"]: m["stateMachineArn"] for m in c.sfn.list_state_machines()["stateMachines"]}
    out = []
    for label, name in n.state_machines.items():
        if name not in found:
            out.append(Result("Step Functions", f"{label} pipeline executions", OK, "state machine not deployed"))
            continue
        running = c.sfn.list_executions(stateMachineArn=found[name], statusFilter="RUNNING")["executions"]
        if stop:
            for e in running:
                c.sfn.stop_execution(executionArn=e["executionArn"], cause="Stopped by overnight_check")
        out.append(Result("Step Functions", f"{label} pipeline executions running", WARN if running else OK,
                          (f"{len(running)} running" + (", stopped" if stop else "")) if running else "none"))
    return out


def check_glue(c, n, stop=False):
    out = []
    for job in (n.stream_job, n.batch_job, n.gold_job):
        try:
            runs = c.glue.get_job_runs(JobName=job, MaxResults=5)["JobRuns"]
        except Exception as err:
            if type(err).__name__ == "EntityNotFoundException":
                out.append(Result("Glue", f"job {job}", OK, "not deployed"))
                continue
            raise
        busy = [r for r in runs if r["JobRunState"] in BUSY_JOB]
        if busy and stop:
            c.glue.batch_stop_job_run(JobName=job, JobRunIds=[r["Id"] for r in busy])
        out.append(Result("Glue", f"job {job}", WARN if busy else OK,
                          (f"{len(busy)} running" + (", stopped" if stop else "")) if busy else "idle"))
    for crawler in [n.bronze_crawler, *n.silver_crawlers]:
        try:
            state = c.glue.get_crawler(Name=crawler)["Crawler"]["State"]
        except Exception as err:
            if type(err).__name__ == "EntityNotFoundException":
                out.append(Result("Glue", f"crawler {crawler}", OK, "not deployed"))
                continue
            raise
        if state in BUSY_CRAWLER and stop:
            c.glue.stop_crawler(Name=crawler)
        out.append(Result("Glue", f"crawler {crawler}", WARN if state in BUSY_CRAWLER else OK, state))
    return out


def check_athena(c, n, stop=False):
    ids = c.athena.list_query_executions(WorkGroup=n.workgroup, MaxResults=20)["QueryExecutionIds"]
    if not ids:
        return [Result("Athena", "queries running", OK, "none")]
    runs = c.athena.batch_get_query_execution(QueryExecutionIds=ids)["QueryExecutions"]
    busy = [q for q in runs if q["Status"]["State"] in BUSY_QUERY]
    if stop:
        for q in busy:
            c.athena.stop_query_execution(QueryExecutionId=q["QueryExecutionId"])
    return [Result("Athena", "queries running", WARN if busy else OK,
                   (f"{len(busy)} running" + (", stopped" if stop else "")) if busy else "none")]


CHECKS = [check_schedule, check_step_functions, check_glue, check_athena]


def run_checks(clients, names, stop=False, checks=CHECKS) -> list:
    results = []
    for check in checks:
        try:
            results += check(clients, names, stop)
        except Exception as err:
            results.append(Result(check.__name__.replace("check_", "").replace("_", " "), "could not check",
                                  FAIL, f"{type(err).__name__}: {str(err)[:140]}"))
    return results


def main() -> None:
    import boto3
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--project", default="predictive-maintenance")
    ap.add_argument("--region", default="eu-west-2")
    ap.add_argument("--profile")
    ap.add_argument("--stop", action="store_true", help="stop anything that is running")
    args = ap.parse_args()
    s = boto3.Session(profile_name=args.profile, region_name=args.region)
    clients = SimpleNamespace(events=s.client("events"), sfn=s.client("stepfunctions"),
                              glue=s.client("glue"), athena=s.client("athena"))
    names = Names(args.project, args.bucket, args.region, s.client("sts").get_caller_identity()["Account"])
    results = run_checks(clients, names, args.stop)
    print(render(results))
    print(REMINDERS)
    sys.exit(0 if all(r.status == OK for r in results) else 1)


if __name__ == "__main__":
    main()
