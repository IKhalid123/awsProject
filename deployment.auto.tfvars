# Settings that Jenkins deploys. Change a value, commit and push: the next build plans and applies it.
# (Terraform loads *.auto.tfvars by itself, so this also applies to local runs.)

# Redshift Serverless as the serving layer. Roll it out as a second step, after the pipelines are
# working: set to true, push, approve the plan. Set back to false to remove it.
enable_redshift = false
