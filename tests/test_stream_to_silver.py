"""The stream pipeline's bronze-to-silver job: Firehose files only."""
import io
import json

import pandas as pd
import pytest

from helpers import BUCKET, FakeS3, gz_blob, seed_batch_inputs, stream_lines

pq = pytest.importorskip("pyarrow.parquet")
import batch_to_silver as bs  # noqa: E402
import stream_to_silver as ss  # noqa: E402


def silver_stream(s3):
    parts = sorted(k for k in s3.objects if k.startswith("silver/readings_stream/"))
    return pd.concat([pq.read_table(io.BytesIO(s3.objects[k])).to_pandas() for k in parts]), parts


def put_stream(s3, lines, name="x"):
    s3.put_object(BUCKET, f"bronze/readings_stream/dt=2026-11-30/{name}.gz", gz_blob(lines))


def test_builds_the_stream_silver_table(s3):
    report = ss.run(s3, BUCKET)
    assert report["status"] == "passed"
    assert (report["rows_stream"], report["rows_out"], report["duplicates_removed"]) == (1000, 1000, 0)
    df, parts = silver_stream(s3)
    assert len(df) == 1000 and df["reading_id"].is_unique and set(df["source"]) == {"stream"}
    assert len(parts) == 4 and all(p.startswith("silver/readings_stream/event_date=") for p in parts)


def test_only_the_stream_table_is_written_and_batch_tables_are_untouched(s3):
    s3.put_object(BUCKET, "silver/readings_batch/event_date=2026-11-01/part-0.parquet", b"batch table")
    ss.run(s3, BUCKET)
    assert s3.objects["silver/readings_batch/event_date=2026-11-01/part-0.parquet"] == b"batch table"
    written = {k.split("/")[1] for k in s3.objects if k.startswith("silver/")}
    assert written == {"readings_batch", "readings_stream"}


def test_stream_and_batch_silver_tables_have_identical_columns(s3):
    bs.run(s3, BUCKET)
    ss.run(s3, BUCKET)
    b = pq.read_table(io.BytesIO(s3.objects[next(k for k in s3.objects if k.startswith("silver/readings_batch/"))])).schema
    s = pq.read_table(io.BytesIO(s3.objects[next(k for k in s3.objects if k.startswith("silver/readings_stream/"))])).schema
    assert [(f.name, str(f.type)) for f in b] == [(f.name, str(f.type)) for f in s]


def test_replayed_duplicates_are_removed(s3):
    put_stream(s3, stream_lines()[:50], "c")
    report = ss.run(s3, BUCKET)
    assert report["duplicates_removed"] == 50 and report["rows_out"] == 1000


def test_unreadable_lines_are_counted_and_skipped_not_fatal(s3):
    # the last line repeats a real reading, so it is a duplicate, not an unreadable line
    put_stream(s3, ["{not json", "[1, 2]", "", stream_lines()[0]], "junk")
    report = ss.run(s3, BUCKET)
    warn = next(c for c in report["checks"] if c["check"] == "no_unreadable_lines")
    assert report["status"] == "passed" and report["unreadable_lines"] == 2 and warn["severity"] == "warn"
    assert report["rows_out"] == 1000


def test_a_value_that_parses_but_is_wrong_still_fails_the_job(s3):
    bad = json.loads(stream_lines()[0])
    bad.update(torque_nm=9999.0, reading_id=999998)
    put_stream(s3, [json.dumps(bad)], "bad")
    with pytest.raises(ss.DataQualityError, match="torque_nm_in_range"):
        ss.run(s3, BUCKET)
    assert not [k for k in s3.objects if k.startswith("silver/readings_stream/")]
    reports = [k for k in s3.objects if k.startswith(ss.QUALITY_PREFIX)]
    assert len(reports) == 1 and json.loads(s3.objects[reports[0]])["status"] == "failed"


def test_a_message_with_a_missing_field_is_a_failed_check_not_a_crash(s3):
    bad = json.loads(stream_lines()[0])
    bad.update(reading_id=999997)
    del bad["torque_nm"]
    put_stream(s3, [json.dumps(bad)], "bad")
    with pytest.raises(ss.DataQualityError, match="sensor_values_present"):
        ss.run(s3, BUCKET)


def test_unknown_machine_is_a_warning_once_the_registry_exists(s3):
    bs.run(s3, BUCKET)                                  # writes silver/machines from the API
    bad = json.loads(stream_lines()[0])
    bad.update(machine_id="M999", reading_id=999999)
    put_stream(s3, [json.dumps(bad)], "unknown")
    report = ss.run(s3, BUCKET)
    warn = next(c for c in report["checks"] if c["check"] == "machine_id_known")
    assert report["status"] == "passed" and warn["failing_rows"] == 1 and warn["severity"] == "warn"


def test_machine_check_is_skipped_when_the_registry_is_not_there_yet(s3):
    report = ss.run(s3, BUCKET)
    check = next(c for c in report["checks"] if c["check"] == "machine_id_known")
    assert check["passed"] and "skipped" in check["note"]


def test_no_streamed_data_yet_succeeds_and_leaves_silver_alone():
    s3 = FakeS3()
    s3.put_object(BUCKET, "silver/readings_stream/event_date=2026-11-30/part-0.parquet", b"previous")
    report = ss.run(s3, BUCKET)
    assert report["status"] == "passed" and report["rows_out"] == 0 and "no streamed readings" in report["note"]
    assert s3.objects["silver/readings_stream/event_date=2026-11-30/part-0.parquet"] == b"previous"


def test_rerun_is_idempotent(s3):
    ss.run(s3, BUCKET)
    first = {k: v for k, v in s3.objects.items() if k.startswith("silver/")}
    ss.run(s3, BUCKET)
    assert {k: v for k, v in s3.objects.items() if k.startswith("silver/")} == first
