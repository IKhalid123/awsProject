# QuickSight reads the gold layer through its own service role, which cannot use our KMS key
# or read our workgroup by default. This adds only what the dashboard needs.
# The role is created by QuickSight itself, so we only attach to it, and only
# if its name is supplied.
locals {
  arn_prefix = "arn:aws:glue:${var.region}:${var.account_id}"
}

resource "aws_iam_role_policy" "quicksight" {
  count = var.role_name == "" ? 0 : 1

  name = "predictive-maintenance-dashboard-access"
  role = var.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "UseDataLakeKey"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
        Resource = var.kms_key_arn
      },
      {
        Sid      = "ListBucket"
        Effect   = "Allow"
        Action   = ["s3:ListBucket", "s3:GetBucketLocation", "s3:ListBucketMultipartUploads"]
        Resource = var.bucket_arn
      },
      {
        Sid      = "ReadGoldData"
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = "${var.bucket_arn}/gold/*"
      },
      {
        Sid      = "AthenaResults"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload"]
        Resource = "${var.bucket_arn}/athena-results/*"
      },
      {
        Sid    = "RunQueriesInOurWorkgroup"
        Effect = "Allow"
        Action = [
          "athena:GetWorkGroup", "athena:StartQueryExecution", "athena:StopQueryExecution",
          "athena:GetQueryExecution", "athena:GetQueryResults", "athena:GetQueryResultsStream"
        ]
        Resource = "arn:aws:athena:${var.region}:${var.account_id}:workgroup/${var.workgroup}"
      },
      {
        Sid    = "ReadCatalog"
        Effect = "Allow"
        Action = ["glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables", "glue:GetPartition", "glue:GetPartitions", "glue:BatchGetPartition"]
        Resource = [
          "${local.arn_prefix}:catalog",
          "${local.arn_prefix}:database/${var.database}",
          "${local.arn_prefix}:table/${var.database}/*"
        ]
      }
    ]
  })
}
