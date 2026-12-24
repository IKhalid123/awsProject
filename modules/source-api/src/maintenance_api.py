"""The maintenance API: a small, fake CMMS (maintenance management system).

Runs as an AWS Lambda function behind an API Gateway HTTP API. It is the second
extraction source of the pipeline, next to the CSV files and the IoT stream.

    GET /machines       the machine registry
    GET /work-orders    maintenance work orders

Both endpoints are paginated, like a real API:

    GET /work-orders?limit=25&page_token=25
    -> {"items": [...], "count": 25, "total": 60, "next_page_token": "50"}

next_page_token is null on the last page. The data is synthetic and is packaged
with the function (machines.json, work_orders.json). API Gateway only lets
signed (IAM) callers reach this function, so the code does no authentication.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROUTES = {"/machines": "machines", "/work-orders": "work_orders"}
DEFAULT_LIMIT = 25
MAX_LIMIT = 100

_cache = {}


def _load(name):
    if name not in _cache:
        # Packaged next to the code in Lambda; in the repo the data lives in ../data.
        path = next(p for p in (HERE / f"{name}.json", HERE.parent / "data" / f"{name}.json") if p.exists())
        _cache[name] = json.loads(path.read_text(encoding="utf-8"))
    return _cache[name]


def _response(status, body):
    return {"statusCode": status, "headers": {"content-type": "application/json"}, "body": json.dumps(body)}


def handler(event, context=None):
    path = event.get("rawPath", "")
    if path not in ROUTES:
        return _response(404, {"error": f"No such endpoint: {path}"})

    params = event.get("queryStringParameters") or {}
    try:
        limit = int(params.get("limit", DEFAULT_LIMIT))
        offset = int(params.get("page_token", 0))
    except ValueError:
        return _response(400, {"error": "limit and page_token must be whole numbers"})
    if not 1 <= limit <= MAX_LIMIT or offset < 0:
        return _response(400, {"error": f"limit must be 1 to {MAX_LIMIT} and page_token must not be negative"})

    items = _load(ROUTES[path])
    page = items[offset:offset + limit]
    next_offset = offset + limit
    return _response(200, {
        "items": page,
        "count": len(page),
        "total": len(items),
        "next_page_token": str(next_offset) if next_offset < len(items) else None,
    })
