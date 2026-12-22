variable "name" { type = string }
variable "bucket_name" { type = string }
variable "kms_key_arn" { type = string }
variable "silver_database" { type = string }
variable "gold_database" { type = string }

variable "gold_tables" {
  description = "Names of the gold tables; each gets a saved query"
  type        = list(string)
}

variable "scan_limit_bytes" {
  description = "Queries that would scan more than this are cancelled (cost guard)"
  type        = number
  default     = 1073741824 # 1 GB
}
