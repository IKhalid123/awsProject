"""Glue Python shell job: STREAM pipeline, bronze to silver.

Reads the messages Firehose landed in bronze/readings_stream/ (gzipped,
newline-delimited JSON, delivered at least once), removes replayed duplicates,
runs data quality checks and writes Parquet to silver/readings_stream/,
partitioned by event date. It never touches the batch pipeline's silver tables.

A stream is messier than a file, so this job is deliberately more forgiving than
the batch job about one thing: a line that is not valid JSON is counted and
reported as a warning (and left out), instead of failing the whole run. Values that
parse but are wrong (a torque of 5000 Nm, say) are still errors that stop the job.

Checks marked "error" fail the job and nothing is written to silver. Checks marked
"warn" are reported but do not stop the run. A JSON report goes to
quality/stream_to_silver/ either way.

If bronze holds no streamed readings yet, the run reports that and finishes
successfully without changing silver.

Runs unchanged on a laptop (see tests/test_stream_to_silver.py) and in Glue.
Needs pandas and pyarrow (Glue: --library-set analytics).
"""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import math
import sys

import pandas as pd

STREAM_PREFIX = "bronze/readings_stream/"
SILVER_READINGS = "silver/readings_stream/"
MACHINES_KEY = "silver/machines/part-0.parquet"      # written by the batch pipeline, from the API
QUALITY_PREFIX = "quality/stream_to_silver/"

FLOAT_COLS = ["air_temp_k", "process_temp_k", "torque_nm"]
INT_COLS = ["reading_id", "rotational_speed_rpm", "tool_wear_min"]
FLAG_COLS = ["machine_failure", "twf", "hdf", "pwf", "osf", "rnf"]
MODE_COLS = ["twf", "hdf", "pwf", "osf", "rnf"]
SENSOR_COLS = FLOAT_COLS + ["rotational_speed_rpm", "tool_wear_min"]

# Wide plausibility limits, not process limits: they catch corrupt data.
RANGES = {
    "air_temp_k": (250, 350), "process_temp_k": (250, 350),
    "rotational_speed_rpm": (0, 5000), "torque_nm": (0, 200), "tool_wear_min": (0, 500),
}

# Same columns, in the same order, as the batch silver table, so the two can be merged in gold.
OUTPUT_COLUMNS = [
    "reading_id", "machine_id", "event_time", "source", "product_id", "quality_tier",
    "air_temp_k", "process_temp_k", "rotational_speed_rpm", "torque_nm", "tool_wear_min",
    "temp_gap_k", "power_w", "wear_torque_strain",
    "machine_failure", "twf", "hdf", "pwf", "osf", "rnf", "label_inconsistent", "event_date",
]
REQUIRED_FIELDS = ["reading_id", "machine_id", "event_time"] + SENSOR_COLS


class DataQualityError(Exception):
    pass


# ── S3 helpers (work with a boto3 client or the test fake) ──
def list_keys(s3, bucket: str, prefix: str) -> list:
    keys, token = [], None
    while True:
        kwargs = {"Bucket": bucket, "Prefix": prefix}
        if token:
            kwargs["ContinuationToken"] = token
        resp = s3.list_objects_v2(**kwargs)
        keys += [o["Key"] for o in resp.get("Contents", []) if not o["Key"].endswith("/")]
        if not resp.get("IsTruncated"):
            return keys
        token = resp["NextContinuationToken"]


def read_bytes(s3, bucket: str, key: str) -> bytes:
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()


def delete_prefix(s3, bucket: str, prefix: str) -> None:
    keys = list_keys(s3, bucket, prefix)
    for i in range(0, len(keys), 1000):
        s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]]})


def write_parquet(s3, bucket: str, key: str, df: pd.DataFrame) -> None:
    buf = io.BytesIO()
    # Athena reads millisecond or microsecond timestamps, not nanoseconds.
    df.to_parquet(buf, engine="pyarrow", index=False, compression="snappy",
                  coerce_timestamps="ms", allow_truncated_timestamps=True)
    s3.put_object(Bucket=bucket, Key=key, Body=buf.getvalue())


