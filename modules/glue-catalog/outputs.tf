output "raw_database" { value = aws_glue_catalog_database.raw.name }
output "curated_database" { value = aws_glue_catalog_database.curated.name }
output "raw_crawler_name" { value = aws_glue_crawler.raw.name }
output "curated_crawler_name" { value = aws_glue_crawler.curated.name }
output "curated_crawler_arn" { value = aws_glue_crawler.curated.arn }
