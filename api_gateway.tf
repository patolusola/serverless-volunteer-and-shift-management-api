resource "aws_apigatewayv2_api" "http_api" {
  name          = "volunteer-api"
  protocol_type = "HTTP"

  cors_configuration {
    allow_origins = [local.frontend_url]
    allow_methods = ["GET", "POST", "OPTIONS"]
    allow_headers = ["Content-Type", "Authorization"]
    max_age       = 300
  }
}

# Every route requires a valid Cognito token. Requests without one are
# rejected by API Gateway with 401 before they ever reach Lambda.
resource "aws_apigatewayv2_authorizer" "cognito" {
  api_id           = aws_apigatewayv2_api.http_api.id
  name             = "cognito-jwt"
  authorizer_type  = "JWT"
  identity_sources = ["$request.header.Authorization"]

  jwt_configuration {
    issuer   = "https://cognito-idp.${data.aws_region.current.name}.amazonaws.com/${aws_cognito_user_pool.staff.id}"
    audience = [aws_cognito_user_pool_client.frontend.id]
  }
}

resource "aws_apigatewayv2_integration" "lambda_integration" {
  api_id                 = aws_apigatewayv2_api.http_api.id
  integration_type       = "AWS_PROXY"
  integration_uri        = aws_lambda_function.api_lambda.invoke_arn
  payload_format_version = "2.0"
}

locals {
  # The old POST /login route is gone - Cognito handles sign-in now.
  api_routes = [
    "GET /me",
    "GET /locations",
    "POST /locations",
    "POST /locations/update",
    "GET /volunteers",
    "POST /volunteers",
    "POST /volunteers/update",
    "POST /volunteers/status",
    "POST /volunteers/password",
    "POST /volunteers/email",
    "GET /shifts",
    "POST /shifts/log",
    "POST /shifts/repeat",
    "POST /shifts/copy-week",
    "POST /shifts/publish",
    "POST /shifts/review",
    "POST /shifts/update",
    "POST /shifts/cancel",
    "POST /shifts/clock",
    "GET /timesheets",
    "POST /timesheets/adjust",
    "POST /timesheets/approve",
    "GET /leave",
    "POST /leave",
    "POST /leave/review",
    "POST /leave/cancel",
    "GET /leave/balance",
    "GET /open-shifts",
    "POST /open-shifts",
    "POST /open-shifts/claim",
    "POST /open-shifts/withdraw",
    "POST /open-shifts/decide",
    "POST /open-shifts/cancel",
    "GET /swaps",
    "GET /swaps/colleagues",
    "POST /swaps",
    "POST /swaps/respond",
    "POST /swaps/decide",
    "POST /swaps/cancel",
    "GET /availability",
    "GET /availability/team",
    "POST /availability/weekly",
    "POST /availability/date",
    "POST /availability/date/delete",
  ]
}

resource "aws_apigatewayv2_route" "routes" {
  for_each = toset(local.api_routes)

  api_id             = aws_apigatewayv2_api.http_api.id
  route_key          = each.value
  target             = "integrations/${aws_apigatewayv2_integration.lambda_integration.id}"
  authorization_type = "JWT"
  authorizer_id      = aws_apigatewayv2_authorizer.cognito.id
}

resource "aws_apigatewayv2_stage" "default_stage" {
  api_id      = aws_apigatewayv2_api.http_api.id
  name        = "$default"
  auto_deploy = true

  # Basic protection against someone hammering the API
  default_route_settings {
    throttling_burst_limit = 50
    throttling_rate_limit  = 20
  }
}

resource "aws_lambda_permission" "api_gw_permission" {
  statement_id  = "AllowExecutionFromAPIGateway"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api_lambda.function_name
  principal     = "apigateway.amazonaws.com"
  source_arn    = "${aws_apigatewayv2_api.http_api.execution_arn}/*/*"
}

output "api_url" {
  value       = aws_apigatewayv2_api.http_api.api_endpoint
  description = "The live web address for your API"
}

# Keep the existing routes (instead of deleting and recreating them) now that
# they are defined with for_each above.
moved {
  from = aws_apigatewayv2_route.post_volunteer
  to   = aws_apigatewayv2_route.routes["POST /volunteers"]
}
moved {
  from = aws_apigatewayv2_route.get_volunteers
  to   = aws_apigatewayv2_route.routes["GET /volunteers"]
}
moved {
  from = aws_apigatewayv2_route.post_volunteer_status
  to   = aws_apigatewayv2_route.routes["POST /volunteers/status"]
}
moved {
  from = aws_apigatewayv2_route.post_volunteer_password
  to   = aws_apigatewayv2_route.routes["POST /volunteers/password"]
}
moved {
  from = aws_apigatewayv2_route.get_shifts
  to   = aws_apigatewayv2_route.routes["GET /shifts"]
}
moved {
  from = aws_apigatewayv2_route.post_shift
  to   = aws_apigatewayv2_route.routes["POST /shifts/log"]
}
