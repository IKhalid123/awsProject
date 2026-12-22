variable "project_name" { type = string }
variable "role_arn" { type = string }
variable "bucket_name" { type = string }

# One S3 target per table, so each folder becomes its own table.
variable "raw_paths" {
  type = list(string)
  default = [
    "raw/readings_batch/",
    "raw/readings_stream/",
    "raw/reference/machines/",
    "raw/reference/maintenance_schedule/",
    "raw/reference/alert_thresholds/",
  ]
}

variable "curated_paths" {
  type = list(string)
  default = [
    "curated/readings/",
    "curated/machines/",
    "curated/maintenance_schedule/",
    "curated/alert_thresholds/",
  ]
}
