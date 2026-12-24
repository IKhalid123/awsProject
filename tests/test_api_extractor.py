"""The API extractor, run against the real API handler (no network)."""
import datetime as dt
import io
import json
import sys
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "modules" / "source-api" / "src"))
sys.path.insert(0, str(ROOT / "modules" / "api-extractor" / "src"))
import api_extractor as ex  # noqa: E402
import maintenance_api as api  # noqa: E402

BASE = "https://abc123.execute-api.eu-west-2.amazonaws.com"
NOW = dt.datetime(2026, 12, 24, 10, 15, 0, tzinfo=dt.timezone.utc)


class FakeS3:
    def __init__(self):
        self.objects = {}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[Key] = Body


def api_fetch(url):
    """Stands in for the network: hands the request to the real API code."""
    parsed = urllib.parse.urlparse(url)
    params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
    result = api.handler({"rawPath": parsed.path, "queryStringParameters": params})
    assert result["statusCode"] == 200, result["body"]
    return json.loads(result["body"])


def lines(s3, key):
    return [json.loads(l) for l in s3.objects[key].decode().splitlines()]


def test_extracts_every_record_to_dated_bronze_files():
    s3 = FakeS3()
    summary = ex.extract(api_fetch, s3, "b", BASE, now=NOW)
    assert summary["machines"] == 20 and summary["work_orders"] == 60
    assert set(s3.objects) == {
        "bronze/api/machines/extract_date=2026-12-24/machines_20261224T101500Z.json",
        "bronze/api/work_orders/extract_date=2026-12-24/work_orders_20261224T101500Z.json"}
    orders = lines(s3, "bronze/api/work_orders/extract_date=2026-12-24/work_orders_20261224T101500Z.json")
    assert len(orders) == 60 and orders[0]["order_id"] == "W001"


def test_pages_are_followed_until_the_last_one():
    calls = []

    def counting(url):
        calls.append(url)
        return api_fetch(url)

    items = ex.fetch_all(counting, BASE, "/work-orders", page_size=25)
    assert len(items) == 60 and len(calls) == 3          # 25 + 25 + 10
    assert "page_token=25" in calls[1] and "page_token=50" in calls[2]


def test_a_new_extract_is_a_new_file_so_history_is_kept():
    s3 = FakeS3()
    ex.extract(api_fetch, s3, "b", BASE, now=NOW)
    ex.extract(api_fetch, s3, "b", BASE, now=NOW + dt.timedelta(hours=1))
    assert len([k for k in s3.objects if k.startswith("bronze/api/machines/")]) == 2


def test_an_empty_api_response_fails_the_extract():
    empty = lambda url: {"items": [], "next_page_token": None}
    with pytest.raises(ex.ExtractError, match="no records"):
        ex.extract(empty, FakeS3(), "b", BASE, now=NOW)


def test_an_api_that_repeats_a_page_token_is_stopped():
    loop = lambda url: {"items": [{"x": 1}], "next_page_token": "5"}
    with pytest.raises(ex.ExtractError, match="repeated page token"):
        ex.fetch_all(loop, BASE, "/machines")


def test_an_api_that_never_stops_is_stopped():
    counter = iter(range(1000))
    endless = lambda url: {"items": [{"x": 1}], "next_page_token": str(next(counter))}
    with pytest.raises(ex.ExtractError, match="more pages"):
        ex.fetch_all(endless, BASE, "/machines", max_pages=5)


def test_requests_are_signed_with_sigv4_for_api_gateway():
    from botocore.credentials import Credentials
    seen = {}

    def opener(request, timeout):
        seen["headers"] = {k.lower(): v for k, v in request.header_items()}
        seen["url"] = request.full_url
        return io.BytesIO(b'{"items": [], "next_page_token": null}')

    creds = Credentials("AKIDEXAMPLE", "secret", token="session-token")
    out = ex.signed_fetch(f"{BASE}/machines?limit=25", "eu-west-2", credentials=creds, opener=opener)
    assert out == {"items": [], "next_page_token": None}
    auth = seen["headers"]["authorization"]
    assert auth.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/") and "/eu-west-2/execute-api/aws4_request" in auth
    assert seen["headers"]["x-amz-security-token"] == "session-token"
    assert seen["url"].endswith("/machines?limit=25")
