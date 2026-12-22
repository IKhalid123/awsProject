variable "project_name" { type = string }
variable "sns_topic_arn" { type = string }
variable "metric_namespace" { type = string }
variable "critical_rule_ids" { type = list(string) }
variable "firehose_name" { type = string }
