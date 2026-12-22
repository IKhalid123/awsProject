output "critical_alarm_arn" { value = aws_cloudwatch_metric_alarm.critical_alerts.arn }
output "firehose_alarm_arn" { value = aws_cloudwatch_metric_alarm.firehose_delivery.arn }
