import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_deployment as vd  # noqa: E402

N = vd.Names("predictive-maintenance", "bucket", "eu-west-2", "123456789012")


def report(status="passed", rows=8000, warn_rows=26):
    return {"status": status, "rows_out": rows, "duplicates_removed": 0,
            "checks": [{"check": "labels_consistent", "failing_rows": warn_rows, "passed": warn_rows == 0}]}


class FakeS3:
    """reports: {"batch_to_silver": {"run_1.json": {...}}, "stream_to_silver": {...}}"""

    def __init__(self, reports):
        self.reports = reports

    def list_objects_v2(self, Bucket, Prefix):
        job = Prefix.split("/")[1]
        return {"Contents": [{"Key": f"{Prefix}{k}"} for k in self.reports.get(job, {})]}

    def get_object(self, Bucket, Key):
        job, name = Key.split("/")[1], Key.rsplit("/", 1)[1]
        return {"Body": io.BytesIO(json.dumps(self.reports[job][name]).encode())}


def test_quality_reports_use_the_newest_report_of_each_pipeline():
    s3 = FakeS3({"batch_to_silver": {"run_20261201T000000Z.json": report("failed"), "run_20261222T000000Z.json": report("passed")},
                 "stream_to_silver": {"run_20261222T000000Z.json": report(rows=1000)}})
    results = vd.check_quality_reports(SimpleNamespace(s3=s3), N)
    assert [r.status for r in results] == [vd.OK, vd.OK]
    assert "batch" in results[0].name and "stream" in results[1].name


def test_a_failed_quality_report_is_a_failure():
    s3 = FakeS3({"batch_to_silver": {"run_1.json": report("failed")}, "stream_to_silver": {"run_1.json": report()}})
    assert [r.status for r in vd.check_quality_reports(SimpleNamespace(s3=s3), N)] == [vd.FAIL, vd.OK]


def test_no_report_means_that_pipelines_job_has_not_run():
    s3 = FakeS3({"batch_to_silver": {"run_1.json": report()}})
    results = vd.check_quality_reports(SimpleNamespace(s3=s3), N)
    assert [r.status for r in results] == [vd.OK, vd.FAIL] and "stream" in results[1].name


def test_a_crashing_check_becomes_a_failure_and_others_still_run():
    def boom(c, n):
        raise PermissionError("explicit deny in a service control policy")

    def fine(c, n):
        return [vd.Result("X", "works", vd.OK)]

    results = vd.run_checks(None, N, checks=[boom, fine])
    assert results[0].status == vd.FAIL and "PermissionError" in results[0].detail
    assert results[1].status == vd.OK


def test_glue_check_reports_missing_tables():
    def tables(DatabaseName):
        names = ["readings_batch"] if DatabaseName.endswith("silver") else [f"t{i}" for i in range(9)]
        return {"TableList": [{"Name": x} for x in names]}

    glue = SimpleNamespace(get_job_runs=lambda **k: {"JobRuns": [{"JobRunState": "SUCCEEDED"}]}, get_tables=tables)
    results = vd.check_glue(SimpleNamespace(glue=glue), N)
    assert [r.status for r in results[:3]] == [vd.OK, vd.OK, vd.OK]            # stream, batch and gold jobs
    assert results[3].status == vd.FAIL and "readings_stream" in results[3].detail   # silver tables incomplete
    assert results[4].status == vd.FAIL                                         # no fact_readings, fewer than 10 gold tables


def test_glue_check_passes_with_everything_built_and_warns_about_old_tables():
    silver = ["readings_batch", "readings_stream", "machines", "work_orders", "alert_thresholds", "readings"]
    gold = ["fact_readings"] + [f"t{i}" for i in range(9)]

    def tables(DatabaseName):
        return {"TableList": [{"Name": x} for x in (silver if DatabaseName.endswith("silver") else gold)]}

    glue = SimpleNamespace(get_job_runs=lambda **k: {"JobRuns": [{"JobRunState": "SUCCEEDED"}]}, get_tables=tables)
    status = {r.name: r.status for r in vd.check_glue(SimpleNamespace(glue=glue), N)}
    assert status["silver tables in the Data Catalog"] == vd.OK
    assert status["old silver tables from before the split"] == vd.WARN
    assert status["gold tables built (10 expected)"] == vd.OK


def test_state_machine_check_covers_all_three_pipelines():
    found = [{"name": name, "stateMachineArn": f"arn:{name}"} for name in N.state_machines.values()]
    sfn = SimpleNamespace(
        list_state_machines=lambda: {"stateMachines": found},
        list_executions=lambda stateMachineArn, **k: {"executions": [{"status": "FAILED" if "gold" in stateMachineArn else "SUCCEEDED"}]})
    assert [r.status for r in vd.check_state_machines(SimpleNamespace(sfn=sfn), N)] == [vd.OK, vd.OK, vd.FAIL]


