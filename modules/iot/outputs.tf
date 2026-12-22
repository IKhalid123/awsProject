output "critical_rule_ids" {
  value = sort([for id, r in local.alert_rules : id if r.severity == "critical"])
}
