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

variable "schedule_enabled" {
  description = "Run the pipeline daily at 06:00 UTC. Off by default."
  type        = bool
  default     = false
}

variable "quicksight_role_name" {
  description = "Name of the QuickSight service role (usually aws-quicksight-service-role-v0). Leave empty to skip."
  type        = string
  default     = ""
}
