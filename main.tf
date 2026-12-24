data "aws_caller_identity" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id

  # Names are fixed here so IAM can build ARNs without depending on the
  # resources themselves (which would create a dependency cycle).
  firehose_name       = "${var.project_name}-readings-stream"
  firehose_log_group  = "/aws/kinesisfirehose/${local.firehose_name}"
  alerts_log_group    = "/${var.project_name}/machine-alerts"
  iot_error_log_group = "/${var.project_name}/iot-rule-errors"
  metric_namespace    = "PredictiveMaintenance/Alerts"

  # The stream and batch state machines start the gold one. Its ARN is built from its fixed
  # name, so IAM does not depend on the state machine (which depends on IAM).
  gold_pipeline_name     = "${var.project_name}-gold-pipeline"
  gold_state_machine_arn = "arn:aws:states:${var.region}:${local.account_id}:stateMachine:${local.gold_pipeline_name}"
}

# ── Encryption key ──
module "kms" {
  source       = "./modules/kms"
  project_name = var.project_name
}

# ── S3 Data Lake ──
module "s3" {
  source      = "./modules/s3"
  bucket_name = var.bucket_name
  kms_key_arn = module.kms.key_arn
}

# ── SNS Notifications ──
module "sns" {
  source = "./modules/sns"
  name   = "${var.project_name}-notifications"
  email  = var.notification_email
}

# ── IAM Roles ──
module "iam" {
  source              = "./modules/iam"
  project_name        = var.project_name
  account_id          = local.account_id
  region              = var.region
  bucket_arn          = module.s3.bucket_arn
  kms_key_arn         = module.kms.key_arn
  firehose_name       = local.firehose_name
  firehose_log_group  = local.firehose_log_group
  alerts_log_group    = local.alerts_log_group
  iot_error_log_group = local.iot_error_log_group
  metric_namespace    = local.metric_namespace
  job_arns = [
    module.stream_to_silver_job.job_arn,
    module.batch_to_silver_job.job_arn,
    module.silver_to_gold_job.job_arn,
  ]
  silver_crawler_arns    = [module.glue_catalog.silver_stream_crawler_arn, module.glue_catalog.silver_batch_crawler_arn]
  extractor_function_arn = module.api_extractor.function_arn
  gold_state_machine_arn = local.gold_state_machine_arn
  sns_topic_arn          = module.sns.topic_arn
  athena_workgroup       = module.athena.workgroup_name
}

# ── Firehose: stream to S3 raw zone ──
module "firehose" {
  source         = "./modules/firehose"
  name           = local.firehose_name
  role_arn       = module.iam.firehose_role_arn
  bucket_arn     = module.s3.bucket_arn
  kms_key_arn    = module.kms.key_arn
  log_group_name = local.firehose_log_group
}

# ── IoT Core: topic rules for storage and alerts ──
module "iot" {
  source               = "./modules/iot"
  project_name         = var.project_name
  firehose_stream_name = module.firehose.stream_name
  rule_role_arn        = module.iam.iot_rule_role_arn
  alerts_log_group     = local.alerts_log_group
  error_log_group      = local.iot_error_log_group
  metric_namespace     = local.metric_namespace
}

# ── CloudWatch alarms ──
module "monitoring" {
  source            = "./modules/monitoring"
  project_name      = var.project_name
  sns_topic_arn     = module.sns.topic_arn
  metric_namespace  = local.metric_namespace
  critical_rule_ids = module.iot.critical_rule_ids
  firehose_name     = module.firehose.stream_name
}

# ── Glue Data Catalog: bronze, silver and gold databases, and the crawlers ──
module "glue_catalog" {
  source       = "./modules/glue-catalog"
  project_name = var.project_name
  role_arn     = module.iam.glue_role_arn
  bucket_name  = module.s3.bucket_name
}

# ── Extraction method 2: a fake maintenance system (API Gateway + Lambda) and the Lambda that pulls it ──
module "source_api" {
  source = "./modules/source-api"
  name   = var.project_name
}

module "api_extractor" {
  source            = "./modules/api-extractor"
  name              = var.project_name
  api_base_url      = module.source_api.base_url
  api_execution_arn = module.source_api.execution_arn
  bucket_name       = module.s3.bucket_name
  bucket_arn        = module.s3.bucket_arn
  kms_key_arn       = module.kms.key_arn
}

# ── STREAM pipeline: bronze (IoT via Firehose) to silver ──
module "stream_to_silver_job" {
  source          = "./modules/glue-job"
  job_name        = "${var.project_name}-stream-to-silver"
  script_filename = "stream_to_silver.py"
  role_arn        = module.iam.glue_role_arn
  bucket_name     = module.s3.bucket_name
}

# ── BATCH pipeline: bronze (CSV files and the API extracts) to silver, with strict checks ──
module "batch_to_silver_job" {
  source          = "./modules/glue-job"
  job_name        = "${var.project_name}-batch-to-silver"
  script_filename = "batch_to_silver.py"
  role_arn        = module.iam.glue_role_arn
  bucket_name     = module.s3.bucket_name
}

# ── GOLD (shared): each SQL file in gold_models/ becomes a gold table (Athena CTAS) ──
# 00_fact_readings merges both silver reading tables; the other models read from it.
locals {
  gold_model_files = fileset("${path.root}/gold_models", "*.sql")
  gold_tables      = [for f in local.gold_model_files : regex("^[0-9]*_?(.+)\\.sql$", f)[0]]
}

module "silver_to_gold_job" {
  source          = "./modules/glue-job"
  job_name        = "${var.project_name}-silver-to-gold"
  script_filename = "silver_to_gold.py"
  role_arn        = module.iam.glue_role_arn
  bucket_name     = module.s3.bucket_name
  timeout         = 15

