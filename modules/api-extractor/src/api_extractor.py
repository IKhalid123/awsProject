"""Lambda function: extract the maintenance API into the bronze layer.

This is the pipeline's second extraction method (the first is the CSV files; the
IoT stream is the third source). Step Functions runs it at the start of the batch
pipeline. It pages through each endpoint of the API and writes what it got, as
newline-delimited JSON, exactly as received:

    bronze/api/machines/extract_date=2026-12-24/machines_20261224T101500Z.json
    bronze/api/work_orders/extract_date=2026-12-24/work_orders_20261224T101500Z.json

Every run is a full extract and a new file, so bronze keeps the history of what
the API said and the bronze-to-silver job reads the latest one.

The API only accepts IAM-signed requests, so each call is signed with SigV4
using the function's own role. botocore ships with the Lambda Python runtime.

Environment: API_BASE_URL, BUCKET_NAME. AWS_REGION is set by Lambda.
"""
import datetime as dt
import json
import os
import urllib.parse
import urllib.request

ENTITIES = {"machines": "/machines", "work_orders": "/work-orders"}
BRONZE_PREFIX = "bronze/api/"
PAGE_SIZE = 25
MAX_PAGES = 50          # a guard against an API that never stops paging


class ExtractError(Exception):
    pass


def signed_fetch(url, region, credentials=None, opener=urllib.request.urlopen):
    """GET a URL on API Gateway with an IAM (SigV4) signature and return the parsed JSON."""
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session

    credentials = credentials or Session().get_credentials().get_frozen_credentials()
    request = AWSRequest(method="GET", url=url)
    SigV4Auth(credentials, "execute-api", region).add_auth(request)
    http_request = urllib.request.Request(url, headers=dict(request.headers.items()), method="GET")
    with opener(http_request, timeout=20) as response:
        return json.loads(response.read())


def fetch_all(fetch, base_url, path, page_size=PAGE_SIZE, max_pages=MAX_PAGES):
    """Follow next_page_token until the API says there are no more pages."""
    items, token, seen = [], None, set()
    for _ in range(max_pages):
        query = {"limit": str(page_size)}
        if token:
            query["page_token"] = token
        page = fetch(f"{base_url.rstrip('/')}{path}?{urllib.parse.urlencode(query)}")
        items += page["items"]
        token = page.get("next_page_token")
        if token is None:
            return items
        if token in seen:
            raise ExtractError(f"{path}: the API repeated page token {token}")
        seen.add(token)
    raise ExtractError(f"{path}: still more pages after {max_pages} pages")


def extract(fetch, s3, bucket, base_url, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    stamp, day = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y-%m-%d")
    summary = {"extract_date": day, "keys": []}
    for name, path in ENTITIES.items():
        items = fetch_all(fetch, base_url, path)
        if not items:
            raise ExtractError(f"{path}: the API returned no records")
        key = f"{BRONZE_PREFIX}{name}/extract_date={day}/{name}_{stamp}.json"
        body = "".join(json.dumps(item, sort_keys=True) + "\n" for item in items)
        s3.put_object(Bucket=bucket, Key=key, Body=body.encode("utf-8"), ContentType="application/x-ndjson")
        summary[name] = len(items)
        summary["keys"].append(key)
    return summary


def handler(event, context=None):
    import boto3
    region = os.environ["AWS_REGION"]
    summary = extract(lambda url: signed_fetch(url, region), boto3.client("s3"),
                      os.environ["BUCKET_NAME"], os.environ["API_BASE_URL"])
    print(json.dumps(summary))
    return summary
