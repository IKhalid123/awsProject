resource "aws_cloudwatch_dashboard" "live" {
  dashboard_name = var.name
  dashboard_body = jsonencode({ widgets = local.widgets })
}
