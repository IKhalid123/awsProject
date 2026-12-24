variable "name" { type = string }
variable "role_arn" { type = string }

variable "definition_file" {
  description = "File in definitions/: stream.asl.json, batch.asl.json, gold.asl.json or gold_redshift.asl.json"
  type        = string
}

variable "definition_vars" {
  description = "Values filled into the definition template (job names, crawler, topic and so on)"
  type        = map(string)
}
