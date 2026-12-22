"""Glue Python shell job: bronze to silver (clean, merge, validate).

Reads the bronze layer (batch CSV with the original Kaggle headers, plus streamed
newline-delimited JSON from Firehose), reconciles the two schemas, removes
replayed duplicates, runs data quality checks, and writes typed Parquet to the
silver layer, partitioned by event date.

Quality checks marked "error" fail the job and nothing is written to silver.
Checks marked "warn" are reported but do not stop the run. Either way a JSON
report is written to quality/bronze_to_silver/.

Runs unchanged on a laptop (see tests/test_curate.py) and in Glue.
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

BATCH_PREFIX = "bronze/readings_batch/"
STREAM_PREFIX = "bronze/readings_stream/"
REFERENCE = {
    "machines": "bronze/reference/machines/",
    "maintenance_schedule": "bronze/reference/maintenance_schedule/",
    "alert_thresholds": "bronze/reference/alert_thresholds/",
}
SILVER_PREFIX = "silver/"
QUALITY_PREFIX = "quality/bronze_to_silver/"

# Batch files keep the original Kaggle headers; the stream uses device names.
BATCH_RENAME = {
    "UDI": "reading_id", "Product ID": "product_id", "Type": "quality_tier",
    "Air temperature [K]": "air_temp_k", "Process temperature [K]": "process_temp_k",
    "Rotational speed [rpm]": "rotational_speed_rpm", "Torque [Nm]": "torque_nm",
    "Tool wear [min]": "tool_wear_min", "Machine failure": "machine_failure",
    "TWF": "twf", "HDF": "hdf", "PWF": "pwf", "OSF": "osf", "RNF": "rnf",
    "recorded_at": "event_time",
}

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

OUTPUT_COLUMNS = [
    "reading_id", "machine_id", "event_time", "source", "product_id", "quality_tier",
    "air_temp_k", "process_temp_k", "rotational_speed_rpm", "torque_nm", "tool_wear_min",
    "temp_gap_k", "power_w", "wear_torque_strain",
    "machine_failure", "twf", "hdf", "pwf", "osf", "rnf", "label_inconsistent", "event_date",
]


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


# ── Readers ──
def read_batch(blobs: list) -> pd.DataFrame:
    frames = [pd.read_csv(io.BytesIO(b), encoding="utf-8-sig") for b in blobs]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True).rename(columns=BATCH_RENAME)
    df["source"] = "batch"
    return df


def read_stream(blobs: list) -> pd.DataFrame:
    records = []
    for blob in blobs:
        if blob[:2] == b"\x1f\x8b":          # gzip magic bytes
            blob = gzip.decompress(blob)
        for line in blob.decode("utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
    df = pd.DataFrame(records)
    if not df.empty:
        df["source"] = "stream"
    return df


# ── Transform ──
def unify(batch: pd.DataFrame, stream: pd.DataFrame):
    """Merge both sources into one frame. Returns (frame, duplicates_removed)."""
    df = pd.concat([f for f in (batch, stream) if not f.empty], ignore_index=True)
    df["event_time"] = pd.to_datetime(df["event_time"], utc=True, errors="coerce")
    for col in FLOAT_COLS + INT_COLS + FLAG_COLS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.sort_values(["event_time", "reading_id"], kind="mergesort")
    before = len(df)
    df = df.drop_duplicates(subset="reading_id", keep="first")   # streams are at-least-once
    return df.reset_index(drop=True), before - len(df)


def add_derived(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    # Deliberately NOT rounded. The dataset's failure flags depend on the raw
    # floating-point values at the boundary (e.g. a gap of exactly 8.6 K), and
    # the IoT rules use raw values too. Rounding here made Athena disagree.
    df["temp_gap_k"] = df["process_temp_k"] - df["air_temp_k"]
    df["power_w"] = df["torque_nm"] * df["rotational_speed_rpm"] * 2 * math.pi / 60
    df["wear_torque_strain"] = df["tool_wear_min"] * df["torque_nm"]
    any_mode = df[MODE_COLS].sum(axis=1) > 0
    df["label_inconsistent"] = any_mode != (df["machine_failure"] == 1)
    return df


# ── Data quality ──
def quality_checks(df: pd.DataFrame, machine_ids: set, duplicates_removed: int) -> list:
    checks = []

    def add(name, severity, failing, note=""):
        checks.append({"check": name, "severity": severity, "failing_rows": int(failing),
                       "passed": int(failing) == 0, "note": note})

    add("has_rows", "error", 0 if len(df) else 1)
    add("reading_id_present", "error", df["reading_id"].isna().sum())
    add("event_time_valid", "error", df["event_time"].isna().sum())
    add("machine_id_known", "error", (~df["machine_id"].isin(machine_ids)).sum(),
        "every reading must belong to a machine in the machines table")
    add("quality_tier_valid", "error", (~df["quality_tier"].isin(["L", "M", "H"])).sum())
    add("sensor_values_present", "error", df[SENSOR_COLS].isna().any(axis=1).sum())
    for col, (lo, hi) in RANGES.items():
        add(f"{col}_in_range", "error", ((df[col] < lo) | (df[col] > hi)).sum(), f"{lo} to {hi}")
    add("flags_are_binary", "error", (~df[FLAG_COLS].isin([0, 1])).any(axis=1).sum())
    add("labels_consistent", "warn", df["label_inconsistent"].sum(),
        "a failure-mode flag disagrees with machine_failure; kept and flagged")
    add("no_replayed_duplicates", "warn", duplicates_removed,
        "duplicate reading_ids dropped (stream delivery is at-least-once)")
    return checks


# ── Orchestration ──
def run(s3, bucket: str, now=None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    batch = read_batch([read_bytes(s3, bucket, k) for k in list_keys(s3, bucket, BATCH_PREFIX)])
    stream = read_stream([read_bytes(s3, bucket, k) for k in list_keys(s3, bucket, STREAM_PREFIX)])
    reference = {}
    for name, prefix in REFERENCE.items():
        keys = list_keys(s3, bucket, prefix)
        reference[name] = pd.concat([pd.read_csv(io.BytesIO(read_bytes(s3, bucket, k))) for k in keys],
                                    ignore_index=True)

    df, dupes = unify(batch, stream)
    df = add_derived(df)
    checks = quality_checks(df, set(reference["machines"]["machine_id"]), dupes)
    failed = [c for c in checks if c["severity"] == "error" and not c["passed"]]

    report = {
        "run_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows_batch": int(len(batch)), "rows_stream": int(len(stream)),
        "duplicates_removed": int(dupes), "rows_out": int(len(df)),
        "status": "failed" if failed else "passed",
        "checks": checks,
    }
    report_key = f"{QUALITY_PREFIX}run_{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    s3.put_object(Bucket=bucket, Key=report_key, Body=json.dumps(report, indent=2).encode("utf-8"))

    if failed:
        names = ", ".join(c["check"] for c in failed)
        raise DataQualityError(f"Data quality failed ({names}). Nothing written to silver. Report: {report_key}")

    # Everything passed: refresh the silver layer (full refresh; at scale this
    # becomes overwrite-by-partition or incremental).
    delete_prefix(s3, bucket, SILVER_PREFIX)
    df["event_date"] = df["event_time"].dt.strftime("%Y-%m-%d")
    df["event_time"] = df["event_time"].dt.tz_convert(None)           # naive UTC
    for col in INT_COLS + FLAG_COLS:
        df[col] = df[col].astype("int64")
    df["label_inconsistent"] = df["label_inconsistent"].astype(bool)
    df = df[OUTPUT_COLUMNS]
    for event_date, part in df.groupby("event_date"):
        write_parquet(s3, bucket, f"{SILVER_PREFIX}readings/event_date={event_date}/part-0.parquet",
                      part.drop(columns="event_date"))

    machines = reference["machines"].copy()
    machines["install_date"] = pd.to_datetime(machines["install_date"]).dt.date
    schedule = reference["maintenance_schedule"].copy()
    schedule["scheduled_date"] = pd.to_datetime(schedule["scheduled_date"]).dt.date
    write_parquet(s3, bucket, f"{SILVER_PREFIX}machines/part-0.parquet", machines)
    write_parquet(s3, bucket, f"{SILVER_PREFIX}maintenance_schedule/part-0.parquet", schedule)
    write_parquet(s3, bucket, f"{SILVER_PREFIX}alert_thresholds/part-0.parquet", reference["alert_thresholds"])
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
