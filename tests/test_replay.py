import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import replay  # noqa: E402
import sample_data as sd  # noqa: E402

BASE = {
    "reading_id": 1, "machine_id": "M001", "event_time": "2026-11-29T10:00:00Z",
    "product_id": "L00001", "quality_tier": "L", "air_temp_k": 300.0,
    "process_temp_k": 310.0, "rotational_speed_rpm": 1500, "torque_nm": 40.0,
    "tool_wear_min": 50, "machine_failure": 0, "twf": 0, "hdf": 0, "pwf": 0, "osf": 0, "rnf": 0,
}


def test_rules_match_threshold_table():
    assert set(replay.RULES) == {t[0] for t in sd.THRESHOLDS}


def test_normal_reading_breaches_nothing():
    assert replay.breached_rules(BASE) == []


@pytest.mark.parametrize("change,rule", [
    ({"tool_wear_min": 200}, "TOOL_WEAR_HIGH"),
    ({"torque_nm": 61.0}, "TORQUE_HIGH"),
    ({"rotational_speed_rpm": 2100}, "RPM_HIGH"),
    ({"process_temp_k": 308.0, "rotational_speed_rpm": 1300}, "HEAT_DISSIPATION"),
    ({"torque_nm": 10.0}, "POWER_OUT_OF_RANGE"),
    ({"tool_wear_min": 190, "torque_nm": 58.0}, "OVERSTRAIN"),
])
def test_each_rule_fires(change, rule):
    assert rule in replay.breached_rules({**BASE, **change})


def test_build_payload_casts_types():
    p = replay.build_payload({"reading_id": "7", "torque_nm": "42.8", "machine_id": "M002"})
    assert p == {"reading_id": 7, "torque_nm": 42.8, "machine_id": "M002"}


class FakeClient:
    def __init__(self):
        self.calls = []

    def publish(self, topic, qos, payload):
        self.calls.append((topic, qos, json.loads(payload)))


def test_publish_all_uses_machine_topic_and_paces():
    rows = [{**BASE, "reading_id": i} for i in range(5)]
    client, sleeps = FakeClient(), []
    t = {"now": 0.0}
    n = replay.publish_all(client, rows, rate=10, sleep=lambda s: (sleeps.append(s), t.update(now=t["now"] + s)),
                           clock=lambda: t["now"])
    assert n == 5
    assert all(c[0] == "factory/M001/telemetry" and c[1] == 1 for c in client.calls)
    assert sum(sleeps) == pytest.approx(0.5)


def test_replay_reads_generated_stream_file(tmp_path):
    f = tmp_path / "s.csv"
    f.write_text("reading_id,machine_id,event_time,torque_nm\n2,M002,2026-11-02T00:00:00Z,40\n"
                 "1,M001,2026-11-01T00:00:00Z,41\n")
    rows = replay.read_rows(f)
    assert [r["reading_id"] for r in rows] == [1, 2]


def test_check_landed_counts_gzipped_ndjson():
    import gzip
    import check_landed
    a = gzip.compress(b'{"reading_id":1,"machine_id":"M001","machine_failure":1}\n{"reading_id":2,"machine_id":"M002","machine_failure":0}\n')
    b = gzip.compress(b'{"reading_id":3,"machine_id":"M001","machine_failure":1}\nnot json\n')
    assert check_landed.summarise([a, b]) == {
        "records": 3, "unique_reading_ids": 3, "machines": 2, "failures": 2, "unparseable_lines": 1}
