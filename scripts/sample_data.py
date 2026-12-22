#!/usr/bin/env python3
"""Build the demo inputs from the AI4I 2020 Predictive Maintenance dataset.

The Kaggle file has 10,000 rows, no timestamps and no machine identifiers.
This script:
  1. draws a sample whose failure ratio matches the full dataset,
  2. assigns SYNTHETIC machine IDs and timestamps (documented as such),
  3. splits the sample into a batch file and a stream file,
  4. creates three small synthetic reference tables,
  5. writes a manifest proving the total stays under the record cap.

Everything is seeded, so the same input always gives the same output.

Usage:
    python scripts/sample_data.py --input ai4i2020.csv --out data/sample
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

SEED = 42
RECORD_CAP = 10_000
N_READINGS = 9_000          # sampled sensor readings
N_STREAM = 1_000            # of those, replayed live through IoT Core
N_MACHINES = 20
PERIOD_START = pd.Timestamp("2026-11-01T00:00:00Z")
PERIOD_DAYS = 30

# Original Kaggle headers, kept as-is in the batch file (raw zone is raw).
RAW_COLUMNS = [
    "UDI", "Product ID", "Type", "Air temperature [K]", "Process temperature [K]",
    "Rotational speed [rpm]", "Torque [Nm]", "Tool wear [min]", "Machine failure",
    "TWF", "HDF", "PWF", "OSF", "RNF",
]

# Device-style names used in the stream payload. The schema difference
# between batch and stream is deliberate: Glue has to reconcile the two.
STREAM_NAMES = {
    "UDI": "reading_id",
    "Product ID": "product_id",
    "Type": "quality_tier",
    "Air temperature [K]": "air_temp_k",
    "Process temperature [K]": "process_temp_k",
    "Rotational speed [rpm]": "rotational_speed_rpm",
    "Torque [Nm]": "torque_nm",
    "Tool wear [min]": "tool_wear_min",
    "Machine failure": "machine_failure",
    "TWF": "twf", "HDF": "hdf", "PWF": "pwf", "OSF": "osf", "RNF": "rnf",
}

# Mirrors RULES in replay.py (a test keeps the two in step).
THRESHOLDS = [
    ("TOOL_WEAR_HIGH", "Tool wear at or above 200 minutes",
     "tool_wear_min >= 200", "warning", "Observed in data"),
    ("TORQUE_HIGH", "Torque above 60 Nm",
     "torque_nm > 60", "critical", "Observed in data"),
    ("RPM_HIGH", "Rotational speed above 2000 rpm",
     "rotational_speed_rpm > 2000", "warning", "Observed in data"),
    ("HEAT_DISSIPATION", "Small temperature gap with low speed",
     "process_temp_k - air_temp_k < 8.6 AND rotational_speed_rpm < 1380",
     "critical", "Dataset documentation, confirmed against data"),
    ("POWER_OUT_OF_RANGE", "Mechanical power below 3500 W or above 9000 W",
     "torque_nm * rotational_speed_rpm * 2 * pi / 60 < 3500 OR > 9000",
     "critical", "Dataset documentation, confirmed against data"),
    ("OVERSTRAIN", "Tool wear x torque above the limit for the quality tier",
     "tool_wear_min * torque_nm > 11000 (L) / 12000 (M) / 13000 (H)",
     "critical", "Dataset documentation, confirmed against data"),
]


def load_raw(path: str | Path) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig")   # file starts with a BOM
    missing = [c for c in RAW_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Input is missing expected columns: {missing}")
    return df[RAW_COLUMNS].copy()


def stratified_sample(df: pd.DataFrame, n: int, seed: int = SEED) -> pd.DataFrame:
    """Sample n rows keeping the failure share of df."""
    fail = df[df["Machine failure"] == 1]
    ok = df[df["Machine failure"] == 0]
    n_fail = round(n * len(fail) / len(df))
    parts = [fail.sample(n=n_fail, random_state=seed),
             ok.sample(n=n - n_fail, random_state=seed)]
    return pd.concat(parts).sample(frac=1, random_state=seed).reset_index(drop=True)


def split_batch_stream(sample: pd.DataFrame, n_stream: int, seed: int = SEED):
    """Stratified split so the stream also carries a realistic share of failures."""
    stream = stratified_sample(sample, n_stream, seed)
    batch = sample[~sample["UDI"].isin(stream["UDI"])].reset_index(drop=True)
    return batch, stream


def _iso(ts: pd.Series) -> pd.Series:
    return ts.dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def assign_machines_and_times(batch: pd.DataFrame, stream: pd.DataFrame, seed: int = SEED):
    """Synthetic machine IDs and timestamps. Batch rows take the earliest
    timestamps and stream rows the latest, so the live replay follows the history."""
    rng = np.random.default_rng(seed)
    n = len(batch) + len(stream)
    offsets = np.sort(rng.integers(0, PERIOD_DAYS * 86_400, size=n))
    times = PERIOD_START + pd.to_timedelta(offsets, unit="s")
    batch, stream = batch.copy(), stream.copy()
    batch["recorded_at"] = _iso(pd.Series(times[: len(batch)]).sample(frac=1, random_state=seed).reset_index(drop=True))
    stream["event_time"] = _iso(pd.Series(times[len(batch):]).sample(frac=1, random_state=seed).reset_index(drop=True))
    for frame in (batch, stream):
        frame["machine_id"] = [f"M{i:03d}" for i in rng.integers(1, N_MACHINES + 1, size=len(frame))]
    batch = batch.sort_values("recorded_at").reset_index(drop=True)
    stream = stream.sort_values("event_time").reset_index(drop=True)
    return batch, stream


def build_machines(seed: int = SEED) -> pd.DataFrame:
    rng = np.random.default_rng(seed + 1)
    ids = [f"M{i:03d}" for i in range(1, N_MACHINES + 1)]
    return pd.DataFrame({
        "machine_id": ids,
        "site": ["Plant-North" if i < N_MACHINES // 2 else "Plant-South" for i in range(N_MACHINES)],
        "line": [f"Line-{'ABCDE'[i // 4]}" for i in range(N_MACHINES)],
        "model": rng.choice(["Mill-X200", "Mill-X300"], size=N_MACHINES),
        "install_date": [str((pd.Timestamp("2015-01-01") + pd.Timedelta(days=int(d))).date())
                         for d in rng.integers(0, 365 * 8, size=N_MACHINES)],
    })


def build_maintenance_schedule(seed: int = SEED) -> pd.DataFrame:
    rng = np.random.default_rng(seed + 2)
    rows = []
    for m in range(1, N_MACHINES + 1):
        for _ in range(3):
            day = int(rng.integers(0, PERIOD_DAYS))
            rows.append({
                "machine_id": f"M{m:03d}",
                "scheduled_date": str((PERIOD_START + pd.Timedelta(days=day)).date()),
                "maintenance_type": str(rng.choice(["inspection", "tool_change", "calibration"])),
                "planned_downtime_hours": int(rng.choice([2, 4, 8])),
            })
    out = pd.DataFrame(rows).sort_values(["scheduled_date", "machine_id"]).reset_index(drop=True)
    out.insert(0, "schedule_id", [f"S{i:03d}" for i in range(1, len(out) + 1)])
    return out


def build_thresholds() -> pd.DataFrame:
    return pd.DataFrame(THRESHOLDS, columns=["rule_id", "description", "condition", "severity", "basis"])


def build_all(raw: pd.DataFrame, seed: int = SEED, n_readings: int = N_READINGS, n_stream: int = N_STREAM):
    sample = stratified_sample(raw, n_readings, seed)
    batch, stream = split_batch_stream(sample, n_stream, seed)
    batch, stream = assign_machines_and_times(batch, stream, seed)
    stream = stream.rename(columns=STREAM_NAMES)
    tables = {
        "readings_batch": batch,
        "readings_stream": stream,
        "machines": build_machines(seed),
        "maintenance_schedule": build_maintenance_schedule(seed),
        "alert_thresholds": build_thresholds(),
    }
    return tables


def build_manifest(raw: pd.DataFrame, tables: dict, seed: int) -> dict:
    counts = {name: int(len(df)) for name, df in tables.items()}
    total = sum(counts.values())
    sampled = pd.concat([tables["readings_batch"]["Machine failure"], tables["readings_stream"]["machine_failure"]])
    flags = pd.concat([
        tables["readings_batch"][["TWF", "HDF", "PWF", "OSF", "RNF"]],
        tables["readings_stream"][["twf", "hdf", "pwf", "osf", "rnf"]].set_axis(["TWF", "HDF", "PWF", "OSF", "RNF"], axis=1),
    ])
    any_flag = flags.sum(axis=1) > 0
    return {
        "seed": seed,
        "record_cap": RECORD_CAP,
        "records_per_table": counts,
        "total_records": total,
        "headroom": RECORD_CAP - total,
        "under_cap": total <= RECORD_CAP,
        "source_rows": int(len(raw)),
        "source_failure_rate": round(float(raw["Machine failure"].mean()), 4),
        "sample_failure_rate": round(float(sampled.mean()), 4),
        "sample_failures": int(sampled.sum()),
        "stream_failures": int(tables["readings_stream"]["machine_failure"].sum()),
        "data_quality_notes": {
            "mode_flag_but_no_failure": int((any_flag & (sampled.values == 0)).sum()),
            "failure_but_no_mode_flag": int((~any_flag & (sampled.values == 1)).sum()),
        },
        "synthetic_fields": ["machine_id", "recorded_at", "event_time",
                             "machines", "maintenance_schedule", "alert_thresholds"],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True, help="Path to ai4i2020.csv")
    ap.add_argument("--out", default="data/sample", help="Output folder")
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args()

    raw = load_raw(args.input)
    tables = build_all(raw, args.seed)
    manifest = build_manifest(raw, tables, args.seed)
    if not manifest["under_cap"]:
        raise SystemExit(f"Total of {manifest['total_records']} records exceeds the cap of {RECORD_CAP}")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_csv(out / f"{name}.csv", index=False)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))

    print(f"Wrote {len(tables)} tables to {out}/")
    for name, n in manifest["records_per_table"].items():
        print(f"  {name:22s}{n:>7,}")
    print(f"  {'TOTAL':22s}{manifest['total_records']:>7,}  (cap {RECORD_CAP:,}, headroom {manifest['headroom']:,})")
    print(f"Failure rate: source {manifest['source_failure_rate']:.2%}, sample {manifest['sample_failure_rate']:.2%}, "
          f"stream carries {manifest['stream_failures']} failures")


if __name__ == "__main__":
    main()
