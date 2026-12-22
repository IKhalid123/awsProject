variable "name" { type = string }
variable "region" { type = string }
variable "metric_namespace" { type = string }
variable "alert_rule_ids" { type = list(string) }
variable "telemetry_rule_name" { type = string }
variable "firehose_name" { type = string }
variable "alerts_log_group" { type = string }
variable "alarm_arns" { type = list(string) }
