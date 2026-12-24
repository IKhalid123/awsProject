# Redshift Serverless: the serving layer. The gold business tables are copied in after every
# gold run, so dashboards and SQL users query a warehouse rather than files in S3.
# It scales to zero when idle, so nothing runs (or is billed for compute) between queries.
data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

locals {
  subnet_ids = length(var.subnet_ids) > 0 ? var.subnet_ids : data.aws_subnets.default.ids
  glue_arn   = "arn:aws:glue:${var.region}:${var.account_id}"
}

# No inbound rules: nothing can connect over the network. The state machine loads data through
# the Data API, which does not need a network path to the workgroup.
resource "aws_security_group" "redshift" {
  name        = "${var.name}-redshift"
  description = "Redshift Serverless workgroup: no inbound access"
  vpc_id      = data.aws_vpc.default.id
}

# Redshift reads the gold tables straight from S3 through the Glue catalog (Redshift Spectrum).
resource "aws_iam_role" "spectrum" {
  name = "${var.name}-redshift-spectrum-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = ["redshift.amazonaws.com", "redshift-serverless.amazonaws.com"] }
    }]
  })
}

resource "aws_iam_role_policy" "spectrum" {
  name = "read-gold-tables"
  role = aws_iam_role.spectrum.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:ListBucket", "s3:GetBucketLocation"]
        Resource = var.bucket_arn
      },
      {
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "${var.bucket_arn}/gold/*"
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:DescribeKey"]
        Resource = var.kms_key_arn
      },
      {
        Effect = "Allow"
        Action = ["glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables", "glue:GetPartition", "glue:GetPartitions", "glue:BatchGetPartition"]
        Resource = [
          "${local.glue_arn}:catalog",
          "${local.glue_arn}:database/${var.gold_database}",
          "${local.glue_arn}:table/${var.gold_database}/*"
        ]
      }
    ]
  })
}

resource "aws_redshiftserverless_namespace" "this" {
  namespace_name        = "${var.name}-ns"
  db_name               = "pm"
  admin_username        = "pmadmin"
  manage_admin_password = true # Redshift creates the password and keeps it in Secrets Manager
  iam_roles             = [aws_iam_role.spectrum.arn]

  depends_on = [aws_iam_role_policy.spectrum]
}

resource "aws_redshiftserverless_workgroup" "this" {
  namespace_name      = aws_redshiftserverless_namespace.this.namespace_name
  workgroup_name      = "${var.name}-wg"
  base_capacity       = var.base_capacity
  subnet_ids          = local.subnet_ids
  security_group_ids  = [aws_security_group.redshift.id]
  publicly_accessible = false
}

# The gold state machine loads Redshift through the Data API, signed in with the admin secret.
resource "aws_iam_role_policy" "sfn_redshift" {
  name = "load-redshift"
  role = var.sfn_role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["redshift-data:ExecuteStatement", "redshift-data:BatchExecuteStatement"]
        Resource = aws_redshiftserverless_workgroup.this.arn
      },
      {
        Effect   = "Allow"
        Action   = ["redshift-data:DescribeStatement", "redshift-data:GetStatementResult", "redshift-data:CancelStatement"]
        Resource = "*" # statement ids cannot be named in advance
      },
      {
        Effect   = "Allow"
        Action   = "secretsmanager:GetSecretValue"
        Resource = aws_redshiftserverless_namespace.this.admin_password_secret_arn
      }
    ]
  })
}
