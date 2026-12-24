locals {
  db_prefix = replace(var.project_name, "-", "_") # Glue database names use underscores
}

resource "aws_glue_catalog_database" "bronze" {
  name        = "${local.db_prefix}_bronze"
  description = "Bronze layer: data exactly as it arrived"
}

resource "aws_glue_catalog_database" "silver" {
  name        = "${local.db_prefix}_silver"
  description = "Silver layer: cleaned, validated, typed Parquet"
}

# Gold tables are created by the silver-to-gold job (Athena CTAS registers them itself), so no crawler.
resource "aws_glue_catalog_database" "gold" {
  name        = "${local.db_prefix}_gold"
  description = "Gold layer: business-ready tables for dashboards"
}

resource "aws_glue_crawler" "bronze" {
  name          = "${var.project_name}-bronze-crawler"
  role          = var.role_arn
  database_name = aws_glue_catalog_database.bronze.name

  dynamic "s3_target" {
    for_each = var.bronze_paths
    content {
      path = "s3://${var.bucket_name}/${s3_target.value}"
    }
  }

  schema_change_policy {
    delete_behavior = "LOG"
    update_behavior = "UPDATE_IN_DATABASE"
  }
}

# The stream and batch pipelines each refresh only their own silver tables.
resource "aws_glue_crawler" "silver_stream" {
  name          = "${var.project_name}-silver-stream-crawler"
  role          = var.role_arn
  database_name = aws_glue_catalog_database.silver.name

  dynamic "s3_target" {
    for_each = var.silver_stream_paths
    content {
      path = "s3://${var.bucket_name}/${s3_target.value}"
    }
  }

  schema_change_policy {
    delete_behavior = "LOG"
    update_behavior = "UPDATE_IN_DATABASE"
  }
}

resource "aws_glue_crawler" "silver_batch" {
  name          = "${var.project_name}-silver-batch-crawler"
  role          = var.role_arn
  database_name = aws_glue_catalog_database.silver.name

  dynamic "s3_target" {
    for_each = var.silver_batch_paths
    content {
      path = "s3://${var.bucket_name}/${s3_target.value}"
    }
  }

  schema_change_policy {
    delete_behavior = "LOG"
    update_behavior = "UPDATE_IN_DATABASE"
  }
}
