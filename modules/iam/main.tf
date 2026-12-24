locals {
  firehose_arn = "arn:aws:firehose:${var.region}:${var.account_id}:deliverystream/${var.firehose_name}"
  log_group    = "arn:aws:logs:${var.region}:${var.account_id}:log-group"
}

# ── Firehose delivery role ──
# Can write only to the streaming and error prefixes, and use only the lake key.
resource "aws_iam_role" "firehose" {
  name = "${var.project_name}-firehose-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "firehose.amazonaws.com" }
      Condition = { StringEquals = { "sts:ExternalId" = var.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "firehose" {
  name = "firehose-deliver-to-s3"
  role = aws_iam_role.firehose.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:AbortMultipartUpload", "s3:GetBucketLocation", "s3:ListBucket", "s3:ListBucketMultipartUploads"]
        Resource = var.bucket_arn
      },
      {
        Effect = "Allow"
        Action = ["s3:AbortMultipartUpload", "s3:GetObject", "s3:PutObject"]
        Resource = [
          "${var.bucket_arn}/bronze/readings_stream/*",
          "${var.bucket_arn}/errors/readings_stream/*"
        ]
      },
      {
        Effect   = "Allow"
        Action   = ["kms:GenerateDataKey", "kms:Decrypt"]
        Resource = var.kms_key_arn
      },
      {
        Effect   = "Allow"
        Action   = "logs:PutLogEvents"
        Resource = "${local.log_group}:${var.firehose_log_group}:log-stream:*"
      }
    ]
  })
}

# ── IoT rule role ──
# Used by every topic rule: put records on the one Firehose stream,
# write to two log groups, and publish metrics in one namespace.
resource "aws_iam_role" "iot_rule" {
  name = "${var.project_name}-iot-rule-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "iot.amazonaws.com" }
      Condition = {
        StringEquals = { "aws:SourceAccount" = var.account_id }
        ArnLike      = { "aws:SourceArn" = "arn:aws:iot:${var.region}:${var.account_id}:rule/*" }
      }
    }]
  })
}

resource "aws_iam_role_policy" "iot_rule" {
  name = "iot-rule-actions"
  role = aws_iam_role.iot_rule.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["firehose:PutRecord", "firehose:PutRecordBatch"]
        Resource = local.firehose_arn
      },
      {
        Effect = "Allow"
        Action = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
        Resource = [
          "${local.log_group}:${var.alerts_log_group}:*",
          "${local.log_group}:${var.iot_error_log_group}:*"
        ]
      },
      {
        Effect    = "Allow"
        Action    = "cloudwatch:PutMetricData"
        Resource  = "*" # this action does not support resource-level permissions
        Condition = { StringEquals = { "cloudwatch:namespace" = var.metric_namespace } }
      }
    ]
  })
}

# ── Glue role (both ETL jobs and the crawlers) ──
# The AWS managed policy covers the Data Catalog and Glue's own logs (broad, but
# standard for Glue). Access to our data is a separate, scoped policy.
resource "aws_iam_role" "glue" {
  name = "${var.project_name}-glue-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "glue.amazonaws.com" }
      Condition = { StringEquals = { "aws:SourceAccount" = var.account_id } }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "glue_service" {
  role       = aws_iam_role.glue.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSGlueServiceRole"
}

resource "aws_iam_role_policy" "glue_data" {
  name = "glue-data-access"
  role = aws_iam_role.glue.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:ListBucket", "s3:GetBucketLocation"]
        Resource = var.bucket_arn
      },
      {
        Sid      = "ReadBronzeAndScripts"
        Effect   = "Allow"
        Action   = "s3:GetObject"
        Resource = ["${var.bucket_arn}/bronze/*", "${var.bucket_arn}/scripts/*"]
      },
      {
        Sid      = "ReadWriteSilverGoldQualityAndQueryResults"
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"]
        Resource = [for p in ["silver", "gold", "quality", "athena-results"] : "${var.bucket_arn}/${p}/*"]
      },
      {
        Sid      = "RunGoldQueriesInOurWorkgroup"
        Effect   = "Allow"
        Action   = ["athena:StartQueryExecution", "athena:StopQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults", "athena:GetWorkGroup"]
        Resource = "arn:aws:athena:${var.region}:${var.account_id}:workgroup/${var.athena_workgroup}"
      },
      {
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"]
        Resource = var.kms_key_arn
      }
    ]
  })
}

# ── Step Functions role (shared by the stream, batch and gold state machines) ──
# Can run and read the three Glue jobs, start and read the two silver crawlers, call the one
# extractor Lambda, start the gold state machine, and publish to one topic.
resource "aws_iam_role" "sfn" {
  name = "${var.project_name}-sfn-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "states.amazonaws.com" }
      Condition = { StringEquals = { "aws:SourceAccount" = var.account_id } }
    }]
  })
}

resource "aws_iam_role_policy" "sfn" {
  name = "run-pipelines"
  role = aws_iam_role.sfn.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["glue:StartJobRun", "glue:GetJobRun", "glue:GetJobRuns", "glue:BatchStopJobRun"]
        Resource = var.job_arns
      },
      {
        Effect   = "Allow"
        Action   = ["glue:StartCrawler", "glue:GetCrawler"]
        Resource = var.silver_crawler_arns
      },
      {
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = [var.extractor_function_arn, "${var.extractor_function_arn}:*"]
      },
      {
        Effect   = "Allow"
        Action   = "states:StartExecution"
        Resource = var.gold_state_machine_arn
      },
      {
        Effect   = "Allow"
        Action   = "sns:Publish"
        Resource = var.sns_topic_arn
      }
    ]
  })
}
