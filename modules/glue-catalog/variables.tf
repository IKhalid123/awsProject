variable "project_name" { type = string }
variable "role_arn" { type = string }
variable "bucket_name" { type = string }

# One S3 target per table, so each folder becomes its own table.
variable "bronze_paths" {
  type = list(string)
  default = [
    "bronze/readings_batch/",
    "bronze/readings_stream/",
    "bronze/api/machines/",
    "bronze/api/work_orders/",
    "bronze/reference/alert_thresholds/",
  ]
}

variable "silver_stream_paths" {
  type = list(string)
  default = [
    "silver/readings_stream/",
  ]
}

variable "silver_batch_paths" {
  type = list(string)
  default = [
    "silver/readings_batch/",
    "silver/machines/",
    "silver/work_orders/",
    "silver/alert_thresholds/",
  ]
}
