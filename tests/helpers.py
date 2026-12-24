"""Shared test helpers: import paths, a fake S3, and the bronze inputs for both pipelines."""
import datetime as dt
import gzip
import io
import json
import sys
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in ("modules/glue-job/scripts", "scripts", "modules/source-api/src", "modules/api-extractor/src"):
    sys.path.insert(0, str(ROOT / sub))

import api_extractor  # noqa: E402
import maintenance_api  # noqa: E402
import replay  # noqa: E402

SAMPLE = ROOT / "data" / "sample"
BUCKET = "test-bucket"
API_BASE = "https://abc123.execute-api.eu-west-2.amazonaws.com"
EXTRACT_TIME = dt.datetime(2026, 12, 24, 10, 15, 0, tzinfo=dt.timezone.utc)


class FakeS3:
    """Just enough of the boto3 S3 client for the jobs."""

    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.encode()

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, Bucket, Prefix, ContinuationToken=None):
        return {"Contents": [{"Key": k} for k in sorted(self.objects) if k.startswith(Prefix)], "IsTruncated": False}

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)


def api_fetch(url):
    """Stands in for the network: hands the request to the real API code."""
    parsed = urllib.parse.urlparse(url)
    params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
    result = maintenance_api.handler({"rawPath": parsed.path, "queryStringParameters": params})
    assert result["statusCode"] == 200, result["body"]
    return json.loads(result["body"])


def stream_lines():
    return [json.dumps(r) for r in replay.read_rows(SAMPLE / "readings_stream.csv")]


def gz_blob(lines):
    return gzip.compress(("\n".join(lines) + "\n").encode())


def seed_batch_inputs(s3, now=EXTRACT_TIME):
    """Bronze inputs of the batch pipeline: the CSV file, the reference CSV, and an API extract."""
    s3.put_object(BUCKET, "bronze/readings_batch/readings_batch.csv", (SAMPLE / "readings_batch.csv").read_bytes())
    s3.put_object(BUCKET, "bronze/reference/alert_thresholds/alert_thresholds.csv",
                  (SAMPLE / "alert_thresholds.csv").read_bytes())
    api_extractor.extract(api_fetch, s3, BUCKET, API_BASE, now=now)


def seed_stream_inputs(s3):
    """Bronze inputs of the stream pipeline: two gzipped Firehose files."""
    lines = stream_lines()
    s3.put_object(BUCKET, "bronze/readings_stream/dt=2026-11-30/a.gz", gz_blob(lines[:600]))
    s3.put_object(BUCKET, "bronze/readings_stream/dt=2026-11-30/b.gz", gz_blob(lines[600:]))
