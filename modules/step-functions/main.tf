resource "aws_sfn_state_machine" "pipeline" {
  name     = var.name
  role_arn = var.role_arn
  type     = "STANDARD"

  definition = templatefile("${path.module}/definition.asl.json", {
    job_name     = var.job_name
    crawler_name = var.crawler_name
    topic_arn    = var.sns_topic_arn
  })
}
