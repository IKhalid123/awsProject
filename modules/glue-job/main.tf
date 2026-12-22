resource "aws_s3_object" "etl_script" {
  bucket      = var.bucket_name
  key         = "scripts/${var.script_filename}"
  source      = "${path.module}/scripts/${var.script_filename}"
  source_hash = filemd5("${path.module}/scripts/${var.script_filename}") # etag is not an MD5 on KMS-encrypted objects
}

resource "aws_glue_job" "this" {
  name     = var.job_name
  role_arn = var.role_arn

  command {
    name            = "pythonshell"
    script_location = "s3://${var.bucket_name}/scripts/${var.script_filename}"
    python_version  = "3.9"
  }

  default_arguments = {
    "--BUCKET_NAME" = var.bucket_name
    "--library-set" = var.library_set
  }

  max_capacity = var.max_capacity
  timeout      = var.timeout

  depends_on = [aws_s3_object.etl_script]
}
