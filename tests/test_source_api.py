"""The fake maintenance API and the data it serves."""
import csv
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "modules" / "source-api" / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import generate_api_data as gen  # noqa: E402
import maintenance_api as api  # noqa: E402

DATA = ROOT / "modules" / "source-api" / "data"


def call(path, **params):
    result = api.handler({"rawPath": path, "queryStringParameters": params or None})
    return result["statusCode"], json.loads(result["body"])


def read_all(path, limit):
    items, token = [], None
    while True:
        params = {"limit": str(limit)}
        if token:
            params["page_token"] = token
        status, body = call(path, **params)
        assert status == 200
        items += body["items"]
        token = body["next_page_token"]
        if token is None:
            return items, body


def test_packaged_data_matches_the_generator():
    """If someone edits the sample CSVs, the committed JSON must be regenerated."""
    fresh = gen.build()
    assert json.loads((DATA / "machines.json").read_text()) == fresh["machines"]
    assert json.loads((DATA / "work_orders.json").read_text()) == fresh["work_orders"]


def test_record_counts_match_the_manifest_and_stay_under_the_cap():
    manifest = json.loads((ROOT / "data" / "sample" / "manifest.json").read_text())["records_per_table"]
    machines, _ = read_all("/machines", 100)
    orders, _ = read_all("/work-orders", 100)
    assert len(machines) == manifest["machines"] == 20
    assert len(orders) == manifest["maintenance_schedule"] == 60
    total = manifest["readings_batch"] + manifest["readings_stream"] + manifest["alert_thresholds"] + len(machines) + len(orders)
    assert total <= 10_000


@pytest.mark.parametrize("path", ["/machines", "/work-orders"])
@pytest.mark.parametrize("limit", [1, 7, 25, 100])
def test_pagination_returns_every_record_once(path, limit):
    items, last = read_all(path, limit)
    assert len(items) == last["total"]
    key = "machine_id" if path == "/machines" else "order_id"
    assert len({i[key] for i in items}) == len(items)


def test_last_page_has_no_next_token_and_first_page_has_one():
    _, first = call("/work-orders", limit="25")
    assert first["next_page_token"] == "25" and first["count"] == 25
    _, last = call("/work-orders", limit="25", page_token="50")
    assert last["next_page_token"] is None and last["count"] == 10


def test_default_page_size_and_empty_page_past_the_end():
    _, body = call("/machines")
    assert body["count"] == 20 and body["next_page_token"] is None
    _, past = call("/machines", page_token="500")
    assert past["items"] == [] and past["next_page_token"] is None


@pytest.mark.parametrize("params", [{"limit": "0"}, {"limit": "101"}, {"limit": "abc"}, {"page_token": "-1"}, {"page_token": "x"}])
def test_bad_parameters_are_rejected(params):
    assert call("/machines", **params)[0] == 400


def test_unknown_endpoint_is_404():
    assert call("/secrets")[0] == 404


def test_every_work_order_belongs_to_a_known_machine_with_valid_values():
    machines, _ = read_all("/machines", 100)
    orders, _ = read_all("/work-orders", 100)
    ids = {m["machine_id"] for m in machines}
    assert all(o["machine_id"] in ids for o in orders)
    assert {o["status"] for o in orders} <= {"completed", "deferred", "cancelled"}
    assert {o["priority"] for o in orders} <= {"low", "medium", "high"}
    assert {m["criticality"] for m in machines} <= {"high", "medium", "low"}


def test_machine_ids_match_the_ids_in_the_sensor_readings():
    with (ROOT / "data" / "sample" / "readings_batch.csv").open(newline="") as f:
        used = {row["machine_id"] for row in csv.DictReader(f)}
    machines, _ = read_all("/machines", 100)
    assert used <= {m["machine_id"] for m in machines}
