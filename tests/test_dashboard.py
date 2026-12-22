"""Renders the CloudWatch dashboard layout with Terraform and checks its shape.
No AWS access or provider is needed: widgets.tf contains only locals."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "modules" / "dashboard"
BINARY = shutil.which("terraform") or shutil.which("tofu")

VARS = '''
name = "pm-live"
region = "eu-west-2"
metric_namespace = "PredictiveMaintenance/Alerts"
alert_rule_ids = ["HEAT_DISSIPATION", "OVERSTRAIN", "POWER_OUT_OF_RANGE", "RPM_HIGH", "TOOL_WEAR_HIGH", "TORQUE_HIGH"]
telemetry_rule_name = "predictive_maintenance_telemetry_to_firehose"
firehose_name = "predictive-maintenance-readings-stream"
alerts_log_group = "/predictive-maintenance/machine-alerts"
alarm_arns = ["arn:aws:cloudwatch:eu-west-2:123456789012:alarm:a", "arn:aws:cloudwatch:eu-west-2:123456789012:alarm:b"]
'''


@pytest.fixture(scope="module")
def widgets(tmp_path_factory):
    if not BINARY:
        pytest.skip("terraform/tofu not installed")
    work = tmp_path_factory.mktemp("dash")
    for name in ("widgets.tf", "variables.tf"):
        shutil.copy(MODULE / name, work / name)
    (work / "test.auto.tfvars").write_text(VARS)
    (work / "out.tf").write_text('output "body" { value = jsonencode({ widgets = local.widgets }) }\n')
    for args in (["init", "-input=false"], ["apply", "-auto-approve", "-input=false"]):
        done = subprocess.run([BINARY, *args], cwd=work, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
    out = subprocess.run([BINARY, "output", "-raw", "body"], cwd=work, capture_output=True, text=True)
    return json.loads(out.stdout)["widgets"]


def test_widgets_fit_the_24_column_grid_without_overlapping(widgets):
    taken = set()
    for w in widgets:
        assert w["x"] >= 0 and w["x"] + w["width"] <= 24, w["properties"].get("title")
        cells = {(x, y) for x in range(w["x"], w["x"] + w["width"]) for y in range(w["y"], w["y"] + w["height"])}
        assert not cells & taken, f"overlap at {w['properties'].get('title')}"
        taken |= cells


def test_every_alert_rule_has_a_metric(widgets):
    alerts = next(w for w in widgets if w["properties"].get("title", "").startswith("Threshold alerts"))
    names = {m[1] for m in alerts["properties"]["metrics"]}
    assert names == {"HEAT_DISSIPATION", "OVERSTRAIN", "POWER_OUT_OF_RANGE", "RPM_HIGH", "TOOL_WEAR_HIGH", "TORQUE_HIGH"}


def test_metric_rows_are_well_formed(widgets):
    for w in widgets:
        for row in w["properties"].get("metrics", []):
            assert isinstance(row[0], str) and isinstance(row[1], str)
            assert isinstance(row[-1], dict) and "label" in row[-1]
            assert (len(row) - 3) % 2 == 0, "dimensions must come in name/value pairs"


def test_log_widget_reads_the_alerts_group_and_alarm_widget_lists_alarms(widgets):
    log = next(w for w in widgets if w["type"] == "log")
    assert "/predictive-maintenance/machine-alerts" in log["properties"]["query"]
    alarm = next(w for w in widgets if w["type"] == "alarm")
    assert len(alarm["properties"]["alarms"]) == 2
