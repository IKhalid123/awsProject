"""Glue Python shell job: silver to gold (business-ready tables).

Each SQL file under scripts/gold/ in S3 is a gold model: a SELECT over the silver
tables (and over gold tables built earlier in the same run). For every model this job drops the old gold table, clears its S3 folder,
and rebuilds it with Athena CTAS (CREATE TABLE AS SELECT), which writes Parquet
and registers the table in the Glue Data Catalog in one step.

    scripts/gold/01_failure_rate_by_torque_band.sql  ->  <gold database>.failure_rate_by_torque_band

Models are built in file-name order, so 00_fact_readings (which merges the stream
and batch silver tables into one conformed fact table) runs first and the business
tables after it read from it. Models refer to silver tables as ${database}.<table> and
to gold tables as ${gold_database}.<table>; the placeholders are replaced with the two
database names. A failed model fails the job. A report goes to
quality/silver_to_gold/.

Runs on a laptop against fakes (see tests/test_silver_to_gold.py) and in Glue.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time

MODELS_PREFIX = "scripts/gold/"
GOLD_PREFIX = "gold/"
REPORT_PREFIX = "quality/silver_to_gold/"


class GoldBuildError(Exception):
    pass


def table_name(key: str) -> str:
    """scripts/gold/01_failure_rate.sql -> failure_rate"""
    base = key.rsplit("/", 1)[-1]
    match = re.fullmatch(r"(?:\d+_)?([a-z0-9_]+)\.sql", base)
    if not match:
        raise GoldBuildError(f"Model file name must be lowercase letters, digits and underscores: {base}")
    return match.group(1)


def render(sql: str, silver_db: str, gold_db: str) -> str:
    return sql.replace("${database}", silver_db).replace("${gold_database}", gold_db).strip().rstrip(";")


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


def delete_prefix(s3, bucket: str, prefix: str) -> int:
    keys = list_keys(s3, bucket, prefix)
    for i in range(0, len(keys), 1000):
        s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in keys[i:i + 1000]]})
    return len(keys)


def run_query(athena, sql: str, workgroup: str, poll: float = 1.5, timeout: float = 300,
              sleep=time.sleep, clock=time.monotonic) -> None:
    qid = athena.start_query_execution(QueryString=sql, WorkGroup=workgroup)["QueryExecutionId"]
    deadline = clock() + timeout
    while True:
        status = athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]
        if status["State"] == "SUCCEEDED":
            return
        if status["State"] in ("FAILED", "CANCELLED"):
            raise GoldBuildError(f"Athena query {status['State'].lower()}: {status.get('StateChangeReason', 'no reason given')}\n{sql[:200]}")
        if clock() >= deadline:
            raise GoldBuildError(f"Athena query still running after {timeout:.0f} seconds:\n{sql[:200]}")
        sleep(poll)


def build_table(s3, athena, bucket, gold_db, workgroup, table, select_sql, **wait) -> None:
    location_prefix = f"{GOLD_PREFIX}{table}/"
    delete_prefix(s3, bucket, location_prefix)               # CTAS refuses a non-empty location
    run_query(athena, f"DROP TABLE IF EXISTS {gold_db}.{table}", workgroup, **wait)
    run_query(athena,
              f"CREATE TABLE {gold_db}.{table} WITH (format = 'PARQUET', "
              f"external_location = 's3://{bucket}/{location_prefix}') AS\n{select_sql}",
              workgroup, **wait)


def run(s3, athena, bucket, silver_db, gold_db, workgroup, now=None, **wait) -> dict:
    now = now or dt.datetime.now(dt.timezone.utc)
    models = sorted(k for k in list_keys(s3, bucket, MODELS_PREFIX) if k.endswith(".sql"))
    if not models:
        raise GoldBuildError(f"No gold models found under s3://{bucket}/{MODELS_PREFIX}")
    built, failed = [], None
    for key in models:
        table = table_name(key)
        sql = render(s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8"), silver_db, gold_db)
        try:
            build_table(s3, athena, bucket, gold_db, workgroup, table, sql, **wait)
            built.append(table)
        except GoldBuildError as err:
            failed = {"table": table, "error": str(err)}
            break
    report = {"run_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "failed" if failed else "passed",
              "tables_built": built, "failed": failed}
    s3.put_object(Bucket=bucket, Key=f"{REPORT_PREFIX}run_{now.strftime('%Y%m%dT%H%M%SZ')}.json",
                  Body=json.dumps(report, indent=2).encode("utf-8"))
    if failed:
        raise GoldBuildError(f"Gold build failed on {failed['table']}: {failed['error']}")
    return report


def main() -> None:
    import boto3
    from awsglue.utils import getResolvedOptions  # only exists inside Glue
    args = getResolvedOptions(sys.argv, ["BUCKET_NAME", "SILVER_DATABASE", "GOLD_DATABASE", "WORKGROUP"])
    report = run(boto3.client("s3"), boto3.client("athena"), args["BUCKET_NAME"],
                 args["SILVER_DATABASE"], args["GOLD_DATABASE"], args["WORKGROUP"])
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
