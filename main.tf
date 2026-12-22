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
  job_arns            = [module.bronze_to_silver_job.job_arn, module.silver_to_gold_job.job_arn]
  silver_crawler_arn  = module.glue_catalog.silver_crawler_arn
  sns_topic_arn       = module.sns.topic_arn
  athena_workgroup    = module.athena.workgroup_name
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

# ── Bronze to silver: merge, validate, write typed Parquet ──
module "bronze_to_silver_job" {
  source          = "./modules/glue-job"
  job_name        = "${var.project_name}-bronze-to-silver"
  script_filename = "bronze_to_silver.py"
  role_arn        = module.iam.glue_role_arn
  bucket_name     = module.s3.bucket_name
}

# ── Silver to gold: each SQL file in gold_models/ becomes a gold table (Athena CTAS) ──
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

# ── Step Functions: the pipeline in one click ──
module "pipeline" {
  source               = "./modules/step-functions"
  name                 = "${var.project_name}-pipeline"
  role_arn             = module.iam.sfn_role_arn
  bronze_to_silver_job = module.bronze_to_silver_job.job_name
  silver_to_gold_job   = module.silver_to_gold_job.job_name
  crawler_name         = module.glue_catalog.silver_crawler_name
  sns_topic_arn        = module.sns.topic_arn
}

# ── EventBridge schedule (off unless enabled in tfvars) ──
module "schedule" {
  source            = "./modules/eventbridge"
  name              = var.project_name
  state_machine_arn = module.pipeline.state_machine_arn
  enabled           = var.schedule_enabled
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
