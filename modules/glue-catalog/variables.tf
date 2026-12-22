variable "project_name" { type = string }
variable "role_arn" { type = string }
variable "bucket_name" { type = string }

# One S3 target per table, so each folder becomes its own table.
variable "bronze_paths" {
  type = list(string)
  default = [
    "bronze/readings_batch/",
    "bronze/readings_stream/",
    "bronze/reference/machines/",
    "bronze/reference/maintenance_schedule/",
    "bronze/reference/alert_thresholds/",
  ]
}

variable "silver_paths" {
  type = list(string)
  default = [
    "silver/readings/",
    "silver/machines/",
    "silver/maintenance_schedule/",
    "silver/alert_thresholds/",
  ]
}
