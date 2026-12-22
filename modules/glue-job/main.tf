resource "aws_s3_object" "etl_script" {
  bucket      = var.bucket_name
  key         = "scripts/${var.script_filename}"
  source      = "${path.module}/scripts/${var.script_filename}"
  source_hash = filemd5("${path.module}/scripts/${var.script_filename}") # etag is not an MD5 on KMS-encrypted objects
}

# For example the SQL models the gold job runs.
resource "aws_s3_object" "extra" {
  for_each = var.extra_files

  bucket      = var.bucket_name
  key         = each.key
  source      = each.value
  source_hash = filemd5(each.value)
}

resource "aws_glue_job" "this" {
  name     = var.job_name
  role_arn = var.role_arn

  command {
    name            = "pythonshell"
    script_location = "s3://${var.bucket_name}/scripts/${var.script_filename}"
    python_version  = "3.9"
  }

  default_arguments = merge({
    "--BUCKET_NAME" = var.bucket_name
    "--library-set" = var.library_set
  }, var.extra_arguments)

  max_capacity = var.max_capacity
  timeout      = var.timeout

  depends_on = [aws_s3_object.etl_script, aws_s3_object.extra]
}
