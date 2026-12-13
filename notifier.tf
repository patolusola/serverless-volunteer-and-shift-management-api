# ---------------------------------------------------------------------------
# Email notifications
#
#   DynamoDB table ──stream──► Notifier Lambda ──► Amazon SES ──► inbox
#                                    │
#                                    └── records that keep failing ──► SQS dead-letter queue
# ---------------------------------------------------------------------------

# The "From" address. Terraform registers it with SES, and AWS emails it a
# verification link that must be clicked once before anything can be sent.
resource "aws_sesv2_email_identity" "sender" {
  email_identity = var.sender_email
}

# Holds details of stream records that still failed after all retries,
# so nothing is silently lost.
resource "aws_sqs_queue" "notifier_dlq" {
  name                      = "shift-manager-notifier-dlq"
  message_retention_seconds = 1209600 # 14 days
  sqs_managed_sse_enabled   = true
}

data "archive_file" "notifier_zip" {
  type        = "zip"
  source_dir  = "${path.module}/notifier"
  output_path = "${path.module}/build/notifier.zip"
  excludes    = ["__pycache__"]
}

resource "aws_iam_role" "notifier_role" {
  name = "shift_manager_notifier_role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action    = "sts:AssumeRole"
      Effect    = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "notifier_policy" {
  name = "shift_manager_notifier_policy"
  role = aws_iam_role.notifier_role.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        # Read the change stream
        Effect = "Allow"
        Action = [
          "dynamodb:DescribeStream",
          "dynamodb:GetRecords",
          "dynamodb:GetShardIterator",
          "dynamodb:ListStreams",
        ]
        Resource = aws_dynamodb_table.volunteer_table.stream_arn
      },
      {
        # Look up staff/admin email addresses (read-only)
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:Query"]
        Resource = aws_dynamodb_table.volunteer_table.arn
      },
      {
        # Send only through identities verified in this account. (While SES is
        # in sandbox mode, AWS also checks the verified *recipient* identities,
        # so this can't be narrowed to just the sender.)
        Effect   = "Allow"
        Action   = ["ses:SendEmail"]
        Resource = "arn:aws:ses:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:identity/*"
      },
      {
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = aws_sqs_queue.notifier_dlq.arn
      },
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents",
        ]
        Resource = "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:/aws/lambda/ShiftManagerNotifier:*"
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "notifier" {
  name              = "/aws/lambda/ShiftManagerNotifier"
  retention_in_days = 30
}

resource "aws_lambda_function" "notifier" {
  filename         = data.archive_file.notifier_zip.output_path
  function_name    = "ShiftManagerNotifier"
  role             = aws_iam_role.notifier_role.arn
  handler          = "notifier.lambda_handler"
  source_code_hash = data.archive_file.notifier_zip.output_base64sha256
  runtime          = "python3.12"
  timeout          = 30

  environment {
    variables = {
      TABLE_NAME   = aws_dynamodb_table.volunteer_table.name
      SENDER_EMAIL = var.sender_email
      APP_URL      = "${local.frontend_url}/"
    }
  }

  depends_on = [aws_cloudwatch_log_group.notifier]
}

resource "aws_lambda_event_source_mapping" "notifier_stream" {
  event_source_arn  = aws_dynamodb_table.volunteer_table.stream_arn
  function_name     = aws_lambda_function.notifier.arn
  starting_position = "LATEST"

  batch_size                         = 10
  maximum_batching_window_in_seconds = 5
  maximum_retry_attempts             = 3
  bisect_batch_on_function_error     = true
  function_response_types            = ["ReportBatchItemFailures"]

  # Only wake the Lambda for shift, staff and leave records that were created or changed
  filter_criteria {
    filter {
      pattern = jsonencode({
        eventName = ["INSERT", "MODIFY"]
        dynamodb = {
          NewImage = {
            Type = { S = ["SHIFT", "STAFF", "LEAVE", "NOTICE"] }
          }
        }
      })
    }
  }

  destination_config {
    on_failure {
      destination_arn = aws_sqs_queue.notifier_dlq.arn
    }
  }

  depends_on = [aws_iam_role_policy.notifier_policy]
}

output "notifier_dlq_url" {
  value       = aws_sqs_queue.notifier_dlq.url
  description = "Failed notification records end up here"
}
