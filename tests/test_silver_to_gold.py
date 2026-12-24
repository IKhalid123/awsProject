import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "modules" / "glue-job" / "scripts"))
import silver_to_gold as sg  # noqa: E402

BUCKET = "b"
MODELS = ROOT / "gold_models"


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.encode()

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)], "IsTruncated": False}

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)


class FakeAthena:
    def __init__(self, fail_on=None):
        self.statements, self.fail_on = [], fail_on

    def start_query_execution(self, QueryString, WorkGroup):
        self.statements.append((QueryString, WorkGroup))
        return {"QueryExecutionId": str(len(self.statements))}

    def get_query_execution(self, QueryExecutionId):
        sql = self.statements[int(QueryExecutionId) - 1][0]
        if self.fail_on and self.fail_on in sql:
            return {"QueryExecution": {"Status": {"State": "FAILED", "StateChangeReason": "SYNTAX_ERROR boom"}}}
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}


@pytest.fixture
def s3():
    fake = FakeS3()
    for f in MODELS.glob("*.sql"):
        fake.put_object(BUCKET, f"scripts/gold/{f.name}", f.read_bytes())
    return fake


def test_table_names_drop_the_number_prefix():
    assert sg.table_name("scripts/gold/01_failure_rate_by_torque_band.sql") == "failure_rate_by_torque_band"
    assert sg.table_name("scripts/gold/machine_health.sql") == "machine_health"


def test_bad_model_file_names_are_rejected():
    with pytest.raises(sg.GoldBuildError):
        sg.table_name("scripts/gold/Bad-Name.sql")


def test_every_model_in_the_repo_has_a_valid_table_name():
    names = [sg.table_name(f.name) for f in MODELS.glob("*.sql")]
    assert len(names) == len(set(names)) == 10      # the fact table and nine business tables


def test_render_fills_in_both_databases_and_strips_the_semicolon():
    sql = "SELECT 1 FROM ${gold_database}.fact_readings f JOIN ${database}.machines m ON 1=1;\n"
    assert sg.render(sql, "pm_silver", "pm_gold") == "SELECT 1 FROM pm_gold.fact_readings f JOIN pm_silver.machines m ON 1=1"


def test_each_model_is_dropped_then_rebuilt_in_the_workgroup(s3):
    athena = FakeAthena()
    report = sg.run(s3, athena, BUCKET, "pm_silver", "pm_gold", "wg", sleep=lambda s: None)
    assert report["status"] == "passed" and len(report["tables_built"]) == len(list(MODELS.glob("*.sql")))
    sqls = [s for s, _ in athena.statements]
    assert all(w == "wg" for _, w in athena.statements)
    first_drop = next(i for i, s in enumerate(sqls) if s.startswith("DROP TABLE IF EXISTS pm_gold.failure_rate_by_torque_band"))
    assert sqls[first_drop + 1].startswith("CREATE TABLE pm_gold.failure_rate_by_torque_band WITH")
    assert "external_location = 's3://b/gold/failure_rate_by_torque_band/'" in sqls[first_drop + 1]
    assert "FROM pm_gold.fact_readings" in sqls[first_drop + 1]
    assert "${database}" not in "".join(sqls) and "${gold_database}" not in "".join(sqls)


def test_the_fact_table_is_built_first_and_merges_both_silver_tables(s3):
    athena = FakeAthena()
    sg.run(s3, athena, BUCKET, "pm_silver", "pm_gold", "wg", sleep=lambda t: None)
    creates = [s for s, _ in athena.statements if s.startswith("CREATE TABLE")]
    assert creates[0].startswith("CREATE TABLE pm_gold.fact_readings WITH")
    assert "pm_silver.readings_batch" in creates[0] and "pm_silver.readings_stream" in creates[0]
    assert all("pm_silver.readings_batch" not in c for c in creates[1:])


def test_old_gold_files_are_cleared_before_the_rebuild(s3):
    s3.put_object(BUCKET, "gold/machine_health/old.parquet", b"x")
    sg.run(s3, FakeAthena(), BUCKET, "s", "g", "wg", sleep=lambda t: None)
    assert "gold/machine_health/old.parquet" not in s3.objects


def test_a_failed_model_fails_the_job_and_is_reported(s3):
    with pytest.raises(sg.GoldBuildError, match="Gold build failed on daily_readings_and_failures"):
        sg.run(s3, FakeAthena(fail_on="CREATE TABLE g.daily_readings_and_failures"), BUCKET, "s", "g", "wg",
               sleep=lambda t: None)
    report = json.loads(next(v for k, v in s3.objects.items() if k.startswith(sg.REPORT_PREFIX)))
    assert report["status"] == "failed" and report["failed"]["table"] == "daily_readings_and_failures"
    assert "SYNTAX_ERROR" in report["failed"]["error"]


def test_no_models_is_an_error():
    with pytest.raises(sg.GoldBuildError, match="No gold models"):
        sg.run(FakeS3(), FakeAthena(), BUCKET, "s", "g", "wg")


def test_a_query_that_never_finishes_times_out():
    class Stuck(FakeAthena):
        def get_query_execution(self, QueryExecutionId):
            return {"QueryExecution": {"Status": {"State": "RUNNING"}}}

    t = {"now": 0.0}
    with pytest.raises(sg.GoldBuildError, match="still running"):
        sg.run_query(Stuck(), "SELECT 1", "wg", poll=10, timeout=30,
                     sleep=lambda s: t.update(now=t["now"] + s), clock=lambda: t["now"])


def test_terraform_and_python_derive_the_same_table_names(tmp_path):
    """main.tf builds table names with a regex; the job derives them in Python. They must agree."""
    import re
    import shutil
    import subprocess
    binary = shutil.which("terraform") or shutil.which("tofu")
    if not binary:
        pytest.skip("terraform/tofu not installed")
    main_tf = (ROOT / "main.tf").read_text()
    pattern = re.search(r"gold_tables\s*=\s*\[for f in local\.gold_model_files : (regex\(.*?\)\[0\])\]", main_tf).group(1)
    files = sorted(f.name for f in MODELS.glob("*.sql"))
    (tmp_path / "t.tf").write_text(
        "locals { files = %s }\n"
        'output "tables" { value = [for f in local.files : %s] }\n' % (json.dumps(files), pattern.replace("local.gold_model_files", "local.files")))
    for args in (["init", "-input=false"], ["apply", "-auto-approve", "-input=false"]):
        done = subprocess.run([binary, *args], cwd=tmp_path, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
    out = subprocess.run([binary, "output", "-json", "tables"], cwd=tmp_path, capture_output=True, text=True)
    assert json.loads(out.stdout) == [sg.table_name(f) for f in files]
