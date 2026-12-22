variable "job_name" { type = string }
variable "script_filename" { type = string }
variable "role_arn" { type = string }
variable "bucket_name" { type = string }

variable "library_set" {
  description = "Glue Python shell library set. 'analytics' bundles pandas and pyarrow."
  type        = string
  default     = "analytics"
}

variable "max_capacity" {
  description = "DPUs for the Python shell job (0.0625 or 1)"
  type        = number
  default     = 1
}

variable "timeout" {
  description = "Minutes before the job is stopped"
  type        = number
  default     = 10
}

variable "extra_arguments" {
  description = "Additional job arguments, for example {\"--GOLD_DATABASE\" = \"x\"}"
  type        = map(string)
  default     = {}
}

variable "extra_files" {
  description = "Extra files to upload next to the script: S3 key => local path"
  type        = map(string)
  default     = {}
}
