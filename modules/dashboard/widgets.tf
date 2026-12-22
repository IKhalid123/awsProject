# Kept apart from the resource so the layout can be checked without AWS.
locals {
  alert_metrics = [for id in var.alert_rule_ids : [var.metric_namespace, id, { label = id }]]

  widgets = [
    {
      type = "text", x = 0, y = 0, width = 24, height = 2
      properties = {
        markdown = "## Live machine telemetry\nStart a replay and watch it build: `python scripts/replay.py --rate 4` (about 4 minutes for 1,000 readings). Metrics update once a minute."
      }
    },
    {
      type       = "alarm", x = 0, y = 2, width = 6, height = 6
      properties = { title = "Alarm status", alarms = var.alarm_arns }
    },
    {
      type = "metric", x = 6, y = 2, width = 18, height = 6
      properties = {
        title   = "Threshold alerts per minute, by rule"
        view    = "timeSeries"
        stacked = true
        region  = var.region
        stat    = "Sum"
        period  = 60
        metrics = local.alert_metrics
      }
    },
    {
      type = "metric", x = 0, y = 8, width = 8, height = 6
      properties = {
        title  = "Readings received by IoT Core"
        view   = "timeSeries"
        region = var.region
        stat   = "Sum"
        period = 60
        metrics = [
          ["AWS/IoT", "TopicMatch", "RuleName", var.telemetry_rule_name, { label = "Readings per minute" }]
        ]
      }
    },
    {
      type = "metric", x = 8, y = 8, width = 8, height = 6
      properties = {
        title  = "Records into Firehose"
        view   = "timeSeries"
        region = var.region
        stat   = "Sum"
        period = 60
        metrics = [
          ["AWS/Firehose", "IncomingRecords", "DeliveryStreamName", var.firehose_name, { label = "Records per minute" }]
        ]
      }
    },
    {
      type = "metric", x = 16, y = 8, width = 8, height = 6
      properties = {
        title  = "Delivery delay to S3 (seconds)"
        view   = "timeSeries"
        region = var.region
        stat   = "Maximum"
        period = 60
        metrics = [
          ["AWS/Firehose", "DeliveryToS3.DataFreshness", "DeliveryStreamName", var.firehose_name, { label = "Age of oldest record" }]
        ]
      }
    },
    {
      type = "metric", x = 0, y = 14, width = 24, height = 4
      properties = {
        title                = "Total alerts in the selected time range"
        view                 = "singleValue"
        region               = var.region
        stat                 = "Sum"
        period               = 60
        setPeriodToTimeRange = true
        metrics              = local.alert_metrics
      }
    },
    {
      type = "log", x = 0, y = 18, width = 24, height = 8
      properties = {
        title  = "Latest alerts"
        region = var.region
        view   = "table"
        query  = "SOURCE '${var.alerts_log_group}' | fields @timestamp, rule_id, severity, machine_id, torque_nm, tool_wear_min, rotational_speed_rpm | sort @timestamp desc | limit 20"
      }
    },
  ]
}
