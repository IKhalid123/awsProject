#!/usr/bin/env python3
"""Count what Firehose has landed in S3 and reconcile it with what was sent.

Usage:
    python scripts/check_landed.py --bucket <bucket> --profile <sso_profile> --region eu-west-2
Expect 1,000 records, 34 failures and 20 machines after a full replay.
"""
from __future__ import annotations

import argparse
import gzip
import json

PREFIX = "bronze/readings_stream/"


def summarise(blobs: list[bytes]) -> dict:
    """blobs: raw bytes of each gzipped, newline-delimited JSON object."""
    ids, machines, failures, bad = set(), set(), 0, 0
    total = 0
    for blob in blobs:
        for line in gzip.decompress(blob).decode("utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                bad += 1
                continue
            total += 1
            ids.add(rec["reading_id"])
            machines.add(rec["machine_id"])
            failures += rec["machine_failure"]
    return {"records": total, "unique_reading_ids": len(ids), "machines": len(machines),
            "failures": failures, "unparseable_lines": bad}


def main() -> None:
    import boto3
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--profile")
    ap.add_argument("--region", default="eu-west-2")
    args = ap.parse_args()

    s3 = boto3.Session(profile_name=args.profile, region_name=args.region).client("s3")
    keys = [o["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=args.bucket, Prefix=PREFIX)
            for o in page.get("Contents", [])]
    print(f"{len(keys)} files under {PREFIX}")
    blobs = [s3.get_object(Bucket=args.bucket, Key=k)["Body"].read() for k in keys]
    result = summarise(blobs)
    for k, v in result.items():
        print(f"  {k:20s}{v:>6}")
    if result["records"] != result["unique_reading_ids"]:
        print("Note: more records than unique IDs, so some readings were sent more than once (e.g. replay run twice).")


if __name__ == "__main__":
    main()
