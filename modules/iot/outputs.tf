output "critical_rule_ids" {
  value = sort([for id, r in local.alert_rules : id if r.severity == "critical"])
}

output "all_rule_ids" {
  value = sort(keys(local.alert_rules))
}

output "telemetry_rule_name" {
  value = aws_iot_topic_rule.telemetry_to_firehose.name
}