  extra_arguments = {
    "--SILVER_DATABASE" = module.glue_catalog.silver_database
    "--GOLD_DATABASE"   = module.glue_catalog.gold_database
    "--WORKGROUP"       = module.athena.workgroup_name
  }
  extra_files = { for f in local.gold_model_files : "scripts/gold/${f}" => "${path.root}/gold_models/${f}" }
}

# ── Athena workgroup and saved queries ──
module "athena" {
  source          = "./modules/athena"
  name            = "${var.project_name}-workgroup"
  bucket_name     = module.s3.bucket_name
  kms_key_arn     = module.kms.key_arn
  silver_database = module.glue_catalog.silver_database
  gold_database   = module.glue_catalog.gold_database
  gold_tables     = local.gold_tables
}

# ── Optional serving layer: Redshift Serverless, loaded from gold ──
module "redshift" {
  count  = var.enable_redshift ? 1 : 0
  source = "./modules/redshift"

  name          = var.project_name
  region        = var.region
  account_id    = local.account_id
  bucket_arn    = module.s3.bucket_arn
  kms_key_arn   = module.kms.key_arn
  gold_database = module.glue_catalog.gold_database
  sfn_role_name = module.iam.sfn_role_name
  subnet_ids    = var.redshift_subnet_ids
}

locals {
  # One DROP and one CREATE per gold table, run as a single transaction by the gold state machine.
  redshift_sqls = concat(
    ["CREATE SCHEMA IF NOT EXISTS gold"],
    flatten([for t in local.gold_tables : [
      "DROP TABLE IF EXISTS gold.${t}",
      "CREATE TABLE gold.${t} AS SELECT * FROM gold_lake.${t}",
    ]])
  )
}

# ── Step Functions: three state machines, one per pipeline ──
module "stream_pipeline" {
  source          = "./modules/step-functions"
  name            = "${var.project_name}-stream-pipeline"
  role_arn        = module.iam.sfn_role_arn
  definition_file = "stream.asl.json"
  definition_vars = {
    pipeline_label         = "Stream"
    silver_job             = module.stream_to_silver_job.job_name
    crawler_name           = module.glue_catalog.silver_stream_crawler_name
    gold_state_machine_arn = local.gold_state_machine_arn
    topic_arn              = module.sns.topic_arn
  }
}

module "batch_pipeline" {
  source          = "./modules/step-functions"
  name            = "${var.project_name}-batch-pipeline"
  role_arn        = module.iam.sfn_role_arn
  definition_file = "batch.asl.json"
  definition_vars = {
    pipeline_label         = "Batch"
    extractor_function     = module.api_extractor.function_name
    silver_job             = module.batch_to_silver_job.job_name
    crawler_name           = module.glue_catalog.silver_batch_crawler_name
    gold_state_machine_arn = local.gold_state_machine_arn
    topic_arn              = module.sns.topic_arn
  }
}

module "gold_pipeline" {
  source          = "./modules/step-functions"
  name            = local.gold_pipeline_name
  role_arn        = module.iam.sfn_role_arn
  definition_file = var.enable_redshift ? "gold_redshift.asl.json" : "gold.asl.json"
  definition_vars = {
    pipeline_label      = "Gold"
    gold_job            = module.silver_to_gold_job.job_name
    topic_arn           = module.sns.topic_arn
    region              = var.region
    gold_database       = module.glue_catalog.gold_database
    redshift_workgroup  = try(module.redshift[0].workgroup_name, "")
    redshift_database   = try(module.redshift[0].database_name, "")
    redshift_secret_arn = try(module.redshift[0].secret_arn, "")
    redshift_role_arn   = try(module.redshift[0].spectrum_role_arn, "")
    redshift_sqls_json  = jsonencode(local.redshift_sqls)
  }
}

# ── EventBridge schedules (both off unless enabled in tfvars) ──
module "stream_schedule" {
  source              = "./modules/eventbridge"
  name                = "${var.project_name}-stream"
  description         = "Runs the stream pipeline (IoT readings to silver, then gold)"
  state_machine_arn   = module.stream_pipeline.state_machine_arn
  schedule_expression = "rate(30 minutes)"
  enabled             = var.stream_schedule_enabled
}

module "batch_schedule" {
  source            = "./modules/eventbridge"
  name              = "${var.project_name}-batch"
  description       = "Runs the batch pipeline (API extract and CSV history to silver, then gold)"
  state_machine_arn = module.batch_pipeline.state_machine_arn
  enabled           = var.batch_schedule_enabled
}

# ── Optional: let the QuickSight service role read the gold data ──
module "quicksight_access" {
  source      = "./modules/quicksight-access"
  role_name   = var.quicksight_role_name
  account_id  = local.account_id
  region      = var.region
  bucket_arn  = module.s3.bucket_arn
  kms_key_arn = module.kms.key_arn
  database    = module.glue_catalog.gold_database
  workgroup   = module.athena.workgroup_name
}

# ── Live CloudWatch dashboard for the streaming path ──
module "dashboard" {
  source              = "./modules/dashboard"
  name                = "${var.project_name}-live"
  region              = var.region
  metric_namespace    = local.metric_namespace
  alert_rule_ids      = module.iot.all_rule_ids
  telemetry_rule_name = module.iot.telemetry_rule_name
  firehose_name       = module.firehose.stream_name
  alerts_log_group    = local.alerts_log_group
  alarm_arns          = [module.monitoring.critical_alarm_arn, module.monitoring.firehose_alarm_arn]
}
