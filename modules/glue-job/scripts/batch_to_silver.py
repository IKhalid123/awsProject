"""Glue Python shell job: BATCH pipeline, bronze to silver.

Reads everything the batch pipeline extracted:
  * bronze/readings_batch/         CSV file with the original Kaggle headers   (extraction method 1: files)
  * bronze/api/machines/           JSON from the maintenance API               (extraction method 2: API)
  * bronze/api/work_orders/        JSON from the maintenance API
  * bronze/reference/alert_thresholds/   CSV reference table

It renames and types the columns, removes duplicate readings, runs data quality
checks, and writes Parquet to silver:
  silver/readings_batch/event_date=YYYY-MM-DD/    silver/machines/
  silver/work_orders/                              silver/alert_thresholds/

For the API data the newest extract is used (every extract is a full copy; older
ones stay in bronze as history).

Checks marked "error" fail the job and nothing is written to silver. Checks marked
"warn" are reported but do not stop the run. Either way a JSON report is written
to quality/batch_to_silver/. This job never touches the stream's silver table.

Runs unchanged on a laptop (see tests/test_batch_to_silver.py) and in Glue.
Needs pandas and pyarrow (Glue: --library-set analytics).
"""
from __future__ import annotations

import datetime as dt
import io
import json
import math
import sys

import pandas as pd

BATCH_PREFIX = "bronze/readings_batch/"
API_MACHINES_PREFIX = "bronze/api/machines/"
API_WORK_ORDERS_PREFIX = "bronze/api/work_orders/"
THRESHOLDS_PREFIX = "bronze/reference/alert_thresholds/"
SILVER_READINGS = "silver/readings_batch/"
SILVER_OWN_PREFIXES = [SILVER_READINGS, "silver/machines/", "silver/work_orders/", "silver/alert_thresholds/"]
# Left behind by the earlier single-pipeline layout. Cleared so nothing stale is read by mistake.
LEGACY_PREFIXES = ["silver/readings/", "silver/maintenance_schedule/"]
QUALITY_PREFIX = "quality/batch_to_silver/"

# Batch files keep the original Kaggle headers.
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

MACHINE_COLUMNS = ["machine_id", "site", "line", "model", "install_date", "criticality"]
WORK_ORDER_COLUMNS = ["order_id", "machine_id", "scheduled_date", "maintenance_type",
                      "planned_downtime_hours", "priority", "technician", "status"]
WORK_ORDER_STATUSES = {"completed", "deferred", "cancelled", "scheduled", "in_progress"}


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


def read_json_lines(blob: bytes, columns: list) -> pd.DataFrame:
    """Newline-delimited JSON from the API extractor. Values stay as received (dates stay text)."""
    records = [json.loads(line) for line in blob.decode("utf-8").splitlines() if line.strip()]
    return pd.DataFrame(records, columns=columns) if records else pd.DataFrame(columns=columns)


def newest(keys: list):
    """Extract files are named .../extract_date=YYYY-MM-DD/name_YYYYMMDDTHHMMSSZ.json, so the last one sorted is the newest."""
    return max(keys) if keys else None


# ── Transform ──
def clean_readings(batch: pd.DataFrame):
    """Types, event time, and removal of duplicate reading_ids. Returns (frame, duplicates_removed)."""
    df = batch.copy()
    df["event_time"] = pd.to_datetime(df["event_time"], utc=True, errors="coerce")
    for col in FLOAT_COLS + INT_COLS + FLAG_COLS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.sort_values(["event_time", "reading_id"], kind="mergesort")
    before = len(df)
    df = df.drop_duplicates(subset="reading_id", keep="first")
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
def _add(checks, name, severity, failing, note=""):
    checks.append({"check": name, "severity": severity, "failing_rows": int(failing),
                   "passed": int(failing) == 0, "note": note})


def reading_checks(df: pd.DataFrame, machine_ids: set, duplicates_removed: int) -> list:
    checks = []
    _add(checks, "has_rows", "error", 0 if len(df) else 1)
    _add(checks, "reading_id_present", "error", df["reading_id"].isna().sum())
    _add(checks, "event_time_valid", "error", df["event_time"].isna().sum())
    _add(checks, "machine_id_known", "error", (~df["machine_id"].isin(machine_ids)).sum(),
         "every reading must belong to a machine in the API's machine registry")
    _add(checks, "quality_tier_valid", "error", (~df["quality_tier"].isin(["L", "M", "H"])).sum())
    _add(checks, "sensor_values_present", "error", df[SENSOR_COLS].isna().any(axis=1).sum())
    for col, (lo, hi) in RANGES.items():
        _add(checks, f"{col}_in_range", "error", ((df[col] < lo) | (df[col] > hi)).sum(), f"{lo} to {hi}")
    _add(checks, "flags_are_binary", "error", (~df[FLAG_COLS].isin([0, 1])).any(axis=1).sum())
    _add(checks, "labels_consistent", "warn", df["label_inconsistent"].sum(),
         "a failure-mode flag disagrees with machine_failure; kept and flagged")
    _add(checks, "no_duplicate_readings", "warn", duplicates_removed, "duplicate reading_ids dropped")
    return checks


