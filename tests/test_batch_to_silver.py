"""The batch pipeline's bronze-to-silver job: CSV file plus API extract."""
import io
import json

import pandas as pd
import pytest

from helpers import BUCKET, EXTRACT_TIME, SAMPLE, FakeS3, api_fetch, seed_batch_inputs, API_BASE

pq = pytest.importorskip("pyarrow.parquet")
import api_extractor  # noqa: E402
import batch_to_silver as bs  # noqa: E402
import sample_data as sd  # noqa: E402


def read_silver(s3, prefix):
    parts = sorted(k for k in s3.objects if k.startswith(prefix))
    return pd.concat([pq.read_table(io.BytesIO(s3.objects[k])).to_pandas() for k in parts]), parts


def test_batch_rename_matches_sample_data():
    expected = dict(sd.STREAM_NAMES, recorded_at="event_time")
    assert bs.BATCH_RENAME == expected


def test_builds_every_batch_silver_table(s3):
    report = bs.run(s3, BUCKET)
    assert report["status"] == "passed"
    assert (report["rows_batch"], report["rows_out"], report["machines"], report["work_orders"]) == (8000, 8000, 20, 60)
    readings, parts = read_silver(s3, "silver/readings_batch/")
    assert len(readings) == 8000 and readings["reading_id"].is_unique
    assert set(readings["source"]) == {"batch"}
    assert len(parts) == 27   # one file per event date: the batch history covers the first 27 days
    assert len(read_silver(s3, "silver/machines/")[0]) == 20
    assert len(read_silver(s3, "silver/work_orders/")[0]) == 60
    assert len(read_silver(s3, "silver/alert_thresholds/")[0]) == 6


def test_does_not_touch_the_stream_pipelines_table(s3):
    s3.put_object(BUCKET, "silver/readings_stream/event_date=2026-11-30/part-0.parquet", b"stream table")
    bs.run(s3, BUCKET)
    assert s3.objects["silver/readings_stream/event_date=2026-11-30/part-0.parquet"] == b"stream table"


def test_legacy_single_pipeline_tables_are_cleared(s3):
    s3.put_object(BUCKET, "silver/readings/event_date=2026-11-01/part-0.parquet", b"old")
    s3.put_object(BUCKET, "silver/maintenance_schedule/part-0.parquet", b"old")
    bs.run(s3, BUCKET)
    assert not [k for k in s3.objects if k.startswith(("silver/readings/", "silver/maintenance_schedule/"))]


def test_the_newest_api_extract_is_used(s3):
    import datetime as dt
    # A second extract an hour later, with one machine renamed: silver must show the later copy.
    later = EXTRACT_TIME + dt.timedelta(hours=1)
    key = f"bronze/api/machines/extract_date=2026-12-24/machines_{later.strftime('%Y%m%dT%H%M%SZ')}.json"
    rows = [json.loads(l) for l in s3.objects["bronze/api/machines/extract_date=2026-12-24/machines_20261224T101500Z.json"].decode().splitlines()]
    rows[0]["site"] = "Plant-East"
    s3.put_object(BUCKET, key, "".join(json.dumps(r) + "\n" for r in rows))
    report = bs.run(s3, BUCKET)
    assert report["api_extracts"]["machines"] == key
    machines, _ = read_silver(s3, "silver/machines/")
    assert "Plant-East" in set(machines["site"])


def test_duplicate_readings_are_removed(s3):
    lines = (SAMPLE / "readings_batch.csv").read_text().splitlines()
    s3.put_object(BUCKET, "bronze/readings_batch/again.csv", ("\n".join([lines[0]] + lines[1:41]) + "\n").encode())
    report = bs.run(s3, BUCKET)
    assert report["duplicates_removed"] == 40 and report["rows_out"] == 8000


def test_inconsistent_labels_are_flagged_not_fatal(s3):
    report = bs.run(s3, BUCKET)
    warn = next(c for c in report["checks"] if c["check"] == "labels_consistent")
    assert warn["severity"] == "warn" and 0 < warn["failing_rows"] < 26


