resource "aws_athena_workgroup" "this" {
  name          = var.name
  force_destroy = true # demo only

  configuration {
    # Not enforced: with enforcement on, Athena refuses CREATE TABLE AS SELECT with an explicit
    # table location, which the gold build needs. The results location, encryption and scan limit
    # below are still the defaults for every query. Clients could override the first two.
    enforce_workgroup_configuration    = false
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.scan_limit_bytes

    result_configuration {
      output_location = "s3://${var.bucket_name}/athena-results/"

      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }
}

# One saved query per gold table, plus a silver sanity check. Tables are qualified
# with their database, so they run whichever database the console has selected.
resource "aws_athena_named_query" "gold" {
  for_each = toset(var.gold_tables)

  name        = "gold_${each.value}"
  workgroup   = aws_athena_workgroup.this.id
  database    = var.gold_database
  description = "Gold table ${each.value}"
  query       = "SELECT * FROM ${var.gold_database}.${each.value}"
}

resource "aws_athena_named_query" "silver_row_count" {
  name        = "silver_row_count"
  workgroup   = aws_athena_workgroup.this.id
  database    = var.silver_database
  description = "How many readings each pipeline has in silver (expect 8000 batch and 1000 stream)"
  query       = "SELECT 'batch' AS pipeline, COUNT(*) AS readings FROM ${var.silver_database}.readings_batch UNION ALL SELECT 'stream', COUNT(*) FROM ${var.silver_database}.readings_stream"
}
