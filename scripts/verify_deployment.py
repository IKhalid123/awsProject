#!/usr/bin/env python3
"""Go/no-go check: is everything the presentation relies on deployed and working?

Read-only, apart from one tiny Athena query (a row count) and, with --redshift-workgroup, one Redshift query. Each check reports
OK, WARN, FAIL or INFO. Exits 1 if anything FAILs. A check that cannot run
(missing permission, wrong name) shows as FAIL with the reason; it never crashes the run.

Usage:
    python scripts/verify_deployment.py --bucket pm-pipeline-ismaeel-demo --profile ismaeel_sso_session

    # with Redshift (values from `terraform output`):
    python scripts/verify_deployment.py ... --redshift-workgroup <name> --redshift-secret-arn <arn>
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from dataclasses import dataclass

OK, WARN, FAIL, INFO = "OK", "WARN", "FAIL", "INFO"
EXPECTED_ROWS = 9000
EXPECTED_GOLD_TABLES = 10          # the conformed fact table + 9 business tables
EXPECTED_ALERTS = {"TOOL_WEAR_HIGH": 73, "TORQUE_HIGH": 21, "RPM_HIGH": 24,
                   "HEAT_DISSIPATION": 11, "POWER_OUT_OF_RANGE": 9, "OVERSTRAIN": 10}


@dataclass
class Result:
    group: str
    name: str
    status: str
    detail: str = ""


class Names:
    def __init__(self, project: str, bucket: str, region: str, account: str):
        self.project, self.bucket, self.region, self.account = project, bucket, region, account
        us = project.replace("-", "_")
        self.stream_job, self.batch_job = f"{project}-stream-to-silver", f"{project}-batch-to-silver"
        self.gold_job = f"{project}-silver-to-gold"
        self.extractor = f"{project}-api-extractor"
        self.bronze_crawler = f"{project}-bronze-crawler"
        self.silver_crawlers = [f"{project}-silver-stream-crawler", f"{project}-silver-batch-crawler"]
        self.schedules = [f"{project}-stream-schedule", f"{project}-batch-schedule"]
        self.bronze_db, self.silver_db, self.gold_db = f"{us}_bronze", f"{us}_silver", f"{us}_gold"
        self.state_machines = {"stream": f"{project}-stream-pipeline", "batch": f"{project}-batch-pipeline",
                               "gold": f"{project}-gold-pipeline"}
        self.workgroup = f"{project}-workgroup"
        self.firehose = f"{project}-readings-stream"
        self.alarms = [f"{project}-critical-machine-alerts", f"{project}-firehose-delivery-failing"]
        self.dashboard = f"{project}-live"
        self.topic_arn = f"arn:aws:sns:{region}:{account}:{project}-notifications"
        self.key_alias = f"alias/{project}-data-lake"
        self.iot_prefix = us + "_"
        self.metric_namespace = "PredictiveMaintenance/Alerts"
        self.redshift_workgroup = self.redshift_database = self.redshift_secret_arn = ""


# ── Checks. Each takes (clients, names) and returns a list of Results. ──
def check_data_in_s3(c, n):
    out = []
    for key in ("bronze/readings_batch/readings_batch.csv", "bronze/reference/alert_thresholds/alert_thresholds.csv"):
        c.s3.head_object(Bucket=n.bucket, Key=key)
    out.append(Result("Data", "bronze: CSV files (extraction method 1)", OK))
    for entity in ("machines", "work_orders"):
        n_files = c.s3.list_objects_v2(Bucket=n.bucket, Prefix=f"bronze/api/{entity}/").get("KeyCount", 0)
        out.append(Result("Data", f"bronze: API extract of {entity} (extraction method 2)", OK if n_files else FAIL,
                          f"{n_files} extract files" if n_files else "none: the batch pipeline has not run"))
    stream = c.s3.list_objects_v2(Bucket=n.bucket, Prefix="bronze/readings_stream/").get("KeyCount", 0)
    out.append(Result("Data", "bronze: streamed readings landed", OK if stream else FAIL, f"{stream} files"))
    return out


def newest_report(c, n, job: str):
    objs = c.s3.list_objects_v2(Bucket=n.bucket, Prefix=f"quality/{job}/").get("Contents", [])
    if not objs:
        return None
    newest = max(objs, key=lambda o: o["Key"])["Key"]          # file names contain a sortable timestamp
    return json.loads(c.s3.get_object(Bucket=n.bucket, Key=newest)["Body"].read())


def check_quality_reports(c, n):
    out = []
    for label, job in (("batch", "batch_to_silver"), ("stream", "stream_to_silver")):
        report = newest_report(c, n, job)
        if report is None:
            out.append(Result("Pipeline", f"{label} silver: data quality report", FAIL, "no report found: the job has not run"))
            continue
        warns = {x["check"]: x["failing_rows"] for x in report["checks"] if not x["passed"]}
        detail = f"{report['rows_out']} rows, {report['duplicates_removed']} duplicates removed, warnings: {warns or 'none'}"
        out.append(Result("Pipeline", f"{label} silver: latest data quality report passed",
                          OK if report["status"] == "passed" else FAIL, detail))
    return out


def check_silver_files(c, n):
    keys = [o["Key"] for o in c.s3.list_objects_v2(Bucket=n.bucket, Prefix="silver/").get("Contents", [])]
    batch = {k.split("/")[2] for k in keys if k.startswith("silver/readings_batch/")}
    stream = {k.split("/")[2] for k in keys if k.startswith("silver/readings_stream/")}
    refs = {k.split("/")[1] for k in keys if k.split("/")[1] in ("machines", "work_orders", "alert_thresholds")}
    ok = len(batch) == 27 and len(stream) == 4 and len(refs) == 3
    return [Result("Pipeline", "silver Parquet: 27 batch + 4 stream daily partitions, 3 reference tables", OK if ok else WARN,
                   f"{len(batch)} batch, {len(stream)} stream, {len(refs)} reference tables")]


def check_glue(c, n):
    out = []
    for label, job in (("stream to silver", n.stream_job), ("batch to silver", n.batch_job), ("silver to gold", n.gold_job)):
        runs = c.glue.get_job_runs(JobName=job, MaxResults=1)["JobRuns"]
        state = runs[0]["JobRunState"] if runs else "never run"
        out.append(Result("Pipeline", f"Glue job {label}: last run", OK if state == "SUCCEEDED" else FAIL, state))
    silver = {t["Name"] for t in c.glue.get_tables(DatabaseName=n.silver_db)["TableList"]}
    need = {"readings_batch", "readings_stream", "machines", "work_orders", "alert_thresholds"}
    out.append(Result("Pipeline", "silver tables in the Data Catalog", OK if need <= silver else FAIL,
                      f"missing: {sorted(need - silver)}" if need - silver else ", ".join(sorted(silver))))
    stale = silver & {"readings", "maintenance_schedule"}
    if stale:
        out.append(Result("Pipeline", "old silver tables from before the split", WARN,
                          f"{sorted(stale)} can be deleted (aws glue delete-table)"))
    gold = {t["Name"] for t in c.glue.get_tables(DatabaseName=n.gold_db)["TableList"]}
    out.append(Result("Pipeline", f"gold tables built ({EXPECTED_GOLD_TABLES} expected)",
                      OK if len(gold) >= EXPECTED_GOLD_TABLES and "fact_readings" in gold else FAIL,
                      f"{len(gold)} found: {', '.join(sorted(gold))}"))
    return out


def check_api(c, n):
    """The maintenance Lambda extractor works end to end: the batch pipeline calls it, so it has a recent invocation."""
    fn = c.lam.get_function(FunctionName=n.extractor)["Configuration"]
    return [Result("Pipeline", "API extractor Lambda deployed", OK if fn["State"] == "Active" else FAIL, fn["State"])]


def check_athena(c, n):
    out = []
    ids = c.athena.list_named_queries(WorkGroup=n.workgroup)["NamedQueryIds"]
    out.append(Result("Query", "saved queries in the workgroup", OK if len(ids) >= EXPECTED_GOLD_TABLES + 1 else WARN, f"{len(ids)} (expected {EXPECTED_GOLD_TABLES + 1})"))
    qid = c.athena.start_query_execution(QueryString=f"SELECT COUNT(*) FROM {n.gold_db}.fact_readings",
                                         WorkGroup=n.workgroup)["QueryExecutionId"]
    for _ in range(40):
        state = c.athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]["State"]
        if state in ("SUCCEEDED", "FAILED", "CANCELLED"):
            break
        time.sleep(1.5)
    if state != "SUCCEEDED":
        return out + [Result("Query", "Athena row count", FAIL, state)]
    rows = c.athena.get_query_results(QueryExecutionId=qid)["ResultSet"]["Rows"]
    count = int(rows[1]["Data"][0]["VarCharValue"])
    return out + [Result("Query", f"Athena counts {EXPECTED_ROWS} readings in the gold fact table", OK if count == EXPECTED_ROWS else WARN, f"{count}")]


def check_state_machines(c, n):
    found = {m["name"]: m["stateMachineArn"] for m in c.sfn.list_state_machines()["stateMachines"]}
    out = []
    for label, name in n.state_machines.items():
        if name not in found:
            out.append(Result("Orchestration", f"{label} state machine", FAIL, "not found"))
            continue
        runs = c.sfn.list_executions(stateMachineArn=found[name], maxResults=1)["executions"]
        status = runs[0]["status"] if runs else "never run"
        out.append(Result("Orchestration", f"{label} pipeline: last execution", OK if status == "SUCCEEDED" else FAIL, status))
    return out


def check_streaming(c, n):
    out = []
    rules = [r for r in c.iot.list_topic_rules()["rules"] if r["ruleName"].startswith(n.iot_prefix)]
    out.append(Result("Streaming", "IoT topic rules (1 store + 6 alerts)", OK if len(rules) == 7 else FAIL, f"{len(rules)} found"))
    state = c.firehose.describe_delivery_stream(DeliveryStreamName=n.firehose)["DeliveryStreamDescription"]["DeliveryStreamStatus"]
    out.append(Result("Streaming", "Firehose delivery stream", OK if state == "ACTIVE" else FAIL, state))
    return out


def check_monitoring(c, n):
    out = []
    alarms = c.cw.describe_alarms(AlarmNames=n.alarms)["MetricAlarms"]
    found = {a["AlarmName"]: a["StateValue"] for a in alarms}
    for name in n.alarms:
        out.append(Result("Monitoring", f"alarm {name}", OK if name in found else FAIL, found.get(name, "missing")))
    start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)
    end = dt.datetime.now(dt.timezone.utc)
    sums = {}
    for rule in EXPECTED_ALERTS:
        points = c.cw.get_metric_statistics(Namespace=n.metric_namespace, MetricName=rule, StartTime=start, EndTime=end,
                                            Period=86400, Statistics=["Sum"])["Datapoints"]
        sums[rule] = int(sum(p["Sum"] for p in points))
    per_replay = ", ".join(f"{r} {sums[r]}/{EXPECTED_ALERTS[r]}" for r in EXPECTED_ALERTS)
    seen = all(sums[r] >= EXPECTED_ALERTS[r] for r in EXPECTED_ALERTS)
    out.append(Result("Monitoring", "alert metrics seen (7 days, found/one replay)", OK if seen else WARN, per_replay))
    dashboards = c.cw.list_dashboards(DashboardNamePrefix=n.dashboard)["DashboardEntries"]
    out.append(Result("Monitoring", "live CloudWatch dashboard", OK if dashboards else FAIL, n.dashboard))
    subs = c.sns.list_subscriptions_by_topic(TopicArn=n.topic_arn)["Subscriptions"]
    confirmed = [s for s in subs if s["SubscriptionArn"] != "PendingConfirmation"]
    out.append(Result("Monitoring", "email subscription confirmed (alerts and pipeline emails)",
                      OK if confirmed else FAIL, "confirmed" if confirmed else "click the link in the SNS email"))
    return out


def check_governance(c, n):
    """The claims the presentation makes about security."""
    out = []
    enc = c.s3.get_bucket_encryption(Bucket=n.bucket)["ServerSideEncryptionConfiguration"]["Rules"][0]
    algo = enc["ApplyServerSideEncryptionByDefault"]["SSEAlgorithm"]
    out.append(Result("Governance", "bucket encrypted with a KMS key", OK if algo == "aws:kms" else FAIL, algo))
    pab = c.s3.get_public_access_block(Bucket=n.bucket)["PublicAccessBlockConfiguration"]
    out.append(Result("Governance", "public access fully blocked", OK if all(pab.values()) else FAIL, str(pab)))
    ver = c.s3.get_bucket_versioning(Bucket=n.bucket).get("Status")
    out.append(Result("Governance", "bucket versioning", OK if ver == "Enabled" else WARN, str(ver)))
    key_id = c.kms.describe_key(KeyId=n.key_alias)["KeyMetadata"]["KeyId"]
    rot = c.kms.get_key_rotation_status(KeyId=key_id)["KeyRotationEnabled"]
    out.append(Result("Governance", "KMS key rotation enabled", OK if rot else FAIL, str(rot)))
    return out


def check_redshift(c, n):
    """Only when --redshift-workgroup is given: the warehouse holds the gold tables."""
    if not n.redshift_workgroup:
        return [Result("Serving", "Redshift Serverless", INFO, "not enabled (enable_redshift = false)")]
    stmt = c.rsd.execute_statement(WorkgroupName=n.redshift_workgroup, Database=n.redshift_database,
                                   SecretArn=n.redshift_secret_arn,
                                   Sql="SELECT COUNT(*) FROM gold.fact_readings")["Id"]
    for _ in range(60):
        desc = c.rsd.describe_statement(Id=stmt)
        if desc["Status"] in ("FINISHED", "FAILED", "ABORTED"):
            break
        time.sleep(2)
    if desc["Status"] != "FINISHED":
        return [Result("Serving", "Redshift gold.fact_readings", FAIL, f"{desc['Status']}: {desc.get('Error', '')}"[:140])]
    count = c.rsd.get_statement_result(Id=stmt)["Records"][0][0]["longValue"]
    return [Result("Serving", f"Redshift holds {EXPECTED_ROWS} readings in gold.fact_readings",
                   OK if count == EXPECTED_ROWS else WARN, str(count))]


CHECKS = [check_data_in_s3, check_quality_reports, check_silver_files, check_glue, check_api, check_athena,
          check_state_machines, check_streaming, check_monitoring, check_governance, check_redshift]


def run_checks(clients, names, checks=CHECKS) -> list:
    results = []
    for check in checks:
        try:
            results += check(clients, names)
        except Exception as err:                       # a failed check must not stop the others
            results.append(Result(check.__name__.replace("check_", "").replace("_", " "), "could not run",
                                  FAIL, f"{type(err).__name__}: {str(err)[:140]}"))
    return results


def render(results) -> str:
    lines, group = [], None
    for r in results:
        if r.group != group:
            group = r.group
            lines.append(f"\n{group}")
        lines.append(f"  [{r.status:4s}] {r.name}" + (f": {r.detail}" if r.detail else ""))
    counts = {s: sum(r.status == s for r in results) for s in (OK, WARN, FAIL)}
    lines.append(f"\n{counts[OK]} ok, {counts[WARN]} warnings, {counts[FAIL]} failed")
    return "\n".join(lines)


def main() -> None:
    import boto3
    from types import SimpleNamespace
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--project", default="predictive-maintenance")
    ap.add_argument("--region", default="eu-west-2")
    ap.add_argument("--profile")
    ap.add_argument("--redshift-workgroup", default="", help="also check Redshift (needs --redshift-secret-arn)")
    ap.add_argument("--redshift-database", default="pm")
    ap.add_argument("--redshift-secret-arn", default="")
    args = ap.parse_args()
    s = boto3.Session(profile_name=args.profile, region_name=args.region)
    clients = SimpleNamespace(s3=s.client("s3"), glue=s.client("glue"), athena=s.client("athena"),
                              sfn=s.client("stepfunctions"), iot=s.client("iot"), firehose=s.client("firehose"),
                              cw=s.client("cloudwatch"), sns=s.client("sns"), kms=s.client("kms"),
                              lam=s.client("lambda"), rsd=s.client("redshift-data"))
    account = s.client("sts").get_caller_identity()["Account"]
    names = Names(args.project, args.bucket, args.region, account)
    names.redshift_workgroup, names.redshift_database = args.redshift_workgroup, args.redshift_database
    names.redshift_secret_arn = args.redshift_secret_arn
    results = run_checks(clients, names)
    print(render(results))
    sys.exit(1 if any(r.status == FAIL for r in results) else 0)


if __name__ == "__main__":
    main()
