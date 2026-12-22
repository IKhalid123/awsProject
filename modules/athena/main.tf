resource "aws_athena_workgroup" "this" {
  name          = var.name
  force_destroy = true # demo only

  configuration {
    enforce_workgroup_configuration    = true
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

# One saved query per .sql file in queries/. They are the same files the
# tests run against the job output, so what you demo is what was tested.
# Tables are qualified with the database name, so they run whichever
# database the console editor happens to have selected.
resource "aws_athena_named_query" "saved" {
  for_each = fileset("${path.module}/queries", "*.sql")

  name        = trimsuffix(each.value, ".sql")
  workgroup   = aws_athena_workgroup.this.id
  database    = var.database
  description = "Predictive maintenance demo query"
  query       = templatefile("${path.module}/queries/${each.value}", { database = var.database })
}