# ── Reader ──
def read_stream(blobs: list):
    """Returns (frame, unreadable_lines). Lines that are not a JSON object are counted, not fatal."""
    records, bad = [], 0
    for blob in blobs:
        if blob[:2] == b"\x1f\x8b":          # gzip magic bytes
            blob = gzip.decompress(blob)
        for line in blob.decode("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if isinstance(record, dict):
                records.append(record)
            else:
                bad += 1
    df = pd.DataFrame(records)
    if not df.empty:
        df["source"] = "stream"
    return df, bad


# ── Transform ──
def clean_readings(stream: pd.DataFrame):
    """Types, event time, and removal of replayed duplicates. Returns (frame, duplicates_removed)."""
    df = stream.copy()
    for col in REQUIRED_FIELDS + ["product_id", "quality_tier"] + FLAG_COLS:
        if col not in df.columns:
            df[col] = pd.NA                 # a missing field becomes a failing check, not a crash
    df["event_time"] = pd.to_datetime(df["event_time"], utc=True, errors="coerce")
    for col in FLOAT_COLS + INT_COLS + FLAG_COLS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.sort_values(["event_time", "reading_id"], kind="mergesort")
    before = len(df)
    df = df.drop_duplicates(subset="reading_id", keep="first")   # streams are at-least-once
    return df.reset_index(drop=True), before - len(df)


def add_derived(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    # Deliberately NOT rounded: the failure rules sit on floating-point boundaries (see the README).
    df["temp_gap_k"] = df["process_temp_k"] - df["air_temp_k"]
    df["power_w"] = df["torque_nm"] * df["rotational_speed_rpm"] * 2 * math.pi / 60
    df["wear_torque_strain"] = df["tool_wear_min"] * df["torque_nm"]
    any_mode = df[MODE_COLS].sum(axis=1) > 0
    df["label_inconsistent"] = any_mode != (df["machine_failure"] == 1)
    return df


# ── Data quality ──
def _add(checks, name, severity, failing, note=""):
    checks.append({"check": name, "severity": severity, "failing_rows": int(failing),
                   "passed": int(failing) == 0, "note": note})


def quality_checks(df: pd.DataFrame, machine_ids, duplicates_removed: int, unreadable_lines: int) -> list:
    checks = []
    _add(checks, "reading_id_present", "error", df["reading_id"].isna().sum())
    _add(checks, "event_time_valid", "error", df["event_time"].isna().sum())
    _add(checks, "machine_id_present", "error", (df["machine_id"].isna() | (df["machine_id"].astype(str).str.strip() == "")).sum())
    _add(checks, "quality_tier_valid", "error", (~df["quality_tier"].isin(["L", "M", "H"])).sum())
    _add(checks, "sensor_values_present", "error", df[SENSOR_COLS].isna().any(axis=1).sum())
    for col, (lo, hi) in RANGES.items():
        _add(checks, f"{col}_in_range", "error", ((df[col] < lo) | (df[col] > hi)).sum(), f"{lo} to {hi}")
    _add(checks, "flags_are_binary", "error", (~df[FLAG_COLS].isin([0, 1])).any(axis=1).sum())
    if machine_ids is None:
        _add(checks, "machine_id_known", "warn", 0, "skipped: the machine registry is not in silver yet (run the batch pipeline)")
    else:
        _add(checks, "machine_id_known", "warn", (~df["machine_id"].isin(machine_ids)).sum(),
             "machine not in the registry from the last API extract; kept and flagged")
    _add(checks, "labels_consistent", "warn", df["label_inconsistent"].sum(),
         "a failure-mode flag disagrees with machine_failure; kept and flagged")
    _add(checks, "no_replayed_duplicates", "warn", duplicates_removed,
         "duplicate reading_ids dropped (stream delivery is at-least-once)")
    _add(checks, "no_unreadable_lines", "warn", unreadable_lines,
         "lines that were not valid JSON were left out")
    return checks


def known_machines(s3, bucket: str):
    """Machine IDs from the registry the batch pipeline wrote to silver, or None if it is not there yet."""
    if MACHINES_KEY not in list_keys(s3, bucket, MACHINES_KEY):
        return None
    return set(pd.read_parquet(io.BytesIO(read_bytes(s3, bucket, MACHINES_KEY)))["machine_id"])


# ── Orchestration ──
def run(s3, bucket: str, now=None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    report_key = f"{QUALITY_PREFIX}run_{stamp}.json"

    stream, unreadable = read_stream([read_bytes(s3, bucket, k) for k in list_keys(s3, bucket, STREAM_PREFIX)])

    if stream.empty:
        report = {"run_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "passed", "rows_stream": 0,
                  "rows_out": 0, "duplicates_removed": 0, "unreadable_lines": int(unreadable),
                  "note": "no streamed readings in bronze yet; silver was not changed", "checks": []}
        s3.put_object(Bucket=bucket, Key=report_key, Body=json.dumps(report, indent=2).encode("utf-8"))
        return report

    df, dupes = clean_readings(stream)
    df = add_derived(df)
    checks = quality_checks(df, known_machines(s3, bucket), dupes, unreadable)
    failed = [c for c in checks if c["severity"] == "error" and not c["passed"]]

    report = {
        "run_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows_stream": int(len(stream)), "duplicates_removed": int(dupes), "unreadable_lines": int(unreadable),
        "rows_out": int(len(df)), "status": "failed" if failed else "passed", "checks": checks,
    }
    s3.put_object(Bucket=bucket, Key=report_key, Body=json.dumps(report, indent=2).encode("utf-8"))
    if failed:
        names = ", ".join(c["check"] for c in failed)
        raise DataQualityError(f"Data quality failed ({names}). Nothing written to silver. Report: {report_key}")

    delete_prefix(s3, bucket, SILVER_READINGS)          # full refresh of this pipeline's table only
    df["event_date"] = df["event_time"].dt.strftime("%Y-%m-%d")
    df["event_time"] = df["event_time"].dt.tz_convert(None)           # naive UTC
    for col in INT_COLS + FLAG_COLS:
        df[col] = df[col].astype("int64")
    df["label_inconsistent"] = df["label_inconsistent"].astype(bool)
    df = df[OUTPUT_COLUMNS]
    for event_date, part in df.groupby("event_date"):
        write_parquet(s3, bucket, f"{SILVER_READINGS}event_date={event_date}/part-0.parquet",
                      part.drop(columns="event_date"))
    return report


def main() -> None:
    import boto3
    from awsglue.utils import getResolvedOptions  # only exists inside Glue
    args = getResolvedOptions(sys.argv, ["BUCKET_NAME"])
    report = run(boto3.client("s3"), args["BUCKET_NAME"])
    print(json.dumps({k: v for k, v in report.items() if k != "checks"}, indent=2))
    for c in report["checks"]:
        if not c["passed"]:
            print(f"  {c['severity'].upper():5s} {c['check']}: {c['failing_rows']} rows")


if __name__ == "__main__":
    main()
