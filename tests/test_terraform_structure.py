"""Static checks on Terraform rules that Athena and AWS enforce but cannot be tested offline."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def athena_tf():
    return (ROOT / "modules" / "athena" / "main.tf").read_text()


def test_workgroup_does_not_enforce_so_ctas_can_choose_a_table_location():
    """Athena rejects CREATE TABLE AS SELECT with an external_location in an enforcing workgroup.
    This failed a real pipeline run, so it is pinned here."""
    block = re.search(r'resource "aws_athena_workgroup" "this" \{(.*?)\n\}\n', athena_tf(), re.S).group(1)
    assert re.search(r"enforce_workgroup_configuration\s*=\s*false", block)


def test_there_is_one_workgroup_and_results_stay_encrypted_by_default():
    text = athena_tf()
    assert text.count('resource "aws_athena_workgroup"') == 1
    assert "SSE_KMS" in text and "bytes_scanned_cutoff_per_query" in text


def test_gold_job_iam_and_saved_queries_all_use_the_workgroup():
    main = (ROOT / "main.tf").read_text()
    assert '"--WORKGROUP"       = module.athena.workgroup_name' in main
    assert "athena_workgroup       = module.athena.workgroup_name" in main
    assert "etl" not in re.sub(r"#.*", "", main).lower().replace("metric", "")
