#!/usr/bin/env python3
"""Start the Step Functions pipeline and wait for it to finish (CI smoke test).

Exits 0 only if the execution SUCCEEDED, so the Jenkins stage fails when the
pipeline, including its data quality checks, fails.

Usage:
    python scripts/run_pipeline.py --state-machine-arn <arn> --region eu-west-2 --profile <sso_profile>

    # run the batch pipeline without it starting gold afterwards (the CI smoke test then runs gold once):
    python scripts/run_pipeline.py --state-machine-arn <arn> --input '{"trigger_gold": false}'
"""
from __future__ import annotations

import argparse
import json
import sys
import time


def wait_for_execution(client, arn: str, timeout: float = 900, poll: float = 10,
                       sleep=time.sleep, clock=time.monotonic) -> dict:
    deadline = clock() + timeout
    while True:
        desc = client.describe_execution(executionArn=arn)
        if desc["status"] != "RUNNING":
            return desc
        if clock() >= deadline:
            raise TimeoutError(f"Execution still running after {timeout:.0f} seconds: {arn}")
        sleep(poll)


def main() -> None:
    import boto3
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--state-machine-arn", required=True)
    ap.add_argument("--region", default="eu-west-2")
    ap.add_argument("--profile")
    ap.add_argument("--timeout", type=float, default=900)
    ap.add_argument("--input", default="{}", help="JSON input for the execution")
    args = ap.parse_args()
    try:
        json.loads(args.input)
    except ValueError as err:
        sys.exit(f"--input is not valid JSON: {err}")

    client = boto3.Session(profile_name=args.profile, region_name=args.region).client("stepfunctions")
    arn = client.start_execution(stateMachineArn=args.state_machine_arn, input=args.input)["executionArn"]
    print(f"Started {arn}")
    try:
        desc = wait_for_execution(client, arn, args.timeout)
    except TimeoutError as err:
        print(err)
        sys.exit(1)
    print(f"Status: {desc['status']}")
    if desc["status"] != "SUCCEEDED":
        print(f"Error: {desc.get('error')}\nCause: {desc.get('cause')}")
        sys.exit(1)


if __name__ == "__main__":
    main()
