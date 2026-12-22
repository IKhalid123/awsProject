"""Runs every gold model (SQL) on the silver job's real output using DuckDB."""
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")

from test_bronze_to_silver import BUCKET, s3  # noqa: E402,F401  (fixture; also sets up sys.path)
import bronze_to_silver as cr  # noqa: E402

QUERIES = sorted((Path(__file__).resolve().parents[1] / "gold_models").glob("*.sql"))
DB = "predictive_maintenance_silver"


def sql(path):
    """Render the Terraform template the way templatefile() does."""
    return path.read_text().replace("${database}", DB)


@pytest.fixture
def con(s3, tmp_path):
    cr.run(s3, BUCKET)
    for key, body in s3.objects.items():
        if key.startswith("silver/"):
            target = tmp_path / key
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
    c = duckdb.connect()
    c.execute(f"CREATE SCHEMA {DB}")
    c.execute(f"CREATE VIEW {DB}.readings AS SELECT * FROM read_parquet('{tmp_path}/silver/readings/*/*.parquet', hive_partitioning=true)")
    c.execute(f"CREATE VIEW {DB}.machines AS SELECT * FROM read_parquet('{tmp_path}/silver/machines/*.parquet')")
    return c


def test_there_are_queries():
    assert len(QUERIES) >= 9


@pytest.mark.parametrize("path", QUERIES, ids=lambda p: p.stem)
def test_query_runs_and_returns_rows(con, path):
    assert len(con.execute(sql(path)).fetchall()) > 0


def test_headline_insights_hold(con):
    torque = dict((r[0][:1], r[3]) for r in con.execute(sql(QUERIES[0])).fetchall())
    wear = dict((r[0][:1], r[3]) for r in con.execute(sql(QUERIES[1])).fetchall())
    assert torque["5"] > 25 and torque["5"] > 5 * torque["3"]
    assert wear["5"] > 10 and wear["5"] > 3 * wear["1"]


def test_rules_catch_most_failures_but_precision_is_low(con):
    rows = {r[0]: r for r in con.execute(sql(QUERIES[3])).fetchall()}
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
        FROM """ + DB + ".readings").fetchone()
    assert (heat, power, strain) == (0, 0, 0)


def test_every_table_reference_is_qualified():
    import re
    for path in QUERIES:
        text = path.read_text()
        for match in re.finditer(r"\b(?:FROM|JOIN)\s+(\S+)", text):
            ref = match.group(1)
            assert ref in ("flagged", "rules") or ref.startswith("${database}."), f"{path.name}: unqualified {ref}"


def test_machine_health_has_one_row_per_machine(con):
    path = next(p for p in QUERIES if "machine_health" in p.name)
    rows = con.execute(sql(path)).fetchall()
    assert len(rows) == 20
    assert sum(r[5] for r in rows) == sum(r[0] for r in con.execute(f"SELECT SUM(machine_failure) FROM {DB}.readings").fetchall())
