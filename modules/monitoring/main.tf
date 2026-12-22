locals {
  critical = { for i, id in var.critical_rule_ids : "m${i}" => id }
}

# One email when any critical rule fires, instead of one per message.
resource "aws_cloudwatch_metric_alarm" "critical_alerts" {
  alarm_name          = "${var.project_name}-critical-machine-alerts"
  alarm_description   = "At least one critical sensor threshold was breached in the last minute"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 1
  threshold           = 1
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.sns_topic_arn]

  metric_query {
    id          = "total"
    expression  = join("+", [for id, rule in local.critical : "FILL(${id}, 0)"])
    label       = "Critical alerts"
    return_data = true
  }

  dynamic "metric_query" {
    for_each = local.critical
    content {
      id = metric_query.key
      metric {
        metric_name = metric_query.value
        namespace   = var.metric_namespace
        period      = 60
        stat        = "Sum"
      }
    }
  }
}

# Fires if Firehose stops delivering to S3.
resource "aws_cloudwatch_metric_alarm" "firehose_delivery" {
  alarm_name          = "${var.project_name}-firehose-delivery-failing"
  alarm_description   = "Firehose delivery to S3 is failing"
  namespace           = "AWS/Firehose"
  metric_name         = "DeliveryToS3.Success"
  dimensions          = { DeliveryStreamName = var.firehose_name }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.sns_topic_arn]
}
