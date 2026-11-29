# Amazon Cognito handles sign-in, password storage, password resets and tokens.
# The API only accepts requests that carry a valid token issued by this user pool.

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}

locals {
  frontend_url = "https://${aws_cloudfront_distribution.frontend_cdn.domain_name}"
}

resource "aws_cognito_user_pool" "staff" {
  name = "shift-manager-staff"

  # Staff sign in with their Staff ID as the username (case-insensitive).
  username_configuration {
    case_sensitive = false
  }

  # Only admins can create accounts - there is no public sign-up.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  password_policy {
    minimum_length                   = 10
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = false
    temporary_password_validity_days = 7
  }

  # The organisation a user belongs to. Set by the API when an admin creates
  # the user; users cannot change it themselves (see write_attributes below).
  schema {
    name                     = "org_id"
    attribute_data_type      = "String"
    mutable                  = true
    developer_only_attribute = false

    string_attribute_constraints {
      min_length = 1
      max_length = 64
    }
  }

  # Accounts are managed by admins, so there is no self-service email recovery.
  account_recovery_setting {
    recovery_mechanism {
      name     = "admin_only"
      priority = 1
    }
  }

  deletion_protection = "INACTIVE" # set to "ACTIVE" once you have real users
}

resource "aws_cognito_user_pool_client" "frontend" {
  name         = "shift-manager-frontend"
  user_pool_id = aws_cognito_user_pool.staff.id

  generate_secret = false # browser apps can't keep secrets; PKCE is used instead

  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = ["openid", "profile"]
  supported_identity_providers         = ["COGNITO"]

  callback_urls = ["${local.frontend_url}/"]
  logout_urls   = ["${local.frontend_url}/"]

  explicit_auth_flows = [
    "ALLOW_USER_SRP_AUTH",
    "ALLOW_REFRESH_TOKEN_AUTH",
  ]

  id_token_validity     = 60
  access_token_validity = 60
  token_validity_units {
    id_token      = "minutes"
    access_token  = "minutes"
    refresh_token = "days"
  }
  refresh_token_validity = 1

  prevent_user_existence_errors = "ENABLED"

  read_attributes  = ["name", "email", "email_verified", "custom:org_id"]
  write_attributes = ["name"] # org_id is deliberately NOT user-writable
}

# Hosted sign-in page: https://<prefix>.auth.<region>.amazoncognito.com
resource "aws_cognito_user_pool_domain" "staff" {
  domain       = "shift-manager-${data.aws_caller_identity.current.account_id}"
  user_pool_id = aws_cognito_user_pool.staff.id
}

resource "aws_cognito_user_group" "admin" {
  name         = "ADMIN"
  user_pool_id = aws_cognito_user_pool.staff.id
  description  = "Manages locations, staff and every shift in their organisation"
}

resource "aws_cognito_user_group" "manager" {
  name         = "MANAGER"
  user_pool_id = aws_cognito_user_pool.staff.id
  description  = "Manages the staff and shifts at their assigned locations"
}

resource "aws_cognito_user_group" "staff" {
  name         = "STAFF"
  user_pool_id = aws_cognito_user_pool.staff.id
  description  = "Requests and views their own shifts"
}

output "cognito_user_pool_id" {
  value = aws_cognito_user_pool.staff.id
}

output "cognito_client_id" {
  value = aws_cognito_user_pool_client.frontend.id
}

output "cognito_domain" {
  value = "https://${aws_cognito_user_pool_domain.staff.domain}.auth.${data.aws_region.current.name}.amazoncognito.com"
}

output "frontend_url" {
  value = local.frontend_url
}