def test_api_extracts_must_have_landed_in_bronze():
    class S3(FakeS3):
        def head_object(self, **k):
            return {}

        def list_objects_v2(self, Bucket, Prefix):
            return {"KeyCount": 0 if "work_orders" in Prefix else 3}

    results = vd.check_data_in_s3(SimpleNamespace(s3=S3({})), N)
    status = {r.name: r.status for r in results}
    assert status["bronze: API extract of machines (extraction method 2)"] == vd.OK
    assert status["bronze: API extract of work_orders (extraction method 2)"] == vd.FAIL


def test_redshift_check_is_informational_when_not_enabled():
    result = vd.check_redshift(None, N)[0]
    assert result.status == vd.INFO


def test_redshift_check_counts_rows_in_the_warehouse():
    n = vd.Names("predictive-maintenance", "bucket", "eu-west-2", "1")
    n.redshift_workgroup, n.redshift_database, n.redshift_secret_arn = "wg", "pm", "arn:secret"
    rsd = SimpleNamespace(
        execute_statement=lambda **k: {"Id": "s1"},
        describe_statement=lambda Id: {"Status": "FINISHED"},
        get_statement_result=lambda Id: {"Records": [[{"longValue": 9000}]]})
    assert vd.check_redshift(SimpleNamespace(rsd=rsd), n)[0].status == vd.OK
    rsd.get_statement_result = lambda Id: {"Records": [[{"longValue": 8000}]]}
    assert vd.check_redshift(SimpleNamespace(rsd=rsd), n)[0].status == vd.WARN


def test_governance_flags_an_unencrypted_bucket():
    s3 = SimpleNamespace(
        get_bucket_encryption=lambda **k: {"ServerSideEncryptionConfiguration": {"Rules": [
            {"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]}},
        get_public_access_block=lambda **k: {"PublicAccessBlockConfiguration": {"a": True, "b": True}},
        get_bucket_versioning=lambda **k: {"Status": "Enabled"})
    kms = SimpleNamespace(describe_key=lambda **k: {"KeyMetadata": {"KeyId": "k"}},
                          get_key_rotation_status=lambda **k: {"KeyRotationEnabled": True})
    results = {r.name: r.status for r in vd.check_governance(SimpleNamespace(s3=s3, kms=kms), N)}
    assert results["bucket encrypted with a KMS key"] == vd.FAIL
    assert results["KMS key rotation enabled"] == vd.OK


def test_render_summarises_counts():
    text = vd.render([vd.Result("A", "x", vd.OK), vd.Result("A", "y", vd.FAIL, "why")])
    assert "1 ok, 0 warnings, 1 failed" in text and "[FAIL] y: why" in text


def test_names_match_the_terraform_naming():
    assert (N.stream_job, N.batch_job, N.gold_job, N.silver_db, N.gold_db, N.workgroup, N.firehose) == (
        "predictive-maintenance-stream-to-silver", "predictive-maintenance-batch-to-silver",
        "predictive-maintenance-silver-to-gold", "predictive_maintenance_silver", "predictive_maintenance_gold",
        "predictive-maintenance-workgroup", "predictive-maintenance-readings-stream")
    assert N.state_machines == {"stream": "predictive-maintenance-stream-pipeline",
                                "batch": "predictive-maintenance-batch-pipeline",
                                "gold": "predictive-maintenance-gold-pipeline"}


def test_names_agree_with_the_terraform_source():
    """If a resource is renamed in Terraform, this fails instead of the check silently looking for the wrong thing."""
    root = Path(__file__).resolve().parents[1]
    source = "".join(p.read_text() for p in root.rglob("*.tf") if ".terraform" not in p.parts)
    for fragment in ('-stream-to-silver', '-batch-to-silver', '-silver-to-gold', '-bronze-crawler',
                     '-silver-stream-crawler', '-silver-batch-crawler', '-api-extractor', '-gold-pipeline',
                     '-stream-pipeline"', '-batch-pipeline"', '-stream"', '-batch"',
                     '${local.db_prefix}_silver', '${local.db_prefix}_gold',
                     '-workgroup"', '-readings-stream"', '-critical-machine-alerts',
                     '-firehose-delivery-failing', '-live"', '-notifications"', '-data-lake"'):
        assert fragment in source, f"{fragment} not found in Terraform"
    for schedule in N.schedules:                      # the EventBridge module appends "-schedule" to its name
        assert schedule.removesuffix("-schedule") in ("predictive-maintenance-stream", "predictive-maintenance-batch")
