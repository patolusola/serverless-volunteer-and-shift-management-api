# Single-table design. Every key starts with the organisation ID, so one
# organisation can never read another's data.
#
#   Staff profile : PK = ORG#<org>                 SK = STAFF#<staff_id>
#   Shift         : PK = ORG#<org>#STAFF#<staff_id> SK = SHIFT#<date>#<shift_id>
#                   GSI1PK = ORG#<org>#SHIFTS       GSI1SK = <date>#<staff_id>#<shift_id>
#
# - "list staff in my org"        -> Query PK = ORG#<org>
# - "my shifts"                   -> Query PK = ORG#<org>#STAFF#<me>
# - "all shifts in my org" (admin) -> Query GSI1 (sorted by date, ready for calendar views)
resource "aws_dynamodb_table" "volunteer_table" {
  name         = "VolunteerManagement"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "PK"
  range_key    = "SK"

  attribute {
    name = "PK"
    type = "S"
  }

  attribute {
    name = "SK"
    type = "S"
  }

  attribute {
    name = "GSI1PK"
    type = "S"
  }

  attribute {
    name = "GSI1SK"
    type = "S"
  }

  global_secondary_index {
    name            = "GSI1"
    hash_key        = "GSI1PK"
    range_key       = "GSI1SK"
    projection_type = "ALL"
  }

  point_in_time_recovery {
    enabled = true
  }

  # Publishes every change to a stream; the email notifier listens to it.
  stream_enabled   = true
  stream_view_type = "NEW_AND_OLD_IMAGES"

  # Short-lived records (e.g. queued email notices) delete themselves
  ttl {
    attribute_name = "ExpiresAt"
    enabled        = true
  }
}

# NOTE: the hard-coded admin account that used to live here has been removed.
# Create your first admin with scripts/create_admin.sh (see README).
