import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sample_data as sd  # noqa: E402


@pytest.fixture(scope="module")
def raw():
    """Small fake dataset with the real schema and a 5% failure rate."""
    rng = np.random.default_rng(0)
    n = 2000
    df = pd.DataFrame({
        "UDI": np.arange(1, n + 1),
        "Product ID": [f"L{i:05d}" for i in range(n)],
        "Type": rng.choice(["L", "M", "H"], size=n),
        "Air temperature [K]": rng.normal(300, 2, n).round(1),
        "Process temperature [K]": rng.normal(310, 1, n).round(1),
        "Rotational speed [rpm]": rng.integers(1200, 2000, n),
        "Torque [Nm]": rng.normal(40, 10, n).round(1),
        "Tool wear [min]": rng.integers(0, 250, n),
        "Machine failure": (np.arange(n) % 20 == 0).astype(int),
        "TWF": 0, "HDF": 0, "PWF": 0, "OSF": 0, "RNF": 0,
    })
    return df


@pytest.fixture(scope="module")
def tables(raw):
    return sd.build_all(raw, seed=1, n_readings=1000, n_stream=100)


def test_sample_keeps_failure_ratio(raw):
    s = sd.stratified_sample(raw, 1000, seed=1)
    assert len(s) == 1000
    assert s["Machine failure"].mean() == pytest.approx(raw["Machine failure"].mean(), abs=0.002)


def test_batch_and_stream_do_not_overlap(tables):
    batch_ids = set(tables["readings_batch"]["UDI"])
    stream_ids = set(tables["readings_stream"]["reading_id"])
    assert not batch_ids & stream_ids
    assert len(batch_ids) == 900 and len(stream_ids) == 100


def test_stream_comes_after_batch(tables):
    assert tables["readings_batch"]["recorded_at"].max() <= tables["readings_stream"]["event_time"].min()


def test_every_row_has_machine_and_time(tables):
    machines = set(tables["machines"]["machine_id"])
    for name, col in (("readings_batch", "recorded_at"), ("readings_stream", "event_time")):
        df = tables[name]
        assert df["machine_id"].isin(machines).all()
        assert df[col].notna().all()
        assert df[col].is_monotonic_increasing


def test_batch_keeps_original_headers_and_stream_uses_device_names(tables):
    assert "Air temperature [K]" in tables["readings_batch"].columns
    assert "air_temp_k" in tables["readings_stream"].columns
    assert "Air temperature [K]" not in tables["readings_stream"].columns


def test_reference_tables(tables):
    assert len(tables["machines"]) == sd.N_MACHINES
    assert len(tables["maintenance_schedule"]) == sd.N_MACHINES * 3
    assert tables["maintenance_schedule"]["schedule_id"].is_unique


def test_manifest_total_under_cap(raw, tables):
    m = sd.build_manifest(raw, tables, seed=1)
    assert m["under_cap"]
    assert m["total_records"] == sum(len(t) for t in tables.values())


def test_deterministic(raw):
    a = sd.build_all(raw, seed=3, n_readings=500, n_stream=50)["readings_stream"]
    b = sd.build_all(raw, seed=3, n_readings=500, n_stream=50)["readings_stream"]
    pd.testing.assert_frame_equal(a, b)


def test_load_raw_rejects_bad_file(tmp_path):
    p = tmp_path / "bad.csv"
    p.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError):
        sd.load_raw(p)
