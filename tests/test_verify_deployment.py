import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_deployment as vd  # noqa: E402

N = vd.Names("predictive-maintenance", "bucket", "eu-west-2", "123456789012")


def report(status="passed", rows=9000, warn_rows=26):
    return {"status": status, "rows_out": rows, "duplicates_removed": 0,
            "checks": [{"check": "labels_consistent", "failing_rows": warn_rows, "passed": warn_rows == 0}]}


class FakeS3:
    def __init__(self, reports):
        self.reports = reports

    def list_objects_v2(self, Bucket, Prefix):
        return {"Contents": [{"Key": f"{Prefix}{k}"} for k in self.reports]}

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(json.dumps(self.reports[Key.rsplit("/", 1)[1]]).encode())}


def test_quality_report_uses_the_newest_report():
    s3 = FakeS3({"run_20261201T000000Z.json": report("failed"), "run_20261222T000000Z.json": report("passed")})
    results = vd.check_quality_report(SimpleNamespace(s3=s3), N)
    assert results[0].status == vd.OK


def test_failed_quality_report_is_a_failure():
    results = vd.check_quality_report(SimpleNamespace(s3=FakeS3({"run_1.json": report("failed")})), N)
    assert results[0].status == vd.FAIL


def test_unexpected_row_count_is_a_warning():
    results = vd.check_quality_report(SimpleNamespace(s3=FakeS3({"run_1.json": report(rows=8000)})), N)
    assert [r.status for r in results] == [vd.OK, vd.WARN]


def test_no_report_means_the_job_has_not_run():
    results = vd.check_quality_report(SimpleNamespace(s3=FakeS3({})), N)
    assert results[0].status == vd.FAIL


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
        names = ["readings"] if DatabaseName.endswith("silver") else [f"t{i}" for i in range(9)]
        return {"TableList": [{"Name": x} for x in names]}

    glue = SimpleNamespace(get_job_runs=lambda **k: {"JobRuns": [{"JobRunState": "SUCCEEDED"}]}, get_tables=tables)
    results = vd.check_glue(SimpleNamespace(glue=glue), N)
    assert [r.status for r in results[:2]] == [vd.OK, vd.OK]          # both jobs
    assert results[2].status == vd.FAIL and "machines" in results[2].detail   # silver tables incomplete
    assert results[3].status == vd.OK                                  # nine gold tables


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
    assert (N.bronze_job, N.gold_job, N.silver_db, N.gold_db, N.state_machine, N.workgroup, N.firehose) == (
        "predictive-maintenance-bronze-to-silver", "predictive-maintenance-silver-to-gold",
        "predictive_maintenance_silver", "predictive_maintenance_gold",
        "predictive-maintenance-pipeline", "predictive-maintenance-workgroup",
        "predictive-maintenance-readings-stream")


def test_names_agree_with_the_terraform_source():
    """If a resource is renamed in Terraform, this fails instead of the check silently looking for the wrong thing."""
    root = Path(__file__).resolve().parents[1]
    source = "".join(p.read_text() for p in root.rglob("*.tf") if ".terraform" not in p.parts)
    for fragment in ('-bronze-to-silver', '-silver-to-gold', '-bronze-crawler', '-silver-crawler',
                     '${local.db_prefix}_silver', '${local.db_prefix}_gold',
                     '-pipeline"', '-workgroup"', '-readings-stream"', '-critical-machine-alerts',
                     '-firehose-delivery-failing', '-live"', '-notifications"', '-data-lake"'):
        assert fragment in source, f"{fragment} not found in Terraform"
