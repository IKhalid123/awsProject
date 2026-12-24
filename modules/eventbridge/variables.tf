variable "name" { type = string }
variable "state_machine_arn" { type = string }

variable "description" {
  description = "What the schedule runs"
  type        = string
}

variable "schedule_expression" {
  description = "EventBridge schedule. Default is 06:00 UTC every day."
  type        = string
  default     = "cron(0 6 * * ? *)"
}

variable "enabled" {
  description = "Off by default so the demo does not keep running after the presentation"
  type        = bool
  default     = false
}