def test_a_reading_from_an_unknown_machine_fails_the_job_and_writes_nothing(s3):
    lines = (SAMPLE / "readings_batch.csv").read_text().splitlines()
    row = lines[1].split(",")
    row[0], row[-1] = "999999", "M999"          # UDI, machine_id
    s3.put_object(BUCKET, "bronze/readings_batch/bad.csv", ("\n".join([lines[0], ",".join(row)]) + "\n").encode())
    with pytest.raises(bs.DataQualityError, match="machine_id_known"):
        bs.run(s3, BUCKET)
    assert not [k for k in s3.objects if k.startswith("silver/")]
    reports = [k for k in s3.objects if k.startswith(bs.QUALITY_PREFIX)]
    assert len(reports) == 1 and json.loads(s3.objects[reports[0]])["status"] == "failed"


def test_out_of_range_sensor_value_fails(s3):
    lines = (SAMPLE / "readings_batch.csv").read_text().splitlines()
    row = lines[1].split(",")
    row[0], row[6] = "999998", "9999.0"         # UDI, Torque [Nm]
    s3.put_object(BUCKET, "bronze/readings_batch/bad.csv", ("\n".join([lines[0], ",".join(row)]) + "\n").encode())
    with pytest.raises(bs.DataQualityError, match="torque_nm_in_range"):
        bs.run(s3, BUCKET)


def test_a_work_order_for_an_unknown_machine_fails_the_job(s3):
    key = "bronze/api/work_orders/extract_date=2026-12-24/work_orders_20261224T101500Z.json"
    rows = [json.loads(l) for l in s3.objects[key].decode().splitlines()]
    rows[0]["machine_id"] = "M999"
    s3.put_object(BUCKET, key, "".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(bs.DataQualityError, match="work_order_machine_known"):
        bs.run(s3, BUCKET)
    assert not [k for k in s3.objects if k.startswith("silver/")]


def test_an_unknown_work_order_status_is_only_a_warning(s3):
    key = "bronze/api/work_orders/extract_date=2026-12-24/work_orders_20261224T101500Z.json"
    rows = [json.loads(l) for l in s3.objects[key].decode().splitlines()]
    rows[0]["status"] = "teleported"
    s3.put_object(BUCKET, key, "".join(json.dumps(r) + "\n" for r in rows))
    report = bs.run(s3, BUCKET)
    warn = next(c for c in report["checks"] if c["check"] == "work_order_status_known")
    assert report["status"] == "passed" and warn["failing_rows"] == 1 and warn["severity"] == "warn"


def test_no_api_extract_fails_with_a_clear_report(s3):
    for k in [k for k in s3.objects if k.startswith("bronze/api/")]:
        del s3.objects[k]
    with pytest.raises(bs.DataQualityError, match="api_extract_present"):
        bs.run(s3, BUCKET)
    assert not [k for k in s3.objects if k.startswith("silver/")]


def test_no_batch_file_fails(s3):
    del s3.objects["bronze/readings_batch/readings_batch.csv"]
    with pytest.raises(bs.DataQualityError, match="has_rows"):
        bs.run(s3, BUCKET)


def test_output_types_suit_athena(s3):
    bs.run(s3, BUCKET)
    key = next(k for k in s3.objects if k.startswith("silver/readings_batch/"))
    schema = pq.read_table(io.BytesIO(s3.objects[key])).schema
    assert str(schema.field("event_time").type) == "timestamp[ms]"
    assert str(schema.field("reading_id").type) == "int64"
    assert str(schema.field("label_inconsistent").type) == "bool"
    assert "event_date" not in schema.names           # lives in the folder name
    assert list(schema.names) == [c for c in bs.OUTPUT_COLUMNS if c != "event_date"]
    machines = pq.read_table(io.BytesIO(s3.objects["silver/machines/part-0.parquet"])).schema
    assert str(machines.field("install_date").type) == "date32[day]"
    orders = pq.read_table(io.BytesIO(s3.objects["silver/work_orders/part-0.parquet"])).schema
    assert str(orders.field("scheduled_date").type) == "date32[day]"
    assert str(orders.field("planned_downtime_hours").type) == "int64"


def test_rerun_is_idempotent(s3):
    bs.run(s3, BUCKET)
    first = {k: v for k, v in s3.objects.items() if k.startswith("silver/")}
    bs.run(s3, BUCKET)
    assert {k: v for k, v in s3.objects.items() if k.startswith("silver/")} == first
