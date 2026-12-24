output "s3_bucket" { value = module.s3.bucket_name }
output "kms_key_arn" { value = module.kms.key_arn }
output "firehose_stream" { value = module.firehose.stream_name }
output "iot_endpoint" { value = data.aws_iot_endpoint.data.endpoint_address }
output "sns_topic" { value = module.sns.topic_arn }
output "alerts_log_group" { value = local.alerts_log_group }
output "replay_command" {
  value = "python scripts/replay.py --profile ${var.sso_profile} --region ${var.region} --endpoint https://${data.aws_iot_endpoint.data.endpoint_address} --rate 20"
}
output "bronze_database" { value = module.glue_catalog.bronze_database }
output "silver_database" { value = module.glue_catalog.silver_database }
output "gold_database" { value = module.glue_catalog.gold_database }
output "bronze_crawler" { value = module.glue_catalog.bronze_crawler_name }
output "silver_stream_crawler" { value = module.glue_catalog.silver_stream_crawler_name }
output "silver_batch_crawler" { value = module.glue_catalog.silver_batch_crawler_name }
output "stream_to_silver_job" { value = module.stream_to_silver_job.job_name }
output "batch_to_silver_job" { value = module.batch_to_silver_job.job_name }
output "silver_to_gold_job" { value = module.silver_to_gold_job.job_name }
output "athena_workgroup" { value = module.athena.workgroup_name }
output "api_base_url" { value = module.source_api.base_url }
output "api_extractor_function" { value = module.api_extractor.function_name }
output "stream_pipeline_arn" { value = module.stream_pipeline.state_machine_arn }
output "batch_pipeline_arn" { value = module.batch_pipeline.state_machine_arn }
output "gold_pipeline_arn" { value = module.gold_pipeline.state_machine_arn }
output "start_batch_pipeline_command" {
  value = "aws stepfunctions start-execution --state-machine-arn ${module.batch_pipeline.state_machine_arn} --region ${var.region} --profile ${var.sso_profile}"
}
output "start_stream_pipeline_command" {
  value = "aws stepfunctions start-execution --state-machine-arn ${module.stream_pipeline.state_machine_arn} --region ${var.region} --profile ${var.sso_profile}"
}
output "redshift_workgroup" { value = try(module.redshift[0].workgroup_name, "") }
output "redshift_database" { value = try(module.redshift[0].database_name, "") }
output "redshift_secret_arn" { value = try(module.redshift[0].secret_arn, "") }
output "live_dashboard_url" {
  value = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards:name=${module.dashboard.dashboard_name}"
}
