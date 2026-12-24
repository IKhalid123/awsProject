output "workgroup_name" { value = aws_redshiftserverless_workgroup.this.workgroup_name }
output "database_name" { value = aws_redshiftserverless_namespace.this.db_name }
output "secret_arn" { value = aws_redshiftserverless_namespace.this.admin_password_secret_arn }
output "spectrum_role_arn" { value = aws_iam_role.spectrum.arn }

# The policy that lets the state machine use the Data API must exist before the first run.
output "sfn_policy_id" { value = aws_iam_role_policy.sfn_redshift.id }
