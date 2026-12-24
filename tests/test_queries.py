"""Runs every gold model (SQL) on the silver jobs' real output using DuckDB."""
import re
from pathlib import Path

import pytest

from helpers import BUCKET

duckdb = pytest.importorskip("duckdb")
import batch_to_silver as bs  # noqa: E402
import stream_to_silver as ss  # noqa: E402

MODELS = sorted((Path(__file__).resolve().parents[1] / "gold_models").glob("*.sql"))
BUSINESS = [p for p in MODELS if "fact_readings" not in p.name]
SILVER, GOLD = "predictive_maintenance_silver", "predictive_maintenance_gold"


def model(name):
    return next(p for p in MODELS if name in p.name)


def sql(path):
    """Render the model the way the gold job does."""
    return path.read_text().replace("${database}", SILVER).replace("${gold_database}", GOLD)


@pytest.fixture
def con(s3, tmp_path):
    bs.run(s3, BUCKET)
    ss.run(s3, BUCKET)
    for key, body in s3.objects.items():
        if key.startswith("silver/"):
            target = tmp_path / key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
    c = duckdb.connect()
    c.execute(f"CREATE SCHEMA {SILVER}")
    c.execute(f"CREATE SCHEMA {GOLD}")
    for table in ("readings_batch", "readings_stream"):
        c.execute(f"CREATE VIEW {SILVER}.{table} AS SELECT * FROM read_parquet('{tmp_path}/silver/{table}/*/*.parquet', hive_partitioning=true)")
    for table in ("machines", "work_orders", "alert_thresholds"):
        c.execute(f"CREATE VIEW {SILVER}.{table} AS SELECT * FROM read_parquet('{tmp_path}/silver/{table}/*.parquet')")
    # The gold job builds the fact table first, then the models that read from it.
    c.execute(f"CREATE TABLE {GOLD}.fact_readings AS {sql(model('fact_readings'))}")
    return c


def test_there_is_one_fact_model_and_nine_business_models():
    assert MODELS[0].name == "00_fact_readings.sql"      # built first: file-name order
    assert len(BUSINESS) == 9


def test_fact_table_merges_both_pipelines_without_duplicates(con):
    total, distinct, batch, stream = con.execute(
        f"SELECT COUNT(*), COUNT(DISTINCT reading_id), "
        f"SUM(CASE WHEN source='batch' THEN 1 ELSE 0 END), SUM(CASE WHEN source='stream' THEN 1 ELSE 0 END) "
        f"FROM {GOLD}.fact_readings").fetchone()
    assert (total, distinct, batch, stream) == (9000, 9000, 8000, 1000)


def test_fact_table_keeps_one_copy_when_both_pipelines_hold_the_same_reading(con):
    # Make the stream table repeat 10 batch readings: they must not be counted twice.
    con.execute(f"CREATE TABLE stream_copy AS SELECT * FROM {SILVER}.readings_stream")
    con.execute(f"INSERT INTO stream_copy SELECT * FROM {SILVER}.readings_batch ORDER BY reading_id LIMIT 10")
    con.execute(f"DROP VIEW {SILVER}.readings_stream")
    con.execute(f"CREATE VIEW {SILVER}.readings_stream AS SELECT * FROM stream_copy")
    con.execute(f"DROP TABLE {GOLD}.fact_readings")
    con.execute(f"CREATE TABLE {GOLD}.fact_readings AS {sql(model('fact_readings'))}")
    assert con.execute(f"SELECT COUNT(*), COUNT(DISTINCT reading_id) FROM {GOLD}.fact_readings").fetchone() == (9000, 9000)


@pytest.mark.parametrize("path", BUSINESS, ids=lambda p: p.stem)
def test_query_runs_and_returns_rows(con, path):
    assert len(con.execute(sql(path)).fetchall()) > 0


def test_headline_insights_hold(con):
    torque = dict((r[0][:1], r[3]) for r in con.execute(sql(model("failure_rate_by_torque_band"))).fetchall())
    wear = dict((r[0][:1], r[3]) for r in con.execute(sql(model("failure_rate_by_tool_wear_band"))).fetchall())
    assert torque["5"] > 25 and torque["5"] > 5 * torque["3"]
    assert wear["5"] > 10 and wear["5"] > 3 * wear["1"]


def test_headline_numbers_match_the_slides(con):
    """The deck quotes these. If the data or a model changes, the slides need to change too."""
    over60 = next(r for r in con.execute(sql(model("failure_rate_by_torque_band"))).fetchall() if r[0].startswith("5"))
    assert (over60[1], over60[2]) == (205, 84)
    total_failures = con.execute(f"SELECT SUM(machine_failure) FROM {GOLD}.fact_readings").fetchone()[0]
    assert total_failures == 305


def test_rules_catch_most_failures_but_precision_is_low(con):
    rows = {r[0]: r for r in con.execute(sql(model("alert_rule_effectiveness"))).fetchall()}
    any_rule = rows["ANY_RULE"]
    assert any_rule[4] > 90      # recall: nearly every failure is flagged
    assert any_rule[3] < 50      # precision: but most alerts are not failures


def test_derived_columns_agree_with_dataset_failure_flags(con):
    """The dataset's own HDF/PWF/OSF flags are defined by these three rules.
    If rounding or a formula change broke the boundary behaviour, these differ."""
    heat, power, strain = con.execute("""
        SELECT
          SUM(CASE WHEN hdf = 1 THEN 1 ELSE 0 END) - SUM(CASE WHEN hdf = 1 AND temp_gap_k < 8.6 AND rotational_speed_rpm < 1380 THEN 1 ELSE 0 END),
          SUM(CASE WHEN pwf = 1 THEN 1 ELSE 0 END) - SUM(CASE WHEN pwf = 1 AND (power_w < 3500 OR power_w > 9000) THEN 1 ELSE 0 END),
          SUM(CASE WHEN osf = 1 THEN 1 ELSE 0 END) - SUM(CASE WHEN osf = 1 AND wear_torque_strain >
              CASE quality_tier WHEN 'L' THEN 11000 WHEN 'M' THEN 12000 ELSE 13000 END THEN 1 ELSE 0 END)
        FROM """ + GOLD + ".fact_readings").fetchone()
    assert (heat, power, strain) == (0, 0, 0)


def test_every_table_reference_is_qualified():
    ctes = {"flagged", "rules", "all_readings", "ranked"}
    for path in MODELS:
        text = path.read_text()
        for match in re.finditer(r"\b(?:FROM|JOIN)\s+(\S+)", text):
            ref = match.group(1)
            assert ref in ctes or ref.startswith(("${database}.", "${gold_database}.")), f"{path.name}: unqualified {ref}"


def test_business_models_read_the_fact_table_not_a_single_pipelines_silver_table():
    for path in BUSINESS:
        text = path.read_text()
        assert "readings_batch" not in text and "readings_stream" not in text, path.name


def test_machine_health_has_one_row_per_machine(con):
    rows = con.execute(sql(model("machine_health"))).fetchall()
    assert len(rows) == 20
    assert sum(r[5] for r in rows) == con.execute(f"SELECT SUM(machine_failure) FROM {GOLD}.fact_readings").fetchone()[0]
