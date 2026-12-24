#!/usr/bin/env python3
"""Build the fake data the maintenance API serves.

The API is the second extraction source: a machine registry and a list of
maintenance work orders, as a real maintenance system (CMMS) might expose. The
data is SYNTHETIC. It is seeded from data/sample/machines.csv and
data/sample/maintenance_schedule.csv so machine IDs and dates line up with the
sensor readings, then extended with a few extra fields.

The output is committed (modules/source-api/data/*.json) and packaged into the
API Lambda by Terraform, so deploying never needs this script. Run it only to
regenerate the data:

    python scripts/generate_api_data.py
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "data" / "sample"
OUT = ROOT / "modules" / "source-api" / "data"
SEED = 42

TECHNICIANS = ["T01", "T02", "T03", "T04", "T05"]
STATUSES = ["completed", "deferred", "cancelled"]
STATUS_WEIGHTS = [85, 10, 5]


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def build_machines(rows: list[dict], rng: random.Random) -> list[dict]:
    machines = []
    for row in rows:
        machines.append({
            "machine_id": row["machine_id"],
            "site": row["site"],
            "line": row["line"],
            "model": row["model"],
            "install_date": row["install_date"],
            "criticality": rng.choice(["high", "medium", "low"]),
        })
    return machines


def build_work_orders(rows: list[dict], rng: random.Random) -> list[dict]:
    orders = []
    for i, row in enumerate(rows, start=1):
        priority = "low" if row["maintenance_type"] == "inspection" else "medium"
        if rng.random() < 0.10:
            priority = "high"
        orders.append({
            "order_id": f"W{i:03d}",
            "machine_id": row["machine_id"],
            "scheduled_date": row["scheduled_date"],
            "maintenance_type": row["maintenance_type"],
            "planned_downtime_hours": int(row["planned_downtime_hours"]),
            "priority": priority,
            "technician": rng.choice(TECHNICIANS),
            "status": rng.choices(STATUSES, weights=STATUS_WEIGHTS)[0],
        })
    return orders


def build(sample_dir: Path = SAMPLE, seed: int = SEED) -> dict:
    rng = random.Random(seed)
    machines = build_machines(read_csv(sample_dir / "machines.csv"), rng)
    orders = build_work_orders(read_csv(sample_dir / "maintenance_schedule.csv"), rng)
    return {"machines": machines, "work_orders": orders}


def main() -> None:
    data = build()
    OUT.mkdir(parents=True, exist_ok=True)
    for name, rows in data.items():
        (OUT / f"{name}.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {len(rows):3d} {name} to {OUT / (name + '.json')}")


if __name__ == "__main__":
    main()
