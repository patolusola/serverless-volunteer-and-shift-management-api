#!/usr/bin/env bash
# Creates the first admin for an organisation (Cognito user + DynamoDB profile).
# Run once after the first deploy, from the repo root, with AWS credentials set:
#
#   ./scripts/create_admin.sh <STAFF_ID> "<Full Name>" <ORG_ID> <EMAIL>
#   e.g. ./scripts/create_admin.sh ADMIN "Pat Olusola" demo pat@gmail.com
#
# In AWS CloudShell (no Terraform there), pass the pool ID instead:
#   USER_POOL_ID=eu-west-2_XXXXXXX ./create_admin.sh ADMIN "Pat Olusola" demo pat@gmail.com
#
# You'll be asked for a temporary password (not shown, not saved in your shell
# history). You'll choose your real password the first time you sign in.
set -euo pipefail

if [[ $# -ne 4 ]]; then
  echo "Usage: $0 <STAFF_ID> \"<Full Name>\" <ORG_ID> <EMAIL>" >&2
  exit 1
fi

STAFF_ID=$(echo "$1" | tr '[:lower:]' '[:upper:]')
FULL_NAME="$2"
ORG_ID="$3"
EMAIL=$(echo "$4" | tr '[:upper:]' '[:lower:]')
REGION="${AWS_REGION:-eu-west-2}"
TABLE_NAME="${TABLE_NAME:-VolunteerManagement}"

# Pass USER_POOL_ID yourself (e.g. in AWS CloudShell), or let Terraform look it up.
USER_POOL_ID="${USER_POOL_ID:-$(terraform output -raw cognito_user_pool_id)}"

read -r -s -p "Temporary password (min 10 chars, upper + lower case + number): " TEMP_PASSWORD
echo

aws cognito-idp admin-create-user \
  --region "$REGION" \
  --user-pool-id "$USER_POOL_ID" \
  --username "$STAFF_ID" \
  --temporary-password "$TEMP_PASSWORD" \
  --message-action SUPPRESS \
  --user-attributes Name=name,Value="$FULL_NAME" Name=email,Value="$EMAIL" Name=email_verified,Value=true Name=custom:org_id,Value="$ORG_ID" \
  > /dev/null

aws cognito-idp admin-add-user-to-group \
  --region "$REGION" \
  --user-pool-id "$USER_POOL_ID" \
  --username "$STAFF_ID" \
  --group-name ADMIN

ITEM=$(jq -n \
  --arg org "$ORG_ID" --arg id "$STAFF_ID" --arg name "$FULL_NAME" --arg email "$EMAIL" \
  --arg now "$(date -u +%Y-%m-%dT%H:%M:%S+00:00)" \
  '{
    PK: {S: ("ORG#" + $org)}, SK: {S: ("STAFF#" + $id)},
    Type: {S: "STAFF"}, StaffId: {S: $id}, OrgId: {S: $org},
    FullName: {S: $name}, JobTitle: {S: "Administrator"}, Email: {S: $email}, Role: {S: "ADMIN"},
    IsActive: {BOOL: true}, CreatedAt: {S: $now}, CreatedBy: {S: "bootstrap"}
  }')

aws dynamodb put-item \
  --region "$REGION" \
  --table-name "$TABLE_NAME" \
  --item "$ITEM" \
  --condition-expression "attribute_not_exists(PK)"

echo "Admin $STAFF_ID created in organisation '$ORG_ID'."
echo "Sign in at your CloudFront URL and use $STAFF_ID as the username."