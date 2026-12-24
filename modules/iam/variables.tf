variable "project_name" { type = string }
variable "account_id" { type = string }
variable "region" { type = string }
variable "bucket_arn" { type = string }
variable "kms_key_arn" { type = string }
variable "firehose_name" { type = string }
variable "firehose_log_group" { type = string }
variable "alerts_log_group" { type = string }
variable "iot_error_log_group" { type = string }
variable "metric_namespace" { type = string }
variable "job_arns" { type = list(string) }
variable "silver_crawler_arns" { type = list(string) }
variable "extractor_function_arn" { type = string }

variable "gold_state_machine_arn" {
  description = "Built from the fixed name in the root module, so IAM does not depend on the state machine itself"
  type        = string
}
variable "athena_workgroup" { type = string }
variable "sns_topic_arn" { type = string }
