variable "name" { type = string }
variable "region" { type = string }
variable "account_id" { type = string }
variable "bucket_arn" { type = string }
variable "kms_key_arn" { type = string }
variable "gold_database" { type = string }

variable "sfn_role_name" {
  description = "Role of the gold state machine, given permission to use the Redshift Data API"
  type        = string
}

variable "base_capacity" {
  description = "Redshift Processing Units. 8 is the smallest size."
  type        = number
  default     = 8
}

variable "subnet_ids" {
  description = "Subnets for the workgroup (three Availability Zones). Empty means the default VPC's subnets."
  type        = list(string)
  default     = []
}
