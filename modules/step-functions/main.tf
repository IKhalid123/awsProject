# One state machine. The definition file decides which pipeline it is (stream, batch or gold);
# the names of the jobs, crawler and so on are filled into the template.
resource "aws_sfn_state_machine" "this" {
  name     = var.name
  role_arn = var.role_arn
  type     = "STANDARD"

  definition = templatefile("${path.module}/definitions/${var.definition_file}", var.definition_vars)
}
