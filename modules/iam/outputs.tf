# depends_on makes consumers wait for the policy as well as the role,
# which avoids "unable to assume role" errors on a first apply.
output "firehose_role_arn" {
  value      = aws_iam_role.firehose.arn
  depends_on = [aws_iam_role_policy.firehose]
}

output "iot_rule_role_arn" {
  value      = aws_iam_role.iot_rule.arn
  depends_on = [aws_iam_role_policy.iot_rule]
}

output "glue_role_arn" {
  value      = aws_iam_role.glue.arn
  depends_on = [aws_iam_role_policy.glue_data, aws_iam_role_policy_attachment.glue_service]
}

output "sfn_role_arn" {
  value      = aws_iam_role.sfn.arn
  depends_on = [aws_iam_role_policy.sfn]
}

output "sfn_role_name" {
  value      = aws_iam_role.sfn.name
  depends_on = [aws_iam_role_policy.sfn]
}
