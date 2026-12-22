variable "role_name" {
  description = "QuickSight service role to extend. Empty means create nothing."
  type        = string
  default     = ""
}
variable "account_id" { type = string }
variable "region" { type = string }
variable "bucket_arn" { type = string }
variable "kms_key_arn" { type = string }
variable "database" { type = string }
variable "workgroup" { type = string }
