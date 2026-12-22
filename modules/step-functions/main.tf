resource "aws_sfn_state_machine" "pipeline" {
  name     = var.name
  role_arn = var.role_arn
  type     = "STANDARD"

  definition = templatefile("${path.module}/definition.asl.json", {
    bronze_to_silver_job = var.bronze_to_silver_job
    silver_to_gold_job   = var.silver_to_gold_job
    crawler_name         = var.crawler_name
    topic_arn            = var.sns_topic_arn
  })
}
