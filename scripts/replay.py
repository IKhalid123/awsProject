#!/usr/bin/env python3
"""Replay sensor readings into AWS IoT Core as if live machines were reporting.

Each row of readings_stream.csv becomes one JSON message published to
    factory/<machine_id>/telemetry
at a controlled rate. An IoT rule (defined in Terraform) routes the messages
to Firehose and to the threshold alerts.

By default this publishes over HTTPS using your normal AWS credentials
(SSO profile). Real devices would use X.509 certificates over MQTT; that is
a talking point, not something this demo exercises.

Needs IAM permissions: iot:DescribeEndpoint and iot:Publish.

Examples:
    python scripts/replay.py --dry-run
    python scripts/replay.py --profile ismaeel_sso_session --region eu-west-2 --rate 20
    python scripts/replay.py --limit 50 --rate 5
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import time
from pathlib import Path

DEFAULT_FILE = "data/sample/readings_stream.csv"
TOPIC_TEMPLATE = "factory/{machine_id}/telemetry"

INT_FIELDS = {"reading_id", "rotational_speed_rpm", "tool_wear_min",
              "machine_failure", "twf", "hdf", "pwf", "osf", "rnf"}
FLOAT_FIELDS = {"air_temp_k", "process_temp_k", "torque_nm"}

OVERSTRAIN_LIMITS = {"L": 11_000, "M": 12_000, "H": 13_000}


def power_w(p: dict) -> float:
    return p["torque_nm"] * p["rotational_speed_rpm"] * 2 * math.pi / 60


# Same logic as the IoT rule SQL and as alert_thresholds.csv.
RULES = {
    "TOOL_WEAR_HIGH": lambda p: p["tool_wear_min"] >= 200,
    "TORQUE_HIGH": lambda p: p["torque_nm"] > 60,
    "RPM_HIGH": lambda p: p["rotational_speed_rpm"] > 2000,
    "HEAT_DISSIPATION": lambda p: (p["process_temp_k"] - p["air_temp_k"]) < 8.6
                                  and p["rotational_speed_rpm"] < 1380,
    "POWER_OUT_OF_RANGE": lambda p: power_w(p) < 3500 or power_w(p) > 9000,
    "OVERSTRAIN": lambda p: p["tool_wear_min"] * p["torque_nm"] > OVERSTRAIN_LIMITS[p["quality_tier"]],
}


def breached_rules(payload: dict) -> list[str]:
    return [name for name, rule in RULES.items() if rule(payload)]


def build_payload(row: dict) -> dict:
    payload = {}
    for key, value in row.items():
        if key in INT_FIELDS:
            payload[key] = int(value)
        elif key in FLOAT_FIELDS:
            payload[key] = float(value)
        else:
            payload[key] = value
    return payload


def read_rows(path: str | Path, limit: int | None = None) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rows = [build_payload(r) for r in csv.DictReader(fh)]
    rows.sort(key=lambda p: p["event_time"])
    return rows[:limit] if limit else rows


def publish_all(client, rows: list[dict], rate: float, sleep=time.sleep, clock=time.monotonic) -> int:
    """Publish rows at `rate` messages per second. `client` needs a boto3
    iot-data style publish(topic=, qos=, payload=) method."""
    interval = 1.0 / rate
    start = clock()
    for i, payload in enumerate(rows):
        client.publish(topic=TOPIC_TEMPLATE.format(machine_id=payload["machine_id"]),
                       qos=1, payload=json.dumps(payload).encode("utf-8"))
        wait = start + (i + 1) * interval - clock()
        if wait > 0:
            sleep(wait)
        if (i + 1) % 100 == 0:
            print(f"  published {i + 1}/{len(rows)}")
    return len(rows)


def make_client(region: str | None, profile: str | None, endpoint: str | None):
    import boto3  # imported here so --dry-run works without AWS set up
    session = boto3.Session(profile_name=profile, region_name=region)
    if not endpoint:
        address = session.client("iot").describe_endpoint(endpointType="iot:Data-ATS")["endpointAddress"]
        endpoint = f"https://{address}"
    return session.client("iot-data", endpoint_url=endpoint)


def summarise(rows: list[dict], rate: float) -> None:
    alerts = {name: 0 for name in RULES}
    any_alert = 0
    for p in rows:
        hit = breached_rules(p)
        any_alert += bool(hit)
        for name in hit:
            alerts[name] += 1
    machines = len({p["machine_id"] for p in rows})
    print(f"{len(rows):,} messages from {machines} machines, "
          f"{rows[0]['event_time']} to {rows[-1]['event_time']}")
    print(f"At {rate:g} msg/s the replay takes about {len(rows) / rate:.0f} seconds")
    print(f"{any_alert} messages ({any_alert / len(rows):.0%}) breach at least one rule; "
          f"{sum(p['machine_failure'] for p in rows)} are labelled failures")
    for name, n in alerts.items():
        print(f"  {name:20s}{n:>5}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", default=DEFAULT_FILE)
    ap.add_argument("--rate", type=float, default=20.0, help="messages per second (default 20)")
    ap.add_argument("--limit", type=int, help="only send the first N messages")
    ap.add_argument("--region")
    ap.add_argument("--profile")
    ap.add_argument("--endpoint", help="IoT data endpoint URL (skips DescribeEndpoint)")
    ap.add_argument("--dry-run", action="store_true", help="show what would be sent, send nothing")
    args = ap.parse_args()
    if args.rate <= 0:
        ap.error("--rate must be positive")

    rows = read_rows(args.file, args.limit)
    if not rows:
        raise SystemExit("No rows to send")
    print("First message:", json.dumps(rows[0]))
    summarise(rows, args.rate)
    if args.dry_run:
        print("Dry run, nothing sent.")
        return

    client = make_client(args.region, args.profile, args.endpoint)
    sent = publish_all(client, rows, args.rate)
    print(f"Done, published {sent} messages.")


if __name__ == "__main__":
    main()
