locals {
  rule_prefix = replace(var.project_name, "-", "_") # IoT rule names allow letters, digits, underscore

  # Same logic as RULES in scripts/replay.py and alert_thresholds.csv.
  # 0.10471975512 is 2 * pi / 60, converting rpm to rad/s for the power check.
  alert_rules = {
    TOOL_WEAR_HIGH = {
      severity  = "warning"
      condition = "tool_wear_min >= 200"
    }
    TORQUE_HIGH = {
      severity  = "critical"
      condition = "torque_nm > 60"
    }
    RPM_HIGH = {
      severity  = "warning"
      condition = "rotational_speed_rpm > 2000"
    }
    HEAT_DISSIPATION = {
      severity  = "critical"
      condition = "(process_temp_k - air_temp_k) < 8.6 AND rotational_speed_rpm < 1380"
    }
    POWER_OUT_OF_RANGE = {
      severity  = "critical"
      condition = "(torque_nm * rotational_speed_rpm * 0.10471975512 < 3500) OR (torque_nm * rotational_speed_rpm * 0.10471975512 > 9000)"
    }
    OVERSTRAIN = {
      severity  = "critical"
      condition = "tool_wear_min * torque_nm > CASE quality_tier WHEN 'L' THEN 11000 WHEN 'M' THEN 12000 ELSE 13000 END"
    }
  }
}

resource "aws_cloudwatch_log_group" "alerts" {
  name              = var.alerts_log_group
  retention_in_days = 7
}

resource "aws_cloudwatch_log_group" "errors" {
  name              = var.error_log_group
  retention_in_days = 7
}

# ── Rule 1: every reading goes to Firehose, which lands it in S3 ──
resource "aws_iot_topic_rule" "telemetry_to_firehose" {
  name        = "${local.rule_prefix}_telemetry_to_firehose"
  description = "Store every sensor reading in the raw zone"
  enabled     = true
  sql         = "SELECT * FROM 'factory/+/telemetry'"
  sql_version = "2016-03-23"

  firehose {
    delivery_stream_name = var.firehose_stream_name
    role_arn             = var.rule_role_arn
    separator            = "\n" # newline-delimited JSON, which Athena and Glue can read
  }

  error_action {
    cloudwatch_logs {
      log_group_name = aws_cloudwatch_log_group.errors.name
      role_arn       = var.rule_role_arn
    }
  }
}

# ── Rules 2 to 7: one per threshold; log the breach and count it ──
resource "aws_iot_topic_rule" "alert" {
  for_each = local.alert_rules

  name        = "${local.rule_prefix}_alert_${lower(each.key)}"
  description = "Flag readings that breach ${each.key}"
  enabled     = true
  sql_version = "2016-03-23"
  sql         = "SELECT '${each.key}' AS rule_id, '${each.value.severity}' AS severity, machine_id, reading_id, event_time, tool_wear_min, torque_nm, rotational_speed_rpm, process_temp_k - air_temp_k AS temp_gap_k FROM 'factory/+/telemetry' WHERE ${each.value.condition}"

  cloudwatch_logs {
    log_group_name = aws_cloudwatch_log_group.alerts.name
    role_arn       = var.rule_role_arn
  }

  cloudwatch_metric {
    metric_name      = each.key
    metric_namespace = var.metric_namespace
    metric_unit      = "Count"
    metric_value     = "1"
    role_arn         = var.rule_role_arn
  }

  error_action {
    cloudwatch_logs {
      log_group_name = aws_cloudwatch_log_group.errors.name
      role_arn       = var.rule_role_arn
    }
  }
}
