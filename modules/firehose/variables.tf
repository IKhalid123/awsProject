variable "name" { type = string }
variable "role_arn" { type = string }
variable "bucket_arn" { type = string }
variable "kms_key_arn" { type = string }
variable "log_group_name" { type = string }

variable "buffering_interval" {
  description = "Seconds to buffer before delivery. 60 keeps the demo snappy; 300 is cheaper and creates fewer files."
  type        = number
  default     = 60
}

variable "buffering_size" {
  description = "MB to buffer before delivery"
  type        = number
  default     = 5
}
