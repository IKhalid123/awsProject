# Extraction method 2: a Lambda function calls the maintenance API (signed with its IAM role),
# pages through every endpoint and lands the responses, untouched, in the bronze layer.
locals {
  function_name = "${var.name}-api-extractor"
}

data "archive_file" "extractor" {
  type        = "zip"
  output_path = "${path.module}/build/api_extractor.zip"

  source {
    content  = file("${path.module}/src/api_extractor.py")
    filename = "api_extractor.py"
  }
}

resource "aws_cloudwatch_log_group" "extractor" {
  name              = "/aws/lambda/${local.function_name}"
  retention_in_days = 7
}

resource "aws_iam_role" "extractor" {
  name = "${local.function_name}-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "extractor" {
  name = "extract-api-to-bronze"
  role = aws_iam_role.extractor.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "CallTheMaintenanceApi"
        Effect   = "Allow"
        Action   = "execute-api:Invoke"
        Resource = "${var.api_execution_arn}/*/GET/*"
      },
      {
        Sid      = "WriteOnlyTheApiBronzePrefix"
        Effect   = "Allow"
        Action   = "s3:PutObject"
        Resource = "${var.bucket_arn}/bronze/api/*"
      },
      {
        Effect   = "Allow"
        Action   = ["kms:GenerateDataKey", "kms:Decrypt"]
        Resource = var.kms_key_arn
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.extractor.arn}:*"
      }
    ]
  })
}

resource "aws_lambda_function" "extractor" {
  function_name    = local.function_name
  role             = aws_iam_role.extractor.arn
  runtime          = "python3.12"
  handler          = "api_extractor.handler"
  filename         = data.archive_file.extractor.output_path
  source_code_hash = data.archive_file.extractor.output_base64sha256
  memory_size      = 128
  timeout          = 60

  environment {
    variables = {
      API_BASE_URL = var.api_base_url
      BUCKET_NAME  = var.bucket_name
    }
  }

  depends_on = [aws_cloudwatch_log_group.extractor, aws_iam_role_policy.extractor]
}
