# Extraction method 1: the Kaggle CSV files. Terraform uploads the batch history and the
# alert thresholds into the bronze layer, so a fresh `terraform apply` rebuilds the demo
# input. Each table gets its own prefix so a Glue crawler treats it as one table.
# (Machines and work orders arrive through method 2, the maintenance API.)
locals {
  sample_dir = "${path.root}/data/sample"

  bronze_uploads = {
    "bronze/readings_batch/readings_batch.csv"               = "readings_batch.csv"
    "bronze/reference/alert_thresholds/alert_thresholds.csv" = "alert_thresholds.csv"
  }
}

resource "aws_s3_object" "raw" {
  for_each = local.bronze_uploads

  bucket       = module.s3.bucket_name
  key          = each.key
  source       = "${local.sample_dir}/${each.value}"
  source_hash  = filemd5("${local.sample_dir}/${each.value}") # etag is not an MD5 on KMS-encrypted objects
  content_type = "text/csv"
}

data "aws_iot_endpoint" "data" {
  endpoint_type = "iot:Data-ATS"
}
