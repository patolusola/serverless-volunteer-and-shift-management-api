
import json
import os
import re
import uuid
from datetime import date as date_cls
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table(os.environ.get("TABLE_NAME", "VolunteerManagement"))
cognito = boto3.client("cognito-idp")
USER_POOL_ID = os.environ.get("USER_POOL_ID", "")

ROLES = {"ADMIN", "STAFF"}
SHIFT_TYPES = {"MORNING_SHIFT", "AFTERNOON_SHIFT", "NIGHT_SHIFT"}
SHIFT_STATUSES = {"SCHEDULED", "IN_PROGRESS", "COMPLETED"}
STAFF_ID_RE = re.compile(r"^[A-Z0-9_-]{2,32}$")
MAX_NAME_LEN = 100


# ---------------------------------------------------------------- helpers
class DecimalEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        return super().default(obj)


def response(status_code, body):
    # CORS headers are added by API Gateway's cors_configuration.
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, cls=DecimalEncoder),
    }


class ApiError(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def staff_profile_key(org_id, staff_id):
    return {"PK": f"ORG#{org_id}", "SK": f"STAFF#{staff_id}"}


def staff_shifts_pk(org_id, staff_id):
    return f"ORG#{org_id}#STAFF#{staff_id}"


def org_shifts_gsi_pk(org_id):
    return f"ORG#{org_id}#SHIFTS"


def parse_groups(raw):
    """HTTP API passes list claims as a string like "[ADMIN STAFF]"."""
    if isinstance(raw, list):
        return {str(g).upper() for g in raw}
    if not raw:
        return set()
    return {g.upper() for g in re.split(r"[\s,]+", str(raw).strip("[]")) if g}


def query_all(**kwargs):
    """Query that follows pagination so results are never silently cut off."""
    items = []
    while True:
        result = table.query(**kwargs)
        items.extend(result.get("Items", []))
        last_key = result.get("LastEvaluatedKey")
        if not last_key:
            return items
        kwargs["ExclusiveStartKey"] = last_key


def clean_staff_id(value):
    staff_id = str(value or "").strip().upper()
    if not STAFF_ID_RE.match(staff_id):
        raise ApiError(400, "Staff ID must be 2-32 characters: letters, numbers, '-' or '_'.")
    return staff_id


# ---------------------------------------------------------------- caller
class Caller:
    def __init__(self, staff_id, org_id, role, full_name):
        self.staff_id = staff_id
        self.org_id = org_id
        self.role = role
        self.full_name = full_name

    @property
    def is_admin(self):
        return self.role == "ADMIN"


def get_caller(event):
    claims = (
        event.get("requestContext", {})
        .get("authorizer", {})
        .get("jwt", {})
        .get("claims", {})
    )
    staff_id = str(claims.get("cognito:username", "")).upper()
    org_id = claims.get("custom:org_id")
    if not staff_id or not org_id:
        raise ApiError(401, "Not signed in.")

    # Look up the profile on every request so a deactivated account loses
    # access immediately, even if its token has not expired yet.
    profile = table.get_item(Key=staff_profile_key(org_id, staff_id)).get("Item")
    if not profile or profile.get("IsActive") is False:
        raise ApiError(403, "Your account is not active. Contact your administrator.")

    groups = parse_groups(claims.get("cognito:groups"))
    role = "ADMIN" if "ADMIN" in groups else "STAFF"
    return Caller(staff_id, org_id, role, profile.get("FullName", ""))


def require_admin(caller):
    if not caller.is_admin:
        raise ApiError(403, "Only administrators can do this.")


# ---------------------------------------------------------------- routes
def get_me(caller, body, query):
    return response(200, {
        "staff_id": caller.staff_id,
        "full_name": caller.full_name,
        "role": caller.role,
        "org_id": caller.org_id,
    })


def list_staff(caller, body, query):
    require_admin(caller)
    items = query_all(
        KeyConditionExpression=Key("PK").eq(f"ORG#{caller.org_id}") & Key("SK").begins_with("STAFF#")
    )
    staff = [
        {
            "staff_id": item["StaffId"],
            "full_name": item.get("FullName", ""),
            "job_title": item.get("JobTitle", ""),
            "role": item.get("Role", "STAFF"),
            "is_active": item.get("IsActive", True),
        }
        for item in items
    ]
    return response(200, {"volunteers": staff})


def create_staff(caller, body, query):
    require_admin(caller)
    staff_id = clean_staff_id(body.get("staff_id"))
    full_name = str(body.get("full_name") or "").strip()[:MAX_NAME_LEN]
    job_title = str(body.get("job_title") or "").strip()[:MAX_NAME_LEN]
    role = str(body.get("role") or "STAFF").strip().upper()
    temp_password = str(body.get("password") or "")

    if not full_name:
        raise ApiError(400, "Full name is required.")
    if role not in ROLES:
        raise ApiError(400, f"Role must be one of: {', '.join(sorted(ROLES))}.")
    if not temp_password:
        raise ApiError(400, "A temporary password is required.")

    # 1) Create the sign-in account. The user must choose a new password
    #    the first time they sign in.
    try:
        cognito.admin_create_user(
            UserPoolId=USER_POOL_ID,
            Username=staff_id,
            TemporaryPassword=temp_password,
            MessageAction="SUPPRESS",
            UserAttributes=[
                {"Name": "name", "Value": full_name},
                {"Name": "custom:org_id", "Value": caller.org_id},
            ],
        )
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code == "UsernameExistsException":
            raise ApiError(409, f"Staff ID '{staff_id}' is already taken.")
        if code == "InvalidPasswordException":
            raise ApiError(400, "Temporary password must be at least 10 characters with upper case, lower case and a number.")
        raise

    # 2) Store the profile. If anything fails, remove the Cognito user so we
    #    never end up with half-created staff.
    try:
        cognito.admin_add_user_to_group(UserPoolId=USER_POOL_ID, Username=staff_id, GroupName=role)
        table.put_item(
            Item={
                **staff_profile_key(caller.org_id, staff_id),
                "Type": "STAFF",
                "StaffId": staff_id,
                "OrgId": caller.org_id,
                "FullName": full_name,
                "JobTitle": job_title,
                "Role": role,
                "IsActive": True,
                "CreatedAt": now_iso(),
                "CreatedBy": caller.staff_id,
            },
            ConditionExpression="attribute_not_exists(PK)",
        )
    except Exception:
        cognito.admin_delete_user(UserPoolId=USER_POOL_ID, Username=staff_id)
        raise

    return response(201, {"message": f"Staff {staff_id} ({full_name}) registered as {role}."})


def set_staff_status(caller, body, query):
    require_admin(caller)
    staff_id = clean_staff_id(body.get("staff_id"))
    is_active = body.get("is_active")
    if not isinstance(is_active, bool):
        raise ApiError(400, "is_active must be true or false.")
    if staff_id == caller.staff_id and not is_active:
        raise ApiError(400, "You can't deactivate your own account.")

    try:
        table.update_item(
            Key=staff_profile_key(caller.org_id, staff_id),
            UpdateExpression="SET IsActive = :v, UpdatedAt = :t, UpdatedBy = :by",
            ConditionExpression="attribute_exists(PK)",  # must be in the caller's org
            ExpressionAttributeValues={":v": is_active, ":t": now_iso(), ":by": caller.staff_id},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(404, f"Staff ID '{staff_id}' not found.")
        raise

    if is_active:
        cognito.admin_enable_user(UserPoolId=USER_POOL_ID, Username=staff_id)
    else:
        cognito.admin_disable_user(UserPoolId=USER_POOL_ID, Username=staff_id)
        cognito.admin_user_global_sign_out(UserPoolId=USER_POOL_ID, Username=staff_id)

    word = "activated" if is_active else "deactivated"
    return response(200, {"message": f"Staff {staff_id} has been {word}."})


def reset_staff_password(caller, body, query):
    require_admin(caller)
    staff_id = clean_staff_id(body.get("staff_id"))
    temp_password = str(body.get("password") or "")
    if not temp_password:
        raise ApiError(400, "A temporary password is required.")

    profile = table.get_item(Key=staff_profile_key(caller.org_id, staff_id)).get("Item")
    if not profile:  # not in the caller's organisation
        raise ApiError(404, f"Staff ID '{staff_id}' not found.")

    try:
        # Permanent=False: the user must choose a new password at next sign-in.
        cognito.admin_set_user_password(
            UserPoolId=USER_POOL_ID, Username=staff_id, Password=temp_password, Permanent=False
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "InvalidPasswordException":
            raise ApiError(400, "Temporary password must be at least 10 characters with upper case, lower case and a number.")
        raise
    cognito.admin_user_global_sign_out(UserPoolId=USER_POOL_ID, Username=staff_id)
    return response(200, {"message": f"Temporary password set for {staff_id}. They'll choose a new one at next sign-in."})


def log_shift(caller, body, query):
    # Staff can only log shifts for themselves; admins can log for anyone in their org.
    if caller.is_admin and body.get("staff_id"):
        staff_id = clean_staff_id(body.get("staff_id"))
    else:
        staff_id = caller.staff_id

    shift_date = str(body.get("date") or "").strip()
    try:
        date_cls.fromisoformat(shift_date)
    except ValueError:
        raise ApiError(400, "Date must be in YYYY-MM-DD format.")

    shift_type = str(body.get("shift_type") or "").strip().upper()
    if shift_type not in SHIFT_TYPES:
        raise ApiError(400, f"shift_type must be one of: {', '.join(sorted(SHIFT_TYPES))}.")

    try:
        hours = Decimal(str(body.get("hours")))
    except InvalidOperation:
        raise ApiError(400, "Hours must be a number.")
    if not hours.is_finite() or hours <= 0 or hours > 24:
        raise ApiError(400, "Hours must be more than 0 and at most 24.")

    status = str(body.get("status") or "SCHEDULED").strip().upper()
    if status not in SHIFT_STATUSES:
        raise ApiError(400, f"status must be one of: {', '.join(sorted(SHIFT_STATUSES))}.")

    profile = table.get_item(Key=staff_profile_key(caller.org_id, staff_id)).get("Item")
    if not profile:
        raise ApiError(404, f"Staff ID '{staff_id}' not found.")
    if profile.get("IsActive") is False:
        raise ApiError(400, f"Staff {staff_id} is deactivated.")

    # A unique ID per shift means two shifts on the same day never overwrite each other.
    shift_id = uuid.uuid4().hex[:12]
    table.put_item(
        Item={
            "PK": staff_shifts_pk(caller.org_id, staff_id),
            "SK": f"SHIFT#{shift_date}#{shift_id}",
            "GSI1PK": org_shifts_gsi_pk(caller.org_id),
            "GSI1SK": f"{shift_date}#{staff_id}#{shift_id}",
            "Type": "SHIFT",
            "ShiftId": shift_id,
            "OrgId": caller.org_id,
            "StaffId": staff_id,
            "FullName": profile.get("FullName", ""),
            "JobTitle": profile.get("JobTitle", ""),
            "Date": shift_date,
            "ShiftType": shift_type,
            "Hours": hours,
            "Status": status,
            "CreatedAt": now_iso(),
            "CreatedBy": caller.staff_id,
        },
    )
    return response(201, {"message": f"Shift logged for {profile.get('FullName')} ({staff_id}).", "shift_id": shift_id})


def list_shifts(caller, body, query):
    requested = query.get("staff_id")
    if not caller.is_admin:
        staff_id = caller.staff_id  # staff only ever see their own shifts
    elif requested:
        staff_id = clean_staff_id(requested)
    else:
        staff_id = None

    if staff_id:
        items = query_all(
            KeyConditionExpression=Key("PK").eq(staff_shifts_pk(caller.org_id, staff_id)) & Key("SK").begins_with("SHIFT#"),
            ScanIndexForward=False,
        )
    else:
        items = query_all(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(org_shifts_gsi_pk(caller.org_id)),
            ScanIndexForward=False,
        )

    shifts = [
        {
            "shift_id": item.get("ShiftId"),
            "staff_id": item.get("StaffId"),
            "full_name": item.get("FullName", ""),
            "job_title": item.get("JobTitle", ""),
            "date": item.get("Date"),
            "shift_type": item.get("ShiftType"),
            "hours": item.get("Hours", 0),
            "status": item.get("Status", "SCHEDULED"),
        }
        for item in items
    ]
    return response(200, {"shifts": shifts})


ROUTES = {
    ("GET", "/me"): get_me,
    ("GET", "/volunteers"): list_staff,
    ("POST", "/volunteers"): create_staff,
    ("POST", "/volunteers/status"): set_staff_status,
    ("POST", "/volunteers/password"): reset_staff_password,
    ("GET", "/shifts"): list_shifts,
    ("POST", "/shifts/log"): log_shift,
}


def lambda_handler(event, context):
    method = event.get("requestContext", {}).get("http", {}).get("method", "")
    path = event.get("rawPath", "")
    handler = ROUTES.get((method, path))
    if not handler:
        return response(404, {"error": "Route not found"})

    try:
        try:
            body = json.loads(event.get("body") or "{}")
        except json.JSONDecodeError:
            raise ApiError(400, "Invalid JSON payload")
        if not isinstance(body, dict):
            raise ApiError(400, "Request body must be a JSON object")
        query = event.get("queryStringParameters") or {}

        caller = get_caller(event)
        return handler(caller, body, query)
    except ApiError as e:
        return response(e.status_code, {"error": e.message})
    except Exception as e:  # don't leak internals to the client; details go to CloudWatch
        print(f"Unhandled error on {method} {path}: {e!r}")
        return response(500, {"error": "Something went wrong. Please try again."})
