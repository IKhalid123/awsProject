locals {
  db_prefix = replace(var.project_name, "-", "_") # Glue database names use underscores
}

resource "aws_glue_catalog_database" "raw" {
  name        = "${local.db_prefix}_raw"
  description = "Raw zone: data exactly as it arrived"
}

resource "aws_glue_catalog_database" "curated" {
  name        = "${local.db_prefix}_curated"
  description = "Curated zone: cleaned, typed, partitioned Parquet"
}

resource "aws_glue_crawler" "raw" {
  name          = "${var.project_name}-raw-crawler"
  role          = var.role_arn
  database_name = aws_glue_catalog_database.raw.name

  dynamic "s3_target" {
    for_each = var.raw_paths
    content {
      path = "s3://${var.bucket_name}/${s3_target.value}"
    }
  }

  schema_change_policy {
    delete_behavior = "LOG"
    update_behavior = "UPDATE_IN_DATABASE"
  }
}

resource "aws_glue_crawler" "curated" {
  name          = "${var.project_name}-curated-crawler"
  role          = var.role_arn
  database_name = aws_glue_catalog_database.curated.name

  dynamic "s3_target" {
    for_each = var.curated_paths
    content {
      path = "s3://${var.bucket_name}/${s3_target.value}"
    }
  }

  schema_change_policy {
    delete_behavior = "LOG"
    update_behavior = "UPDATE_IN_DATABASE"
  }
}
