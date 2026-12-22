output "s3_bucket" { value = module.s3.bucket_name }
output "kms_key_arn" { value = module.kms.key_arn }
output "firehose_stream" { value = module.firehose.stream_name }
output "iot_endpoint" { value = data.aws_iot_endpoint.data.endpoint_address }
output "sns_topic" { value = module.sns.topic_arn }
output "alerts_log_group" { value = local.alerts_log_group }
output "replay_command" {
  value = "python scripts/replay.py --profile ${var.sso_profile} --region ${var.region} --endpoint https://${data.aws_iot_endpoint.data.endpoint_address} --rate 20"
}
output "raw_database" { value = module.glue_catalog.raw_database }
output "curated_database" { value = module.glue_catalog.curated_database }
output "raw_crawler" { value = module.glue_catalog.raw_crawler_name }
output "curated_crawler" { value = module.glue_catalog.curated_crawler_name }
output "curate_job" { value = module.curate_job.job_name }
output "athena_workgroup" { value = module.athena.workgroup_name }
output "pipeline_arn" { value = module.pipeline.state_machine_arn }
output "start_pipeline_command" {
  value = "aws stepfunctions start-execution --state-machine-arn ${module.pipeline.state_machine_arn} --region ${var.region} --profile ${var.sso_profile}"
}
output "live_dashboard_url" {
  value = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards:name=${module.dashboard.dashboard_name}"
}
