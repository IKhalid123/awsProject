variable "region" {
  description = "AWS region"
  default     = "eu-west-2"
}

variable "sso_profile" {
  description = "AWS SSO profile name"
  default     = "ismaeel_sso_session"
}

variable "project_name" {
  description = "Project name prefix for resources"
  default     = "predictive-maintenance"
}

variable "bucket_name" {
  description = "S3 data lake bucket name (must be globally unique)"
  type        = string
}

variable "notification_email" {
  description = "Email for pipeline alerts"
  type        = string
}

variable "stream_schedule_enabled" {
  description = "Run the stream pipeline every 30 minutes. Off by default."
  type        = bool
  default     = false
}

variable "batch_schedule_enabled" {
  description = "Run the batch pipeline daily at 06:00 UTC. Off by default."
  type        = bool
  default     = false
}

variable "enable_redshift" {
  description = "Create Redshift Serverless and load the gold tables into it after every gold run. Off by default."
  type        = bool
  default     = false
}

variable "redshift_subnet_ids" {
  description = "Subnets for the Redshift workgroup (three Availability Zones). Empty means the default VPC's subnets."
  type        = list(string)
  default     = []
}

variable "quicksight_role_name" {
  description = "Name of the QuickSight service role (usually aws-quicksight-service-role-v0). Leave empty to skip."
  type        = string
  default     = ""
}
