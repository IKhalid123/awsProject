import gzip
import io
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

pq = pytest.importorskip("pyarrow.parquet")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "modules" / "glue-job" / "scripts"))
sys.path.insert(0, str(ROOT / "scripts"))
import bronze_to_silver as cr  # noqa: E402
import replay  # noqa: E402
import sample_data as sd  # noqa: E402

SAMPLE = ROOT / "data" / "sample"
BUCKET = "test-bucket"


class FakeS3:
    """Just enough of the boto3 S3 client for the job."""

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


def stream_lines():
    return [json.dumps(r) for r in replay.read_rows(SAMPLE / "readings_stream.csv")]


def gz_blob(lines):
    return gzip.compress(("\n".join(lines) + "\n").encode())


@pytest.fixture
def s3():
    fake = FakeS3()
    fake.put_object(BUCKET, "bronze/readings_batch/readings_batch.csv", (SAMPLE / "readings_batch.csv").read_bytes())
    for name, prefix in cr.REFERENCE.items():
        fake.put_object(BUCKET, f"{prefix}{name}.csv", (SAMPLE / f"{name}.csv").read_bytes())
    lines = stream_lines()
    fake.put_object(BUCKET, "bronze/readings_stream/dt=2026-11-30/a.gz", gz_blob(lines[:600]))
    fake.put_object(BUCKET, "bronze/readings_stream/dt=2026-11-30/b.gz", gz_blob(lines[600:]))
    return fake


def silver_readings(s3):
    parts = [k for k in s3.objects if k.startswith("silver/readings/")]
    return pd.concat([pq.read_table(io.BytesIO(s3.objects[k])).to_pandas() for k in parts]), parts


def test_batch_rename_matches_sample_data():
    expected = dict(sd.STREAM_NAMES, recorded_at="event_time")
    assert cr.BATCH_RENAME == expected


def test_merges_batch_and_stream(s3):
    report = cr.run(s3, BUCKET)
    assert report["status"] == "passed"
    assert (report["rows_batch"], report["rows_stream"], report["rows_out"]) == (8000, 1000, 9000)
    df, parts = silver_readings(s3)
    assert len(df) == 9000 and df["reading_id"].is_unique
    assert set(df["source"]) == {"batch", "stream"}
    assert len(parts) == 30   # one file per event date


def test_replayed_duplicates_are_removed(s3):
    s3.put_object(BUCKET, "bronze/readings_stream/dt=2026-11-30/c.gz", gz_blob(stream_lines()[:50]))
    report = cr.run(s3, BUCKET)
    assert report["duplicates_removed"] == 50 and report["rows_out"] == 9000


def test_inconsistent_labels_are_flagged_not_fatal(s3):
    report = cr.run(s3, BUCKET)
    manifest = json.loads((SAMPLE / "manifest.json").read_text())["data_quality_notes"]
    warn = next(c for c in report["checks"] if c["check"] == "labels_consistent")
    assert warn["failing_rows"] == sum(manifest.values()) and warn["severity"] == "warn"


def test_bad_data_fails_job_and_writes_nothing_to_silver(s3):
    bad = json.loads(stream_lines()[0])
    bad.update(machine_id="M999", reading_id=999999)
    s3.put_object(BUCKET, "bronze/readings_stream/dt=2026-11-30/bad.gz", gz_blob([json.dumps(bad)]))
    with pytest.raises(cr.DataQualityError, match="machine_id_known"):
        cr.run(s3, BUCKET)
    assert not [k for k in s3.objects if k.startswith("silver/")]
    reports = [k for k in s3.objects if k.startswith(cr.QUALITY_PREFIX)]
    assert len(reports) == 1 and json.loads(s3.objects[reports[0]])["status"] == "failed"


def test_out_of_range_sensor_value_fails(s3):
    bad = json.loads(stream_lines()[0])
    bad.update(torque_nm=9999.0, reading_id=999998)
    s3.put_object(BUCKET, "bronze/readings_stream/dt=2026-11-30/bad.gz", gz_blob([json.dumps(bad)]))
    with pytest.raises(cr.DataQualityError, match="torque_nm_in_range"):
        cr.run(s3, BUCKET)


def test_output_types_suit_athena(s3):
    cr.run(s3, BUCKET)
    key = next(k for k in s3.objects if k.startswith("silver/readings/"))
    schema = pq.read_table(io.BytesIO(s3.objects[key])).schema
    assert str(schema.field("event_time").type) == "timestamp[ms]"
    assert str(schema.field("reading_id").type) == "int64"
    assert str(schema.field("label_inconsistent").type) == "bool"
    assert "event_date" not in schema.names           # lives in the folder name
    assert list(schema.names) == [c for c in cr.OUTPUT_COLUMNS if c != "event_date"]
    machines = pq.read_table(io.BytesIO(s3.objects["silver/machines/part-0.parquet"])).schema
    assert str(machines.field("install_date").type) == "date32[day]"


def test_rerun_is_idempotent(s3):
    cr.run(s3, BUCKET)
    first = {k: v for k, v in s3.objects.items() if k.startswith("silver/")}
    cr.run(s3, BUCKET)
    assert {k: v for k, v in s3.objects.items() if k.startswith("silver/")} == first
