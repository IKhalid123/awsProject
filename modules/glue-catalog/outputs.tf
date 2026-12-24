output "bronze_database" { value = aws_glue_catalog_database.bronze.name }
output "silver_database" { value = aws_glue_catalog_database.silver.name }
output "gold_database" { value = aws_glue_catalog_database.gold.name }
output "bronze_crawler_name" { value = aws_glue_crawler.bronze.name }
output "silver_stream_crawler_name" { value = aws_glue_crawler.silver_stream.name }
output "silver_stream_crawler_arn" { value = aws_glue_crawler.silver_stream.arn }
output "silver_batch_crawler_name" { value = aws_glue_crawler.silver_batch.name }
output "silver_batch_crawler_arn" { value = aws_glue_crawler.silver_batch.arn }
