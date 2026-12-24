output "base_url" { value = aws_apigatewayv2_api.api.api_endpoint }
output "execution_arn" { value = aws_apigatewayv2_api.api.execution_arn }
output "function_name" { value = aws_lambda_function.api.function_name }