def reference_checks(machines: pd.DataFrame, orders: pd.DataFrame, thresholds: pd.DataFrame) -> list:
    checks = []
    _add(checks, "api_machines_present", "error", 0 if len(machines) else 1)
    _add(checks, "api_work_orders_present", "error", 0 if len(orders) else 1)
    _add(checks, "machine_id_unique", "error", machines["machine_id"].duplicated().sum())
    _add(checks, "machine_fields_present", "error",
         machines[["machine_id", "site", "line", "model"]].isna().any(axis=1).sum())
    _add(checks, "install_date_valid", "error", pd.to_datetime(machines["install_date"], errors="coerce").isna().sum())
    _add(checks, "work_order_id_unique", "error", orders["order_id"].duplicated().sum())
    _add(checks, "work_order_machine_known", "error", (~orders["machine_id"].isin(set(machines["machine_id"]))).sum(),
         "every work order must belong to a machine in the registry")
    _add(checks, "scheduled_date_valid", "error", pd.to_datetime(orders["scheduled_date"], errors="coerce").isna().sum())
    _add(checks, "downtime_hours_positive", "warn",
         (pd.to_numeric(orders["planned_downtime_hours"], errors="coerce").fillna(0) <= 0).sum())
    _add(checks, "work_order_status_known", "warn", (~orders["status"].isin(WORK_ORDER_STATUSES)).sum())
    _add(checks, "thresholds_present", "error", 0 if len(thresholds) else 1)
    return checks


# ── Orchestration ──
def run(s3, bucket: str, now=None) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    report_key = f"{QUALITY_PREFIX}run_{stamp}.json"

    def finish(report, failed):
        s3.put_object(Bucket=bucket, Key=report_key, Body=json.dumps(report, indent=2).encode("utf-8"))
        if failed:
            names = ", ".join(c["check"] for c in failed)
            raise DataQualityError(f"Data quality failed ({names}). Nothing written to silver. Report: {report_key}")

    machines_key = newest(list_keys(s3, bucket, API_MACHINES_PREFIX))
    orders_key = newest(list_keys(s3, bucket, API_WORK_ORDERS_PREFIX))
    if not machines_key or not orders_key:
        checks = []
        _add(checks, "api_extract_present", "error", 1,
             "no API extract under bronze/api/: the extractor has not run (or failed)")
        report = {"run_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "failed", "rows_out": 0,
                  "duplicates_removed": 0, "checks": checks}
        finish(report, checks)

    batch = read_batch([read_bytes(s3, bucket, k) for k in list_keys(s3, bucket, BATCH_PREFIX)])
    machines = read_json_lines(read_bytes(s3, bucket, machines_key), MACHINE_COLUMNS)
    orders = read_json_lines(read_bytes(s3, bucket, orders_key), WORK_ORDER_COLUMNS)
    threshold_frames = [pd.read_csv(io.BytesIO(read_bytes(s3, bucket, k)))
                        for k in list_keys(s3, bucket, THRESHOLDS_PREFIX)]
    thresholds = pd.concat(threshold_frames, ignore_index=True) if threshold_frames else pd.DataFrame()

    if batch.empty:
        checks = []
        _add(checks, "has_rows", "error", 1, "no batch readings found under bronze/readings_batch/")
        finish({"run_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "failed", "rows_out": 0,
                "duplicates_removed": 0, "checks": checks}, checks)

    df, dupes = clean_readings(batch)
    df = add_derived(df)
    checks = reference_checks(machines, orders, thresholds) + reading_checks(df, set(machines["machine_id"]), dupes)
    failed = [c for c in checks if c["severity"] == "error" and not c["passed"]]

    report = {
        "run_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "rows_batch": int(len(batch)), "machines": int(len(machines)), "work_orders": int(len(orders)),
        "api_extracts": {"machines": machines_key, "work_orders": orders_key},
        "duplicates_removed": int(dupes), "rows_out": int(len(df)),
        "status": "failed" if failed else "passed",
        "checks": checks,
    }
    finish(report, failed)

    # Everything passed: refresh this pipeline's silver tables (a full refresh;
    # at scale this becomes overwrite-by-partition or incremental).
    for prefix in SILVER_OWN_PREFIXES + LEGACY_PREFIXES:
        delete_prefix(s3, bucket, prefix)
    df["event_date"] = df["event_time"].dt.strftime("%Y-%m-%d")
    df["event_time"] = df["event_time"].dt.tz_convert(None)           # naive UTC
    for col in INT_COLS + FLAG_COLS:
        df[col] = df[col].astype("int64")
    df["label_inconsistent"] = df["label_inconsistent"].astype(bool)
    df = df[OUTPUT_COLUMNS]
    for event_date, part in df.groupby("event_date"):
        write_parquet(s3, bucket, f"{SILVER_READINGS}event_date={event_date}/part-0.parquet",
                      part.drop(columns="event_date"))

    machines = machines.copy()
    machines["install_date"] = pd.to_datetime(machines["install_date"]).dt.date
    orders = orders.copy()
    orders["scheduled_date"] = pd.to_datetime(orders["scheduled_date"]).dt.date
    orders["planned_downtime_hours"] = pd.to_numeric(orders["planned_downtime_hours"]).astype("int64")
    write_parquet(s3, bucket, "silver/machines/part-0.parquet", machines)
    write_parquet(s3, bucket, "silver/work_orders/part-0.parquet", orders)
    write_parquet(s3, bucket, "silver/alert_thresholds/part-0.parquet", thresholds)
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
