resource "aws_kms_key" "this" {
  description             = "${var.project_name} data lake encryption key"
  enable_key_rotation     = true
  deletion_window_in_days = 7 # shortest allowed, so teardown is quick
}

resource "aws_kms_alias" "this" {
  name          = "alias/${var.project_name}-data-lake"
  target_key_id = aws_kms_key.this.key_id
}
