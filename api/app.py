"""Shift Manager API (single Lambda behind an HTTP API Gateway).

Security model
--------------
* API Gateway's JWT authorizer rejects any request without a valid Cognito
  token, so every request that reaches this function is signed in.
* The caller's identity and organisation come ONLY from the verified token
  claims - never from the request body or query string.
* The caller's role and locations are read from their profile on every
  request, so deactivation and role changes take effect immediately.

Timesheets
----------
* People clock in/out (and take breaks) on their own approved shifts.
* Admins and location managers correct times (with a note) and approve
  timesheets for payroll. Managers can't approve their own.

Leave
-----
* Staff request holiday/sick/unpaid/other leave; admins and location managers
  approve it. Approved leave blocks shifts; holiday counts against a yearly allowance.

Roles
-----
* ADMIN   - the whole organisation: locations, staff, every shift.
* MANAGER - only the locations they are assigned to: the staff and shifts there.
            A manager can't approve their own shift.
* STAFF   - only themselves: request shifts at their own locations, and edit or
            cancel their own pending shifts.
"""

import json
import math
import os
import re
import uuid
from datetime import date as date_cls
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import boto3
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table(os.environ.get("TABLE_NAME", "VolunteerManagement"))
ddb_client = dynamodb.meta.client
serializer = TypeSerializer()
cognito = boto3.client("cognito-idp")
USER_POOL_ID = os.environ.get("USER_POOL_ID", "")

ROLES = {"ADMIN", "MANAGER", "STAFF"}
SHIFT_TYPES = {"MORNING_SHIFT", "AFTERNOON_SHIFT", "NIGHT_SHIFT"}
# Start times used when a shift is given only a type (older clients, and
# shifts created before start/end times existed).
DEFAULT_START_TIMES = {"MORNING_SHIFT": "07:00", "AFTERNOON_SHIFT": "15:00", "NIGHT_SHIFT": "23:00"}
DEFAULT_TIMEZONE = "Europe/London"
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
CLOCK_IN_EARLY_MINUTES = 30   # how long before the start people can clock in
SHIFT_STATUSES = {"PENDING", "APPROVED", "REJECTED", "CANCELLED"}
ACTIVE_STATUSES = {"PENDING", "APPROVED"}
# Shifts logged before the approval workflow existed count as approved.
LEGACY_STATUS_MAP = {"SCHEDULED": "APPROVED", "IN_PROGRESS": "APPROVED", "COMPLETED": "APPROVED"}
SHIFT_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")
LOCATION_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")
STAFF_ID_RE = re.compile(r"^[A-Z0-9_-]{2,32}$")
EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[A-Za-z]{2,}$")
MAX_NAME_LEN = 100
MAX_LOCATION_NAME_LEN = 60
MAX_REASON_LEN = 300
# Geofencing
DEFAULT_GEOFENCE_RADIUS_M = 200
MIN_GEOFENCE_RADIUS_M = 50
MAX_GEOFENCE_RADIUS_M = 5000
MAX_GPS_ACCURACY_M = 1000      # positions vaguer than this are refused
MAX_ACCURACY_ALLOWANCE_M = 100  # benefit of the doubt given for GPS inaccuracy
PASSWORD_HINT = "Temporary password must be at least 10 characters with upper case, lower case and a number."


# ---------------------------------------------------------------- helpers
class DecimalEncoder(json.JSONEncoder):
    def default(self, obj):
        if isinstance(obj, Decimal):
            return int(obj) if obj % 1 == 0 else float(obj)
        if isinstance(obj, set):
            return sorted(obj)
        return super().default(obj)


def response(status_code, body):
    # CORS headers are added by API Gateway's cors_configuration.
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body, cls=DecimalEncoder),
    }


class ApiError(Exception):
    def __init__(self, status_code, message, extra=None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.extra = extra or {}   # extra fields for the response, e.g. {"unavailable": True}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def staff_profile_key(org_id, staff_id):
    return {"PK": f"ORG#{org_id}", "SK": f"STAFF#{staff_id}"}


def location_key(org_id, location_id):
    return {"PK": f"ORG#{org_id}", "SK": f"LOC#{location_id}"}


def staff_shifts_pk(org_id, staff_id):
    return f"ORG#{org_id}#STAFF#{staff_id}"


def org_shifts_gsi_pk(org_id):
    return f"ORG#{org_id}#SHIFTS"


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


def clean_email(value):
    email = str(value or "").strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise ApiError(400, "Please enter a valid email address.")
    return email


def clean_staff_id(value):
    staff_id = str(value or "").strip().upper()
    if not STAFF_ID_RE.match(staff_id):
        raise ApiError(400, "Staff ID must be 2-32 characters: letters, numbers, '-' or '_'.")
    return staff_id


def clean_role(value):
    role = str(value or "STAFF").strip().upper()
    if role not in ROLES:
        raise ApiError(400, f"Role must be one of: {', '.join(sorted(ROLES))}.")
    return role


def staff_locations(profile):
    return set(profile.get("LocationIds") or [])


def get_profile(org_id, staff_id):
    return table.get_item(Key=staff_profile_key(org_id, staff_id)).get("Item")


# ---------------------------------------------------------------- caller
class Caller:
    def __init__(self, profile):
        self.profile = profile
        self.staff_id = profile["StaffId"]
        self.org_id = profile["OrgId"]
        self.role = profile.get("Role", "STAFF")
        self.full_name = profile.get("FullName", "")
        self.location_ids = staff_locations(profile)

    @property
    def is_admin(self):
        return self.role == "ADMIN"

    @property
    def is_manager(self):
        return self.role == "MANAGER"

    @property
    def is_reviewer(self):
        return self.role in ("ADMIN", "MANAGER")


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

    # The profile is read on every request: a deactivated account loses access
    # immediately, and a role or location change applies straight away.
    profile = get_profile(org_id, staff_id)
    if not profile or profile.get("IsActive") is False:
        raise ApiError(403, "Your account is not active. Contact your administrator.")
    profile.setdefault("StaffId", staff_id)
    profile.setdefault("OrgId", org_id)
    if profile.get("Role") not in ROLES:
        profile["Role"] = "STAFF"
    return Caller(profile)


def require_admin(caller):
    if not caller.is_admin:
        raise ApiError(403, "Only administrators can do this.")


def require_reviewer(caller):
    if not caller.is_reviewer:
        raise ApiError(403, "Only administrators and managers can do this.")


def can_manage_person(caller, profile):
    """Admins manage everyone in their org. Managers manage non-admin, non-manager
    staff who work at one of the manager's locations."""
    if caller.is_admin:
        return True
    if caller.is_manager:
        return (
            profile.get("Role", "STAFF") == "STAFF"
            and bool(staff_locations(profile) & caller.location_ids)
        )
    return False


def load_managed_person(caller, staff_id):
    """Profile of someone the caller may manage; 404 if they can't see them."""
    require_reviewer(caller)
    profile = get_profile(caller.org_id, staff_id)
    if not profile or not can_manage_person(caller, profile):
        raise ApiError(404, f"Staff ID '{staff_id}' not found.")
    return profile


# ---------------------------------------------------------------- times & timezones
#
# Shift times are entered in the location's local time ("07:00"-"15:00") and
# also stored as exact UTC instants (StartAt/EndAt), so overnight shifts and
# clock changes (summer/winter time) are handled correctly.

def clean_timezone(value):
    name = str(value or "").strip()
    try:
        if not name or ".." in name or name.startswith("/"):
            raise ValueError
        ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ApiError(400, "Unknown timezone. Use a name like Europe/London, Europe/Amsterdam, America/New_York or Australia/Sydney.")
    return name


def zone(name):
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except (ValueError, ZoneInfoNotFoundError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def location_timezone(loc):
    return (loc or {}).get("Timezone") or DEFAULT_TIMEZONE


def parse_clock_time(value, label):
    text = str(value or "").strip()
    if not TIME_RE.match(text):
        raise ApiError(400, f"{label} must be a time like 07:00 or 19:30.")
    return text


def add_minutes(hhmm, minutes):
    total = (int(hhmm[:2]) * 60 + int(hhmm[3:]) + int(minutes)) % (24 * 60)
    return f"{total // 60:02d}:{total % 60:02d}"


def classify_shift(start_time):
    """Morning / Afternoon / Night label from the start time."""
    hour = int(start_time[:2])
    if 5 <= hour < 12:
        return "MORNING_SHIFT"
    if 12 <= hour < 17:
        return "AFTERNOON_SHIFT"
    return "NIGHT_SHIFT"


def local_to_utc(day, hhmm, tz_name):
    local = datetime.combine(date_cls.fromisoformat(day) if isinstance(day, str) else day,
                             time(int(hhmm[:2]), int(hhmm[3:])), tzinfo=zone(tz_name))
    return local.astimezone(timezone.utc)


def shift_window(day, start_time, end_time, tz_name):
    """Exact UTC start and end. If the end time is earlier than the start, the
    shift finishes the next day (e.g. 22:00-06:00)."""
    start = local_to_utc(day, start_time, tz_name)
    end_day = date_cls.fromisoformat(day) + timedelta(days=1 if end_time <= start_time else 0)
    end = local_to_utc(end_day, end_time, tz_name)
    return start, end


def window_hours(start, end):
    return Decimal(str(round((end - start).total_seconds() / 3600, 2)))


def resolve_times(body, current=None):
    """Work out a shift's start and end time from a request.

    Accepts start_time + end_time (preferred), start_time + hours, or the
    older shift_type + hours. `current` holds the shift's existing values
    when editing, so unchanged fields keep their values."""
    current = current or {}
    if body.get("start_time") or body.get("end_time"):
        start = parse_clock_time(body.get("start_time") or current.get("StartTime"), "Start time")
        if body.get("end_time"):
            end = parse_clock_time(body["end_time"], "End time")
        elif body.get("hours") is not None:
            end = add_minutes(start, round(float(parse_hours(body["hours"])) * 60))
        elif current.get("EndTime"):
            end = current["EndTime"]
        else:
            raise ApiError(400, "Please give an end time.")
    else:
        if body.get("shift_type"):
            shift_type = parse_shift_type(body["shift_type"])
            start = DEFAULT_START_TIMES[shift_type] if shift_type != current.get("ShiftType") else current.get("StartTime") or DEFAULT_START_TIMES[shift_type]
        elif current:
            start = current.get("StartTime") or DEFAULT_START_TIMES.get(current.get("ShiftType"), "07:00")
        else:
            raise ApiError(400, "Please give a start and end time.")
        if body.get("hours") is not None:
            hours = parse_hours(body["hours"])
        elif current:
            hours = Decimal(str(current.get("Hours", 8)))
        else:
            raise ApiError(400, "Please give an end time.")
        end = add_minutes(start, round(float(hours) * 60))
    if start == end:
        raise ApiError(400, "The end time must be different from the start time (shifts can't be 24 hours).")
    return start, end


def item_window(item, locations=None):
    """UTC start/end of a stored shift (works for shifts made before times existed)."""
    if item.get("StartAt") and item.get("EndAt"):
        return datetime.fromisoformat(item["StartAt"]), datetime.fromisoformat(item["EndAt"])
    tz = item.get("Timezone") or location_timezone((locations or {}).get(item.get("LocationId")))
    start_time = item.get("StartTime") or DEFAULT_START_TIMES.get(item.get("ShiftType"), "07:00")
    if item.get("EndTime"):
        return shift_window(item["Date"], start_time, item["EndTime"], tz)
    start = local_to_utc(item["Date"], start_time, tz)
    return start, start + timedelta(hours=float(item.get("Hours", 8)))


def item_times(item, locations=None):
    """(start "HH:MM", end "HH:MM", timezone) as shown to people."""
    tz = item.get("Timezone") or location_timezone((locations or {}).get(item.get("LocationId")))
    if item.get("StartTime") and item.get("EndTime"):
        return item["StartTime"], item["EndTime"], tz
    start, end = item_window(item, locations)
    z = zone(tz)
    return start.astimezone(z).strftime("%H:%M"), end.astimezone(z).strftime("%H:%M"), tz


def local_hhmm(dt, tz_name):
    return dt.astimezone(zone(tz_name)).strftime("%H:%M")


# ---------------------------------------------------------------- locations
def get_locations(org_id):
    items = query_all(
        KeyConditionExpression=Key("PK").eq(f"ORG#{org_id}") & Key("SK").begins_with("LOC#")
    )
    return {item["LocationId"]: item for item in items}


def location_geofence(item):
    """(latitude, longitude, radius_m) if this location has a geofence, else None."""
    if not item or item.get("Latitude") is None or item.get("Longitude") is None:
        return None
    return float(item["Latitude"]), float(item["Longitude"]), int(item.get("RadiusM", DEFAULT_GEOFENCE_RADIUS_M))


def location_to_json(item):
    fence = location_geofence(item)
    return {
        "location_id": item["LocationId"],
        "name": item.get("Name", ""),
        "is_active": item.get("IsActive", True),
        "timezone": location_timezone(item),
        "geofence": {"latitude": fence[0], "longitude": fence[1], "radius_m": fence[2]} if fence else None,
    }


def finite_number(value, label):
    if isinstance(value, bool):
        raise ApiError(400, f"{label} must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ApiError(400, f"{label} must be a number.")
    if not math.isfinite(number):
        raise ApiError(400, f"{label} must be a number.")
    return number


def parse_geofence(value):
    if not isinstance(value, dict):
        raise ApiError(400, "geofence must be an object with latitude, longitude and radius_m (or null to turn it off).")
    lat = finite_number(value.get("latitude"), "Latitude")
    lng = finite_number(value.get("longitude"), "Longitude")
    if not -90 <= lat <= 90 or not -180 <= lng <= 180:
        raise ApiError(400, "Latitude must be between -90 and 90, and longitude between -180 and 180.")
    radius = value.get("radius_m", DEFAULT_GEOFENCE_RADIUS_M)
    radius = finite_number(radius, "Radius")
    if radius != int(radius) or not MIN_GEOFENCE_RADIUS_M <= radius <= MAX_GEOFENCE_RADIUS_M:
        raise ApiError(400, f"Radius must be a whole number of metres between {MIN_GEOFENCE_RADIUS_M} and {MAX_GEOFENCE_RADIUS_M}.")
    return {
        "Latitude": Decimal(str(round(lat, 6))),
        "Longitude": Decimal(str(round(lng, 6))),
        "RadiusM": int(radius),
    }


def visible_locations(caller, locations):
    """Admins see every location; everyone else only the ones they're assigned to."""
    if caller.is_admin:
        return list(locations.values())
    return [loc for lid, loc in locations.items() if lid in caller.location_ids]


def clean_location_ids(value, locations, allowed=None):
    """Validate a list of location IDs: must exist, be active, and (if given)
    be within `allowed` - e.g. a manager's own locations."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ApiError(400, "location_ids must be a list.")
    ids = []
    for raw in value:
        lid = str(raw or "").strip().lower()
        loc = locations.get(lid)
        if not loc or loc.get("IsActive") is False:
            raise ApiError(400, "One of the chosen locations doesn't exist or is inactive.")
        if allowed is not None and lid not in allowed:
            raise ApiError(403, f"You don't manage {loc.get('Name')}.")
        if lid not in ids:
            ids.append(lid)
    return ids


def list_locations(caller, body, query):
    locations = get_locations(caller.org_id)
    result = sorted((location_to_json(l) for l in visible_locations(caller, locations)), key=lambda l: l["name"].lower())
    return response(200, {"locations": result})


def clean_location_name(value, locations, exclude_id=None):
    name = " ".join(str(value or "").split())[:MAX_LOCATION_NAME_LEN]
    if not name:
        raise ApiError(400, "Location name is required.")
    for lid, loc in locations.items():
        if lid != exclude_id and loc.get("Name", "").lower() == name.lower():
            raise ApiError(409, f"There is already a location called '{loc.get('Name')}'.")
    return name


def create_location(caller, body, query):
    require_admin(caller)
    locations = get_locations(caller.org_id)
    name = clean_location_name(body.get("name"), locations)
    tz_name = clean_timezone(body["timezone"]) if body.get("timezone") else DEFAULT_TIMEZONE
    location_id = uuid.uuid4().hex[:12]
    table.put_item(
        Item={
            **location_key(caller.org_id, location_id),
            "Type": "LOCATION",
            "LocationId": location_id,
            "OrgId": caller.org_id,
            "Name": name,
            "Timezone": tz_name,
            "IsActive": True,
            "CreatedAt": now_iso(),
            "CreatedBy": caller.staff_id,
        },
        ConditionExpression="attribute_not_exists(PK)",
    )
    return response(201, {"message": f"Location '{name}' created.", "location_id": location_id})


def update_location(caller, body, query):
    require_admin(caller)
    location_id = str(body.get("location_id") or "").strip().lower()
    if not LOCATION_ID_RE.match(location_id):
        raise ApiError(400, "location_id is missing or invalid.")
    locations = get_locations(caller.org_id)
    if location_id not in locations:
        raise ApiError(404, "Location not found.")

    updates, removes = {}, []
    if body.get("name") is not None:
        updates["Name"] = clean_location_name(body.get("name"), locations, exclude_id=location_id)
    if body.get("is_active") is not None:
        if not isinstance(body["is_active"], bool):
            raise ApiError(400, "is_active must be true or false.")
        updates["IsActive"] = body["is_active"]
    if body.get("timezone") is not None:
        updates["Timezone"] = clean_timezone(body["timezone"])
    if "geofence" in body:
        if body["geofence"] is None:
            removes = ["Latitude", "Longitude", "RadiusM"]   # turn the geofence off
        else:
            updates.update(parse_geofence(body["geofence"]))
    if not updates and not removes:
        raise ApiError(400, "Nothing to change.")

    updates.update({"UpdatedAt": now_iso(), "UpdatedBy": caller.staff_id})
    names = {f"#f{i}": k for i, k in enumerate(updates)}
    values = {f":v{i}": v for i, v in enumerate(updates.values())}
    expression = "SET " + ", ".join(f"#f{i} = :v{i}" for i in range(len(updates)))
    if removes:
        names.update({f"#r{j}": k for j, k in enumerate(removes)})
        expression += " REMOVE " + ", ".join(f"#r{j}" for j in range(len(removes)))
    table.update_item(
        Key=location_key(caller.org_id, location_id),
        UpdateExpression=expression,
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )
    if "geofence" in body:
        message = "Geofence turned off." if removes else f"Geofence saved: within {updates['RadiusM']} m of the chosen point."
    else:
        message = "Location updated."
    return response(200, {"message": message})


# ---------------------------------------------------------------- me / staff
def get_me(caller, body, query):
    locations = get_locations(caller.org_id)
    mine = [location_to_json(l) for l in visible_locations(caller, locations) if l.get("IsActive", True)]
    return response(200, {
        "staff_id": caller.staff_id,
        "full_name": caller.full_name,
        "role": caller.role,
        "org_id": caller.org_id,
        "locations": sorted(mine, key=lambda l: l["name"].lower()),
        **my_holiday(caller),
    })


def my_holiday(caller):
    """This year's holiday balance, plus next year's once any leave is booked in it."""
    year = datetime.now(timezone.utc).year
    leave = person_leave(caller.org_id, caller.staff_id)
    this_year = holiday_summary(caller.profile, leave, year)
    next_year = holiday_summary(caller.profile, leave, year + 1)
    return {"holiday": this_year, "holiday_next_year": next_year if next_year["taken"] or next_year["pending"] else None}


def staff_to_json(item, locations, holiday=None):
    ids = sorted(staff_locations(item))
    return {
        "holiday": holiday,
        "staff_id": item["StaffId"],
        "full_name": item.get("FullName", ""),
        "job_title": item.get("JobTitle", ""),
        "email": item.get("Email", ""),
        "role": item.get("Role", "STAFF"),
        "is_active": item.get("IsActive", True),
        "location_ids": ids,
        "location_names": [locations[i].get("Name", "") for i in ids if i in locations],
    }


def list_staff(caller, body, query):
    require_reviewer(caller)
    locations = get_locations(caller.org_id)
    items = query_all(
        KeyConditionExpression=Key("PK").eq(f"ORG#{caller.org_id}") & Key("SK").begins_with("STAFF#")
    )
    visible = [
        item for item in items
        if caller.is_admin or item["StaffId"] == caller.staff_id or can_manage_person(caller, item)
    ]
    # This year's holiday balance for everyone shown (one query for the whole org)
    year = datetime.now(timezone.utc).year
    leave_by_person = {}
    for leave in query_all(IndexName="GSI1",
                           KeyConditionExpression=Key("GSI1PK").eq(org_leave_gsi_pk(caller.org_id))
                           & Key("GSI1SK").between(f"{year - 1}-{12 - MAX_LEAVE_DAYS // 31:02d}-01#", f"{year}-12-31#~")):
        leave_by_person.setdefault(leave["StaffId"], []).append(leave)
    return response(200, {"volunteers": [
        staff_to_json(i, locations, holiday_summary(i, leave_by_person.get(i["StaffId"], []), year)) for i in visible
    ]})


def create_staff(caller, body, query):
    require_reviewer(caller)
    staff_id = clean_staff_id(body.get("staff_id"))
    full_name = str(body.get("full_name") or "").strip()[:MAX_NAME_LEN]
    job_title = str(body.get("job_title") or "").strip()[:MAX_NAME_LEN]
    role = clean_role(body.get("role"))
    temp_password = str(body.get("password") or "")
    email = clean_email(body.get("email"))

    if not full_name:
        raise ApiError(400, "Full name is required.")
    if not temp_password:
        raise ApiError(400, "A temporary password is required.")

    locations = get_locations(caller.org_id)
    if caller.is_manager:
        # Managers can only add regular staff, to their own locations.
        if role != "STAFF":
            raise ApiError(403, "Managers can only add staff members.")
        location_ids = clean_location_ids(body.get("location_ids"), locations, allowed=caller.location_ids)
        if not location_ids:
            raise ApiError(400, "Choose at least one of your locations for this staff member.")
    else:
        location_ids = clean_location_ids(body.get("location_ids"), locations)
    if role == "MANAGER" and not location_ids:
        raise ApiError(400, "A manager needs at least one location to manage.")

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
                {"Name": "email", "Value": email},
                # Set by an admin, so trusted; lets us send emails and (later) password resets.
                {"Name": "email_verified", "Value": "true"},
                {"Name": "custom:org_id", "Value": caller.org_id},
            ],
        )
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code == "UsernameExistsException":
            raise ApiError(409, f"Staff ID '{staff_id}' is already taken.")
        if code == "InvalidPasswordException":
            raise ApiError(400, PASSWORD_HINT)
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
                "Email": email,
                "Role": role,
                "LocationIds": location_ids,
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


def update_staff(caller, body, query):
    """Admins change someone's name, job title, role and locations."""
    require_admin(caller)
    staff_id = clean_staff_id(body.get("staff_id"))
    profile = get_profile(caller.org_id, staff_id)
    if not profile:
        raise ApiError(404, f"Staff ID '{staff_id}' not found.")

    locations = get_locations(caller.org_id)
    updates = {}
    if body.get("full_name") is not None:
        full_name = str(body["full_name"]).strip()[:MAX_NAME_LEN]
        if not full_name:
            raise ApiError(400, "Full name can't be empty.")
        updates["FullName"] = full_name
    if body.get("job_title") is not None:
        updates["JobTitle"] = str(body["job_title"]).strip()[:MAX_NAME_LEN]
    if body.get("holiday_allowance_days") is not None:
        updates["HolidayAllowanceDays"] = parse_allowance(body["holiday_allowance_days"])
    if body.get("location_ids") is not None:
        # Keep any inactive locations the person already had; validate new ones.
        current = staff_locations(profile)
        requested = [str(x or "").strip().lower() for x in body["location_ids"]] if isinstance(body["location_ids"], list) else None
        if requested is None:
            raise ApiError(400, "location_ids must be a list.")
        kept_inactive = [lid for lid in requested if lid in current and locations.get(lid, {}).get("IsActive") is False]
        new_ids = clean_location_ids([l for l in requested if l not in kept_inactive], locations)
        updates["LocationIds"] = kept_inactive + new_ids

    old_role = profile.get("Role", "STAFF")
    new_role = clean_role(body["role"]) if body.get("role") is not None else old_role
    if new_role != old_role:
        if staff_id == caller.staff_id:
            raise ApiError(400, "You can't change your own role.")
        updates["Role"] = new_role
    final_locations = updates.get("LocationIds", list(staff_locations(profile)))
    if new_role == "MANAGER" and not final_locations:
        raise ApiError(400, "A manager needs at least one location to manage.")

    if not updates:
        raise ApiError(400, "Nothing to change.")

    # Keep the Cognito group in step with the role (Cognito first, so a
    # failure leaves nothing half-changed).
    if new_role != old_role:
        cognito.admin_add_user_to_group(UserPoolId=USER_POOL_ID, Username=staff_id, GroupName=new_role)
        cognito.admin_remove_user_from_group(UserPoolId=USER_POOL_ID, Username=staff_id, GroupName=old_role)
    if "FullName" in updates:
        cognito.admin_update_user_attributes(
            UserPoolId=USER_POOL_ID, Username=staff_id,
            UserAttributes=[{"Name": "name", "Value": updates["FullName"]}],
        )

    updates.update({"UpdatedAt": now_iso(), "UpdatedBy": caller.staff_id})
    names = {f"#f{i}": k for i, k in enumerate(updates)}
    values = {f":v{i}": v for i, v in enumerate(updates.values())}
    table.update_item(
        Key=staff_profile_key(caller.org_id, staff_id),
        UpdateExpression="SET " + ", ".join(f"#f{i} = :v{i}" for i in range(len(updates))),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )
    return response(200, {"message": f"Updated {staff_id}."})


def set_staff_email(caller, body, query):
    staff_id = clean_staff_id(body.get("staff_id"))
    email = clean_email(body.get("email"))
    if staff_id != caller.staff_id or not caller.is_reviewer:
        load_managed_person(caller, staff_id)

    # Cognito first: if it fails, nothing has changed yet.
    cognito.admin_update_user_attributes(
        UserPoolId=USER_POOL_ID,
        Username=staff_id,
        UserAttributes=[{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"}],
    )
    table.update_item(
        Key=staff_profile_key(caller.org_id, staff_id),
        UpdateExpression="SET Email = :e, UpdatedAt = :t, UpdatedBy = :by",
        ExpressionAttributeValues={":e": email, ":t": now_iso(), ":by": caller.staff_id},
    )
    return response(200, {"message": f"Email for {staff_id} set to {email}."})


def set_staff_status(caller, body, query):
    staff_id = clean_staff_id(body.get("staff_id"))
    is_active = body.get("is_active")
    if not isinstance(is_active, bool):
        raise ApiError(400, "is_active must be true or false.")
    if staff_id == caller.staff_id:
        raise ApiError(400, "You can't change your own account status.")
    load_managed_person(caller, staff_id)

    table.update_item(
        Key=staff_profile_key(caller.org_id, staff_id),
        UpdateExpression="SET IsActive = :v, UpdatedAt = :t, UpdatedBy = :by",
        ExpressionAttributeValues={":v": is_active, ":t": now_iso(), ":by": caller.staff_id},
    )
    if is_active:
        cognito.admin_enable_user(UserPoolId=USER_POOL_ID, Username=staff_id)
    else:
        cognito.admin_disable_user(UserPoolId=USER_POOL_ID, Username=staff_id)
        cognito.admin_user_global_sign_out(UserPoolId=USER_POOL_ID, Username=staff_id)

    word = "activated" if is_active else "deactivated"
    return response(200, {"message": f"Staff {staff_id} has been {word}."})


def reset_staff_password(caller, body, query):
    staff_id = clean_staff_id(body.get("staff_id"))
    temp_password = str(body.get("password") or "")
    if not temp_password:
        raise ApiError(400, "A temporary password is required.")
    load_managed_person(caller, staff_id)

    try:
        # Permanent=False: the user must choose a new password at next sign-in.
        cognito.admin_set_user_password(
            UserPoolId=USER_POOL_ID, Username=staff_id, Password=temp_password, Permanent=False
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "InvalidPasswordException":
            raise ApiError(400, PASSWORD_HINT)
        raise
    cognito.admin_user_global_sign_out(UserPoolId=USER_POOL_ID, Username=staff_id)
    return response(200, {"message": f"Temporary password set for {staff_id}. They'll choose a new one at next sign-in."})


# ---------------------------------------------------------------- shifts
#
# Shift lifecycle
#   staff (or a manager for themselves) requests -> PENDING
#   admin, or a manager for someone else          -> APPROVED
#   admin / location manager reviews              -> APPROVED or REJECTED (with a reason)
#   cancel                                        -> CANCELLED
#
# Every change is written with a condition on the status we just read, so two
# people acting on the same shift at once can't overwrite each other.

def parse_date(value):
    shift_date = str(value or "").strip()
    try:
        date_cls.fromisoformat(shift_date)
    except ValueError:
        raise ApiError(400, "Date must be in YYYY-MM-DD format.")
    return shift_date


def parse_shift_type(value):
    shift_type = str(value or "").strip().upper()
    if shift_type not in SHIFT_TYPES:
        raise ApiError(400, f"shift_type must be one of: {', '.join(sorted(SHIFT_TYPES))}.")
    return shift_type


def parse_hours(value):
    try:
        hours = Decimal(str(value))
    except InvalidOperation:
        raise ApiError(400, "Hours must be a number.")
    if not hours.is_finite() or hours <= 0 or hours > 24:
        raise ApiError(400, "Hours must be more than 0 and at most 24.")
    return hours


def parse_reason(value):
    return str(value or "").strip()[:MAX_REASON_LEN]


def effective_status(item):
    status = item.get("Status", "PENDING")
    return LEGACY_STATUS_MAP.get(status, status)


def shift_key(org_id, staff_id, shift_date, shift_id):
    return {"PK": staff_shifts_pk(org_id, staff_id), "SK": f"SHIFT#{shift_date}#{shift_id}"}


def shift_to_json(item, locations):
    lid = item.get("LocationId")
    loc = locations.get(lid) if lid else None
    return {
        "shift_id": item.get("ShiftId"),
        "staff_id": item.get("StaffId"),
        "full_name": item.get("FullName", ""),
        "job_title": item.get("JobTitle", ""),
        "location_id": lid,
        "location_name": (loc.get("Name") if loc else item.get("LocationName")) or "",
        "date": item.get("Date"),
        "shift_type": item.get("ShiftType"),
        "hours": item.get("Hours", 0),
        **schedule_fields(item, locations),
        "status": effective_status(item),
        "created_by": item.get("CreatedBy"),
        "reviewed_by": item.get("ReviewedBy"),
        "reason": item.get("RejectionReason") or item.get("CancelReason") or "",
        "draft": bool(item.get("Draft")),
        **timesheet_fields(item),
    }


def schedule_fields(item, locations):
    start_time, end_time, tz = item_times(item, locations)
    start_at, end_at = item_window(item, locations)
    fields = {
        "start_time": start_time,
        "end_time": end_time,
        "timezone": tz,
        "start_at": iso(start_at),
        "end_at": iso(end_at),
        "late_minutes": None,
        "left_early_minutes": None,
    }
    # Lateness against the schedule (whole minutes; 0 if on time)
    if item.get("ClockInAt"):
        fields["late_minutes"] = max(0, int((datetime.fromisoformat(item["ClockInAt"]) - start_at).total_seconds() // 60))
    if item.get("ClockOutAt"):
        fields["left_early_minutes"] = max(0, int((end_at - datetime.fromisoformat(item["ClockOutAt"])).total_seconds() // 60))
    return fields


def shift_authority(caller, item):
    """How the caller relates to a shift: 'admin', 'manager', 'owner' or None."""
    if caller.is_admin:
        return "admin"
    if caller.is_manager and item.get("LocationId") in caller.location_ids and item.get("StaffId") != caller.staff_id:
        return "manager"
    if item.get("Draft"):
        return None   # unpublished: only admins and the location's managers can see it
    if item.get("StaffId") == caller.staff_id:
        return "owner"
    return None


def find_overlapping_shift(org_id, staff_id, start, end, locations, exclude_shift_id=None):
    """Another pending/approved shift for the same person whose times overlap
    [start, end) - at any location. Shifts are at most 24 hours, so only the
    day before and the day after need checking."""
    day = start.date()
    first, last = (day - timedelta(days=2)).isoformat(), (day + timedelta(days=2)).isoformat()
    items = query_all(
        KeyConditionExpression=Key("PK").eq(staff_shifts_pk(org_id, staff_id))
        & Key("SK").between(f"SHIFT#{first}#", f"SHIFT#{last}#~"),
    )
    for item in items:
        if effective_status(item) not in ACTIVE_STATUSES or item.get("ShiftId") == exclude_shift_id:
            continue
        other_start, other_end = item_window(item, locations)
        if other_start < end and start < other_end:
            return item
    return None


def overlap_error(staff_id, other, locations):
    start_time, end_time, _ = item_times(other, locations)
    return ApiError(409, f"{staff_id} already has a shift on {other['Date']} ({start_time}–{end_time}) that overlaps these times.")


def resolve_shift_location(caller, target_profile, requested_id, locations):
    """Check the location a shift is for. Returns (location_id, name) or (None, '')."""
    target_locs = staff_locations(target_profile)
    lid = str(requested_id or "").strip().lower()
    if not lid:
        if target_locs:
            raise ApiError(400, "Please choose a location for this shift.")
        if caller.is_manager and target_profile["StaffId"] != caller.staff_id:
            raise ApiError(403, "You can only schedule staff at your own locations.")
        return None, ""   # unassigned staff (e.g. from before locations existed)

    loc = locations.get(lid)
    if not loc or loc.get("IsActive") is False:
        raise ApiError(400, "That location doesn't exist or is inactive.")
    if lid not in target_locs:
        raise ApiError(400, f"{target_profile.get('FullName')} isn't assigned to {loc.get('Name')}.")
    if caller.is_manager and target_profile["StaffId"] != caller.staff_id and lid not in caller.location_ids:
        raise ApiError(403, f"You don't manage {loc.get('Name')}.")
    return lid, loc.get("Name", "")


def load_target_shift(caller, body):
    """Find the shift a request refers to. Returns (item, authority).
    Shifts the caller has no right to see are reported as not found."""
    if caller.is_reviewer and body.get("staff_id"):
        staff_id = clean_staff_id(body.get("staff_id"))
    else:
        staff_id = caller.staff_id
    shift_date = parse_date(body.get("date"))
    shift_id = str(body.get("shift_id") or "").strip().lower()
    if not SHIFT_ID_RE.match(shift_id):
        raise ApiError(400, "shift_id is missing or invalid.")

    item = table.get_item(Key=shift_key(caller.org_id, staff_id, shift_date, shift_id)).get("Item")
    authority = shift_authority(caller, item) if item else None
    if not item or not authority:
        raise ApiError(404, "Shift not found.")
    return item, authority


def conditional_update(item, set_values, remove_fields=()):
    """Update a shift only if its status hasn't changed since we read it."""
    names = {"#s": "Status"}
    values = {":current": item.get("Status", "PENDING")}
    sets = []
    for i, (field, value) in enumerate(set_values.items()):
        names[f"#f{i}"] = field
        values[f":v{i}"] = value
        sets.append(f"#f{i} = :v{i}")
    expression = "SET " + ", ".join(sets)
    if remove_fields:
        for j, field in enumerate(remove_fields):
            names[f"#r{j}"] = field
        expression += " REMOVE " + ", ".join(f"#r{j}" for j in range(len(remove_fields)))

    try:
        table.update_item(
            Key={"PK": item["PK"], "SK": item["SK"]},
            UpdateExpression=expression,
            ConditionExpression="#s = :current",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(409, "This shift was changed by someone else. Refresh and try again.")
        raise


def log_shift(caller, body, query, bulk=False):
    # Staff log for themselves; admins and managers can also log for others.
    if caller.is_reviewer and body.get("staff_id"):
        staff_id = clean_staff_id(body.get("staff_id"))
    else:
        staff_id = caller.staff_id

    shift_date = parse_date(body.get("date"))
    start_time, end_time = resolve_times(body)

    profile = get_profile(caller.org_id, staff_id)
    if not profile or (staff_id != caller.staff_id and caller.is_manager and profile.get("Role") == "ADMIN"):
        raise ApiError(404, f"Staff ID '{staff_id}' not found.")
    if profile.get("IsActive") is False:
        raise ApiError(400, f"Staff {staff_id} is deactivated.")

    locations = get_locations(caller.org_id)
    location_id, location_name = resolve_shift_location(caller, profile, body.get("location_id"), locations)
    tz_name = location_timezone(locations.get(location_id))
    start_at, end_at = shift_window(shift_date, start_time, end_time, tz_name)

    other = find_overlapping_shift(caller.org_id, staff_id, start_at, end_at, locations)
    if other:
        raise overlap_error(staff_id, other, locations)
    check_not_on_leave(caller.org_id, staff_id, shift_date)
    check_availability(caller, body, staff_id, shift_date, start_time, end_time, profile.get("FullName"))

    # Admins' shifts, and shifts a manager schedules for someone else, are
    # approved straight away. Everything else waits for review.
    auto_approve = caller.is_admin or (caller.is_manager and staff_id != caller.staff_id)
    # Drafts: planned by an admin/manager, invisible to the person until published
    draft = body.get("draft") is True and auto_approve
    status = "APPROVED" if auto_approve else "PENDING"
    now = now_iso()
    shift_id = uuid.uuid4().hex[:12]
    item = {
        **shift_key(caller.org_id, staff_id, shift_date, shift_id),
        "GSI1PK": org_shifts_gsi_pk(caller.org_id),
        "GSI1SK": f"{shift_date}#{staff_id}#{shift_id}",
        "Type": "SHIFT",
        "ShiftId": shift_id,
        "OrgId": caller.org_id,
        "StaffId": staff_id,
        "FullName": profile.get("FullName", ""),
        "JobTitle": profile.get("JobTitle", ""),
        "Date": shift_date,
        "StartTime": start_time,
        "EndTime": end_time,
        "Timezone": tz_name,
        "StartAt": iso(start_at),
        "EndAt": iso(end_at),
        "ShiftType": classify_shift(start_time),
        "Hours": window_hours(start_at, end_at),
        "Status": status,
        "CreatedAt": now,
        "CreatedBy": caller.staff_id,
    }
    if location_id:
        item["LocationId"] = location_id
        item["LocationName"] = location_name
    if auto_approve:
        item["ReviewedBy"] = caller.staff_id
        item["ReviewedAt"] = now
    if bulk:
        item["Bulk"] = True   # part of a batch: one summary email instead of one per shift
    if draft:
        item["Draft"] = True
    table.put_item(Item=item)

    if draft:
        message = f"Draft shift added for {profile.get('FullName')} ({staff_id}). They won't see it until you publish the week."
    elif status == "PENDING":
        message = "Shift submitted. It will appear as approved once it has been reviewed."
    else:
        message = f"Shift added and approved for {profile.get('FullName')} ({staff_id})."
    return response(201, {"message": message, "shift_id": shift_id, "status": status})


def review_shift(caller, body, query):
    require_reviewer(caller)
    item, authority = load_target_shift(caller, body)
    if authority == "owner":
        raise ApiError(403, "You can't review your own shift.")
    decision = str(body.get("decision") or "").strip().upper()
    if decision not in ("APPROVE", "REJECT"):
        raise ApiError(400, "decision must be APPROVE or REJECT.")
    reason = parse_reason(body.get("reason"))

    if effective_status(item) != "PENDING":
        raise ApiError(409, f"This shift is already {effective_status(item).lower()}.")

    now = now_iso()
    if decision == "APPROVE":
        conditional_update(item, {"Status": "APPROVED", "ReviewedBy": caller.staff_id, "ReviewedAt": now},
                           remove_fields=("RejectionReason",))
        return response(200, {"message": f"Shift approved for {item.get('FullName')}."})

    conditional_update(item, {"Status": "REJECTED", "ReviewedBy": caller.staff_id, "ReviewedAt": now,
                              "RejectionReason": reason or "No reason given"})
    return response(200, {"message": f"Shift rejected for {item.get('FullName')}."})


def check_can_change(authority, status, verb, item):
    if item.get("ClockInAt"):
        raise ApiError(409, f"This shift has already started, so it can't be {verb}. Use a timesheet correction instead.")
    if authority in ("admin", "manager"):
        if status not in ACTIVE_STATUSES:
            raise ApiError(409, f"A {status.lower()} shift can't be {verb}.")
    elif status != "PENDING":
        raise ApiError(403, f"Only pending shifts can be {verb}. Ask a manager or admin to change an approved shift.")


def update_shift(caller, body, query):
    item, authority = load_target_shift(caller, body)
    status = effective_status(item)
    check_can_change(authority, status, "edited", item)

    new_date = parse_date(body["new_date"]) if body.get("new_date") else item["Date"]
    old_start, old_end, _ = item_times(item)
    new_start, new_end = resolve_times(body, {**item, "StartTime": old_start, "EndTime": old_end})

    # Reassigning to someone else (e.g. dragging a shift to another row on the rota)
    staff_id = item["StaffId"]
    target = None
    if body.get("new_staff_id") and clean_staff_id(body["new_staff_id"]) != item["StaffId"]:
        staff_id = clean_staff_id(body["new_staff_id"])
        if authority not in ("admin", "manager"):
            raise ApiError(403, "Only managers and admins can give a shift to someone else.")
        if status != "APPROVED":
            raise ApiError(400, "Only approved shifts can be given to someone else. Approve or reject the request first.")
        if staff_id == caller.staff_id and not caller.is_admin:
            raise ApiError(403, "You can't assign a shift to yourself. Request it instead.")
        target = get_profile(caller.org_id, staff_id)
        if not target or (caller.is_manager and target.get("Role") == "ADMIN"):
            raise ApiError(404, f"Staff ID '{staff_id}' not found.")
        if target.get("IsActive") is False:
            raise ApiError(400, f"Staff {staff_id} is deactivated.")
        target.setdefault("StaffId", staff_id)

    new_location_id = item.get("LocationId")
    new_location_name = item.get("LocationName", "")
    requested_location = str(body.get("location_id") or "").strip().lower()
    if target or (requested_location and requested_location != (item.get("LocationId") or "")):
        profile = target or get_profile(caller.org_id, item["StaffId"]) or {"StaffId": item["StaffId"]}
        profile.setdefault("StaffId", staff_id)
        new_location_id, new_location_name = resolve_shift_location(
            caller, profile, requested_location or item.get("LocationId"), get_locations(caller.org_id)
        )

    if (new_date, new_start, new_end, new_location_id, staff_id) == (
        item["Date"], old_start, old_end, item.get("LocationId"), item["StaffId"]
    ):
        raise ApiError(400, "Nothing to change.")

    locations = get_locations(caller.org_id)
    tz_name = location_timezone(locations.get(new_location_id)) if new_location_id else (item.get("Timezone") or DEFAULT_TIMEZONE)
    start_at, end_at = shift_window(new_date, new_start, new_end, tz_name)
    other = find_overlapping_shift(caller.org_id, staff_id, start_at, end_at, locations, exclude_shift_id=item["ShiftId"])
    if other:
        raise overlap_error(staff_id, other, locations)
    if new_date != item["Date"] or target:
        check_not_on_leave(caller.org_id, staff_id, new_date)
    if (new_date, new_start, new_end, staff_id) != (item["Date"], old_start, old_end, item["StaffId"]):
        check_availability(caller, body, staff_id, new_date, new_start, new_end, (target or {}).get("FullName") or item.get("FullName"))

    changes = {
        "StartTime": new_start, "EndTime": new_end, "Timezone": tz_name,
        "StartAt": iso(start_at), "EndAt": iso(end_at),
        "ShiftType": classify_shift(new_start), "Hours": window_hours(start_at, end_at),
        "UpdatedAt": now_iso(), "UpdatedBy": caller.staff_id,
    }
    if new_location_id:
        changes.update({"LocationId": new_location_id, "LocationName": new_location_name})

    if new_date == item["Date"] and not target:
        conditional_update(item, changes)
    else:
        # The date and person are part of the key, so moving a shift means
        # writing a new item and deleting the old one - in one transaction, so
        # we never end up with both or neither.
        new_item = {
            **item,
            **shift_key(caller.org_id, staff_id, new_date, item["ShiftId"]),
            "GSI1SK": f"{new_date}#{staff_id}#{item['ShiftId']}",
            "Date": new_date,
            **changes,
        }
        new_item.pop("ReassignedFrom", None)
        new_item.pop("SwapId", None)   # only the swap's own move is silent
        if target:
            new_item.update({
                "StaffId": staff_id,
                "FullName": target.get("FullName", ""),
                "JobTitle": target.get("JobTitle", ""),
                "ReassignedFrom": item["StaffId"],   # so the previous person is told
                "ReviewedBy": caller.staff_id,
            })
        try:
            ddb_client.transact_write_items(TransactItems=[
                {"Put": {
                    "TableName": table.name,
                    "Item": {k: serializer.serialize(v) for k, v in new_item.items()},
                    "ConditionExpression": "attribute_not_exists(PK)",
                }},
                {"Delete": {
                    "TableName": table.name,
                    "Key": {"PK": serializer.serialize(item["PK"]), "SK": serializer.serialize(item["SK"])},
                    "ConditionExpression": "#s = :current",
                    "ExpressionAttributeNames": {"#s": "Status"},
                    "ExpressionAttributeValues": {":current": serializer.serialize(item.get("Status", "PENDING"))},
                }},
            ])
        except ClientError as e:
            if e.response["Error"]["Code"] == "TransactionCanceledException":
                raise ApiError(409, "This shift was changed by someone else. Refresh and try again.")
            raise

    if target:
        return response(200, {"message": f"Shift given to {target.get('FullName')} ({staff_id}).", "date": new_date, "staff_id": staff_id})
    return response(200, {"message": "Shift updated.", "date": new_date})


def cancel_shift(caller, body, query):
    item, authority = load_target_shift(caller, body)
    check_can_change(authority, effective_status(item), "cancelled", item)

    conditional_update(item, {
        "Status": "CANCELLED",
        "CancelledBy": caller.staff_id,
        "CancelledAt": now_iso(),
        "CancelReason": parse_reason(body.get("reason")) or f"Cancelled by {caller.staff_id}",
    })
    return response(200, {"message": "Shift cancelled."})


def list_shifts(caller, body, query):
    status_filter = str(query.get("status") or "").strip().upper()
    if status_filter and status_filter not in SHIFT_STATUSES:
        raise ApiError(400, f"status must be one of: {', '.join(sorted(SHIFT_STATUSES))}.")
    location_filter = str(query.get("location_id") or "").strip().lower()

    requested = query.get("staff_id")
    if not caller.is_reviewer:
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

    # Only shifts the caller is allowed to see: managers get their locations plus their own.
    items = [i for i in items if shift_authority(caller, i)]
    if location_filter:
        items = [i for i in items if i.get("LocationId") == location_filter]

    locations = get_locations(caller.org_id)
    shifts = [shift_to_json(item, locations) for item in items]
    shifts.sort(key=lambda x: x["start_at"], reverse=True)   # newest first, same-day shifts by start time
    if status_filter:
        shifts = [s for s in shifts if s["status"] == status_filter]
    return response(200, {"shifts": shifts})


# ---------------------------------------------------------------- clock in/out & timesheets
#
#   approved shift ──clock in──► IN_PROGRESS ──(breaks)──► clock out ──► SUBMITTED ──approve──► APPROVED
#
# * A person can only be clocked in to one shift at a time. Their profile
#   holds an "ActiveShift" marker, set with a condition so two clock-ins can't
#   both succeed.
# * Times are stored in UTC; the browser shows them in local time.
# * Managers/admins can correct times (with a required note). A correction
#   sends the timesheet back for approval.

MAX_SHIFT_MINUTES = 24 * 60
MAX_TIMESHEET_RANGE_DAYS = 62


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_timestamp(value, field, tz_name=None):
    """A date and time. Without a UTC offset it's read as local time in
    tz_name (the shift's location), e.g. "2027-03-01T07:00"."""
    text = str(value or "").strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(400, f"{field} must be a valid date and time.")
    if dt.tzinfo is None:
        if not tz_name:
            raise ApiError(400, f"{field} must include a timezone.")
        dt = dt.replace(tzinfo=zone(tz_name))
    return dt.astimezone(timezone.utc)


def from_iso(text):
    return datetime.fromisoformat(text)


def minutes_between(start, end):
    return (end - start).total_seconds() / 60


def compute_worked_hours(clock_in, clock_out, break_minutes):
    minutes = max(minutes_between(clock_in, clock_out) - float(break_minutes), 0)
    return Decimal(str(round(minutes / 60, 2)))


def timesheet_fields(item):
    return {
        "clock_in": item.get("ClockInAt"),
        "clock_out": item.get("ClockOutAt"),
        "on_break_since": item.get("OnBreakSince"),
        "break_minutes": item.get("BreakMinutes", 0),
        "worked_hours": item.get("WorkedHours"),
        "timesheet_status": item.get("TimesheetStatus", "NOT_STARTED"),
        "timesheet_approved_by": item.get("TimesheetApprovedBy"),
        "adjusted_by": item.get("AdjustedBy"),
        "adjust_note": item.get("AdjustNote", ""),
        "clock_in_distance_m": item.get("ClockInDistanceM"),
        "clock_in_accuracy_m": item.get("ClockInAccuracyM"),
        "clock_out_distance_m": item.get("ClockOutDistanceM"),
    }


def guarded_update(item, set_values, condition, cond_names=None, cond_values=None,
                   remove_fields=(), conflict_message="This shift was changed. Refresh and try again."):
    """Update a shift only if `condition` still holds (e.g. 'not clocked in yet')."""
    names = dict(cond_names or {})
    values = dict(cond_values or {})
    sets = []
    for i, (field, value) in enumerate(set_values.items()):
        names[f"#f{i}"] = field
        values[f":v{i}"] = value
        sets.append(f"#f{i} = :v{i}")
    expression = "SET " + ", ".join(sets)
    if remove_fields:
        for j, field in enumerate(remove_fields):
            names[f"#r{j}"] = field
        expression += " REMOVE " + ", ".join(f"#r{j}" for j in range(len(remove_fields)))
    try:
        table.update_item(
            Key={"PK": item["PK"], "SK": item["SK"]},
            UpdateExpression=expression,
            ConditionExpression=condition,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(409, conflict_message)
        raise


def active_shift_ref(item):
    return f"{item['Date']}#{item['ShiftId']}"


def release_active_shift(item):
    """Clear the person's 'clocked in' marker if it points at this shift."""
    try:
        table.update_item(
            Key=staff_profile_key(item["OrgId"], item["StaffId"]),
            UpdateExpression="REMOVE ActiveShift",
            ConditionExpression="ActiveShift = :ref",
            ExpressionAttributeValues={":ref": active_shift_ref(item)},
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def distance_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in metres (haversine)."""
    r = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def describe_distance(metres):
    return f"{round(metres)} m" if metres < 1000 else f"{metres / 1000:.1f} km"


def check_position(item, body, enforce):
    """At a geofenced location, check where the person is.

    Only the distance from the site and the GPS accuracy are stored - never
    the person's actual coordinates. Returns the fields to save (possibly none).
    enforce=True (clock-in) refuses positions outside the fence; clock-out
    just records the distance."""
    if not item.get("LocationId"):
        return {}
    loc = table.get_item(Key=location_key(item["OrgId"], item["LocationId"])).get("Item")
    fence = location_geofence(loc)
    if not fence:
        return {}
    site_lat, site_lng, radius = fence

    position = body.get("position")
    if not isinstance(position, dict):
        if enforce:
            raise ApiError(400, f"{loc.get('Name')} checks your location when you clock in. "
                                "Allow location access in your browser and try again.")
        return {}
    lat = finite_number(position.get("latitude"), "Latitude")
    lng = finite_number(position.get("longitude"), "Longitude")
    accuracy = finite_number(position.get("accuracy", 0), "Accuracy")
    if not -90 <= lat <= 90 or not -180 <= lng <= 180 or accuracy < 0:
        raise ApiError(400, "Your location couldn't be read. Please try again.")

    if enforce and accuracy > MAX_GPS_ACCURACY_M:
        raise ApiError(400, f"Your phone's location is too imprecise right now (about ±{describe_distance(accuracy)}). "
                            "Turn on precise location, or move nearer a window or outside, and try again.")
    distance = distance_m(lat, lng, site_lat, site_lng)
    # Give the benefit of the doubt for normal GPS wobble, up to a limit.
    if enforce and distance - min(accuracy, MAX_ACCURACY_ALLOWANCE_M) > radius:
        raise ApiError(403, f"You're about {describe_distance(distance)} from {loc.get('Name')}. "
                            f"You need to be within {radius} m to clock in.")
    return {"DistanceM": Decimal(round(distance)), "AccuracyM": Decimal(round(accuracy))}


def recorded_position(item, body):
    """Clock-out only records the distance; a bad GPS reading never blocks it."""
    try:
        return check_position(item, body, enforce=False)
    except ApiError:
        return {}


def clock_shift(caller, body, query):
    action = str(body.get("action") or "").strip().upper()
    if action not in ("IN", "OUT", "BREAK_START", "BREAK_END"):
        raise ApiError(400, "action must be IN, OUT, BREAK_START or BREAK_END.")

    # People only ever clock in/out of their own shifts.
    item, _ = load_target_shift(caller, {**body, "staff_id": None})
    if item.get("StaffId") != caller.staff_id:
        raise ApiError(403, "You can only clock in to your own shifts.")
    if effective_status(item) != "APPROVED":
        raise ApiError(409, "You can only clock in to an approved shift.")

    now = datetime.now(timezone.utc)
    approved = {":approved": item.get("Status")}

    if action == "IN":
        # Clock-in opens a little before the start and closes when the shift ends
        start_at, end_at = item_window(item, get_locations(caller.org_id))
        tz_name = item.get("Timezone") or DEFAULT_TIMEZONE
        opens = start_at - timedelta(minutes=CLOCK_IN_EARLY_MINUTES)
        if now < opens:
            when = "today" if opens.astimezone(zone(tz_name)).date() == now.astimezone(zone(tz_name)).date() else opens.astimezone(zone(tz_name)).strftime("%a %-d %b")
            raise ApiError(400, f"Too early: you can clock in from {local_hhmm(opens, tz_name)} {when} "
                                f"({CLOCK_IN_EARLY_MINUTES} minutes before the shift starts).")
        if now >= end_at:
            raise ApiError(400, "This shift has already ended. Ask your manager to add your times.")
        if item.get("ClockInAt"):
            raise ApiError(409, "You've already clocked in to this shift.")
        where = check_position(item, body, enforce=True)

        # 1) Claim the "clocked in" marker on the profile (only one at a time)
        ref = active_shift_ref(item)
        try:
            table.update_item(
                Key=staff_profile_key(caller.org_id, caller.staff_id),
                UpdateExpression="SET ActiveShift = :ref",
                ConditionExpression="attribute_not_exists(ActiveShift)",
                ExpressionAttributeValues={":ref": ref},
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ApiError(409, "You're already clocked in to another shift. Clock out of it first.")
            raise
        # 2) Record the clock-in; if that fails, give the marker back
        try:
            guarded_update(
                item, {"ClockInAt": iso(now), "TimesheetStatus": "IN_PROGRESS", "BreakMinutes": 0,
                       **{f"ClockIn{k}": v for k, v in where.items()}},
                condition="#s = :approved AND attribute_not_exists(ClockInAt)",
                cond_names={"#s": "Status"}, cond_values=approved,
                conflict_message="This shift changed or was already clocked in. Refresh and try again.",
            )
        except Exception:
            release_active_shift(item)
            raise
        return response(200, {"message": f"Clocked in at {iso(now)}.", "clock_in": iso(now)})

    if not item.get("ClockInAt"):
        raise ApiError(409, "You haven't clocked in to this shift yet.")
    if item.get("ClockOutAt"):
        raise ApiError(409, "You've already clocked out of this shift.")
    still_open = "attribute_exists(ClockInAt) AND attribute_not_exists(ClockOutAt)"

    if action == "BREAK_START":
        if item.get("OnBreakSince"):
            raise ApiError(409, "You're already on a break.")
        guarded_update(item, {"OnBreakSince": iso(now)},
                       condition=f"{still_open} AND attribute_not_exists(OnBreakSince)")
        return response(200, {"message": "Break started."})

    if action == "BREAK_END":
        if not item.get("OnBreakSince"):
            raise ApiError(409, "You're not on a break.")
        total = Decimal(item.get("BreakMinutes", 0)) + Decimal(round(minutes_between(from_iso(item["OnBreakSince"]), now)))
        guarded_update(item, {"BreakMinutes": total},
                       condition=f"{still_open} AND OnBreakSince = :since",
                       cond_values={":since": item["OnBreakSince"]}, remove_fields=("OnBreakSince",))
        return response(200, {"message": f"Break ended. Total break: {total} minutes."})

    # action == "OUT"
    clock_in = from_iso(item["ClockInAt"])
    if minutes_between(clock_in, now) > MAX_SHIFT_MINUTES:
        raise ApiError(409, "This shift has been open for more than 24 hours. Ask a manager to correct the times.")
    breaks = Decimal(item.get("BreakMinutes", 0))
    if item.get("OnBreakSince"):  # clocking out ends any break in progress
        breaks += Decimal(round(minutes_between(from_iso(item["OnBreakSince"]), now)))
    worked = compute_worked_hours(clock_in, now, breaks)
    guarded_update(
        item,
        {"ClockOutAt": iso(now), "BreakMinutes": breaks, "WorkedHours": worked, "TimesheetStatus": "SUBMITTED",
         **{f"ClockOut{k}": v for k, v in recorded_position(item, body).items()}},
        condition=still_open, remove_fields=("OnBreakSince",),
    )
    release_active_shift(item)
    return response(200, {"message": f"Clocked out. You worked {worked} hours.", "worked_hours": worked})


def list_timesheets(caller, body, query):
    start = parse_date(query.get("from"))
    end = parse_date(query.get("to"))
    if end < start:
        raise ApiError(400, "'to' must be on or after 'from'.")
    if (date_cls.fromisoformat(end) - date_cls.fromisoformat(start)).days > MAX_TIMESHEET_RANGE_DAYS:
        raise ApiError(400, f"Choose a range of at most {MAX_TIMESHEET_RANGE_DAYS} days.")
    location_filter = str(query.get("location_id") or "").strip().lower()

    if not caller.is_reviewer or query.get("staff_id"):
        staff_id = clean_staff_id(query["staff_id"]) if caller.is_reviewer else caller.staff_id
        items = query_all(
            KeyConditionExpression=Key("PK").eq(staff_shifts_pk(caller.org_id, staff_id))
            & Key("SK").between(f"SHIFT#{start}#", f"SHIFT#{end}#~"),
        )
    else:
        items = query_all(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(org_shifts_gsi_pk(caller.org_id))
            & Key("GSI1SK").between(f"{start}#", f"{end}#~"),
        )

    items = [
        i for i in items
        if shift_authority(caller, i)
        and effective_status(i) == "APPROVED"
        and not i.get("Draft")
        and (not location_filter or i.get("LocationId") == location_filter)
    ]
    locations = get_locations(caller.org_id)
    rows = [shift_to_json(i, locations) for i in items]
    rows.sort(key=lambda r: (r["date"], r["full_name"].lower(), r["start_at"]))
    # Approved leave in the period, for payroll
    leave_query = {"from": start, "to": end, "status": "APPROVED"}
    if query.get("staff_id"):
        leave_query["staff_id"] = query["staff_id"]
    leave = json.loads(list_leave(caller, {}, leave_query)["body"])["leave"]
    if location_filter:
        profiles = {p["StaffId"]: p for p in query_all(
            KeyConditionExpression=Key("PK").eq(f"ORG#{caller.org_id}") & Key("SK").begins_with("STAFF#"))}
        leave = [l for l in leave if location_filter in staff_locations(profiles.get(l["staff_id"], {}))]
    return response(200, {"timesheets": rows, "leave": leave, "from": start, "to": end})


def load_reviewable_timesheet(caller, body, verb):
    require_reviewer(caller)
    item, authority = load_target_shift(caller, body)
    if authority == "owner":
        raise ApiError(403, f"You can't {verb} your own timesheet.")
    if effective_status(item) != "APPROVED":
        raise ApiError(409, "Timesheets only apply to approved shifts.")
    return item


def adjust_timesheet(caller, body, query):
    item = load_reviewable_timesheet(caller, body, "correct")

    note = parse_reason(body.get("note"))
    if len(note) < 3:
        raise ApiError(400, "Add a short note explaining the correction.")
    tz_name = item_times(item, get_locations(caller.org_id))[2]   # times without an offset are local to the site
    clock_in = parse_timestamp(body.get("clock_in"), "Clock-in time", tz_name)
    if body.get("clock_out"):
        clock_out = parse_timestamp(body.get("clock_out"), "Clock-out time", tz_name)
    elif item.get("ClockOutAt"):
        clock_out = from_iso(item["ClockOutAt"])
    elif item.get("ClockInAt"):
        clock_out = None  # still working: only the clock-in time is being fixed
    else:
        raise ApiError(400, "Enter both the clock-in and clock-out times.")

    try:
        break_minutes = Decimal(str(body.get("break_minutes", item.get("BreakMinutes", 0)) or 0))
    except InvalidOperation:
        raise ApiError(400, "Break minutes must be a number.")
    if not break_minutes.is_finite() or break_minutes < 0 or break_minutes != break_minutes.to_integral_value():
        raise ApiError(400, "Break minutes must be a whole number, 0 or more.")

    shift_day = date_cls.fromisoformat(item["Date"])
    if abs((clock_in.date() - shift_day).days) > 1:
        raise ApiError(400, "The clock-in time must be within a day of the shift date.")

    changes = {
        "ClockInAt": iso(clock_in),
        "BreakMinutes": break_minutes,
        "AdjustedBy": caller.staff_id,
        "AdjustedAt": iso(datetime.now(timezone.utc)),
        "AdjustNote": note,
    }
    removes = ["TimesheetApprovedBy", "TimesheetApprovedAt", "ApprovedHours"]
    if clock_out:
        duration = minutes_between(clock_in, clock_out)
        if duration <= 0:
            raise ApiError(400, "Clock-out must be after clock-in.")
        if duration > MAX_SHIFT_MINUTES:
            raise ApiError(400, "A shift can't be longer than 24 hours.")
        if float(break_minutes) >= duration:
            raise ApiError(400, "Breaks can't be as long as the whole shift.")
        changes.update({
            "ClockOutAt": iso(clock_out),
            "WorkedHours": compute_worked_hours(clock_in, clock_out, break_minutes),
            "TimesheetStatus": "SUBMITTED",
        })
        removes.append("OnBreakSince")
    else:
        changes["TimesheetStatus"] = "IN_PROGRESS"

    guarded_update(item, changes, condition="#s = :current",
                   cond_names={"#s": "Status"}, cond_values={":current": item.get("Status")},
                   remove_fields=tuple(removes))
    if clock_out:
        release_active_shift(item)  # fixes a forgotten clock-out
    return response(200, {"message": f"Timesheet corrected for {item.get('FullName')}. It needs approving again."})


def approve_timesheet(caller, body, query):
    item = load_reviewable_timesheet(caller, body, "approve")
    status = item.get("TimesheetStatus")
    if status == "APPROVED":
        raise ApiError(409, "This timesheet is already approved.")
    if status != "SUBMITTED":
        raise ApiError(409, "This timesheet can't be approved until the shift is clocked out.")

    guarded_update(
        item,
        {"TimesheetStatus": "APPROVED", "TimesheetApprovedBy": caller.staff_id,
         "TimesheetApprovedAt": iso(datetime.now(timezone.utc)), "ApprovedHours": item.get("WorkedHours")},
        condition="TimesheetStatus = :submitted",
        cond_values={":submitted": "SUBMITTED"},
        conflict_message="This timesheet was changed. Refresh and try again.",
    )
    return response(200, {"message": f"Timesheet approved for {item.get('FullName')} ({item.get('WorkedHours')} hours)."})


# ---------------------------------------------------------------- leave
#
#   staff request ──► PENDING ──approve──► APPROVED      (admin, or a manager of
#                        │                                 one of the person's locations)
#                        ├──reject──► REJECTED (with a reason)
#                        └──cancel──► CANCELLED
#
# * Leave added by an admin, or by a manager for someone else, is approved straight away.
# * Approved leave blocks shifts on those days. Approving leave that clashes with
#   existing shifts needs cancel_conflicting_shifts=true (the UI asks first).
# * Holiday counts against a yearly allowance (calendar year, default 28 days -
#   the UK statutory 5.6 weeks for a full-time worker). Days are calendar days
#   in the range, or 0.5 for a single half day.

LEAVE_TYPES = {"HOLIDAY": "Holiday", "SICK": "Sick", "UNPAID": "Unpaid leave", "OTHER": "Other leave"}
LEAVE_STATUSES = {"PENDING", "APPROVED", "REJECTED", "CANCELLED"}
LEAVE_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")
DEFAULT_HOLIDAY_ALLOWANCE = Decimal("28")
MAX_LEAVE_DAYS = 92
MAX_ALLOWANCE_DAYS = 366


def leave_key(org_id, staff_id, start, leave_id):
    return {"PK": staff_shifts_pk(org_id, staff_id), "SK": f"LEAVE#{start}#{leave_id}"}


def org_leave_gsi_pk(org_id):
    return f"ORG#{org_id}#LEAVE"


def leave_days(start, end, half_day=False, year=None):
    """Days of leave, optionally only those falling in `year`."""
    first, last = date_cls.fromisoformat(start), date_cls.fromisoformat(end)
    if year is not None:
        first, last = max(first, date_cls(year, 1, 1)), min(last, date_cls(year, 12, 31))
        if last < first:
            return Decimal("0")
    if half_day:
        return Decimal("0.5")
    return Decimal((last - first).days + 1)


def holiday_allowance(profile):
    value = (profile or {}).get("HolidayAllowanceDays")
    return Decimal(str(value)) if value is not None else DEFAULT_HOLIDAY_ALLOWANCE


def parse_allowance(value):
    try:
        days = Decimal(str(value))
    except InvalidOperation:
        raise ApiError(400, "Holiday allowance must be a number of days.")
    if not days.is_finite() or days < 0 or days > MAX_ALLOWANCE_DAYS or (days * 2) % 1 != 0:
        raise ApiError(400, f"Holiday allowance must be between 0 and {MAX_ALLOWANCE_DAYS} days, in half days.")
    return days


def person_leave(org_id, staff_id):
    return query_all(
        KeyConditionExpression=Key("PK").eq(staff_shifts_pk(org_id, staff_id)) & Key("SK").begins_with("LEAVE#")
    )


def holiday_summary(profile, leave_items, year):
    """Allowance, approved ('taken'), pending and remaining holiday for a year."""
    taken = pending = Decimal("0")
    for item in leave_items:
        if item.get("LeaveType") != "HOLIDAY":
            continue
        days = leave_days(item["StartDate"], item["EndDate"], item.get("HalfDay", False), year)
        if item.get("Status") == "APPROVED":
            taken += days
        elif item.get("Status") == "PENDING":
            pending += days
    allowance = holiday_allowance(profile)
    return {"year": year, "allowance": allowance, "taken": taken, "pending": pending,
            "remaining": allowance - taken - pending}


def leave_to_json(item):
    return {
        "leave_id": item["LeaveId"],
        "staff_id": item["StaffId"],
        "full_name": item.get("FullName", ""),
        "leave_type": item["LeaveType"],
        "leave_type_name": LEAVE_TYPES.get(item["LeaveType"], item["LeaveType"]),
        "start_date": item["StartDate"],
        "end_date": item["EndDate"],
        "half_day": item.get("HalfDay", False),
        "days": item.get("Days"),
        "status": item.get("Status"),
        "note": item.get("Note", ""),
        "reason": item.get("RejectionReason") or item.get("CancelReason") or "",
        "created_by": item.get("CreatedBy"),
        "reviewed_by": item.get("ReviewedBy"),
    }


def approved_leave_on(org_id, staff_id, day):
    """The person's approved leave covering `day`, if any."""
    for item in person_leave(org_id, staff_id):
        if item.get("Status") == "APPROVED" and item["StartDate"] <= day <= item["EndDate"]:
            return item
    return None


def check_not_on_leave(org_id, staff_id, day):
    leave = approved_leave_on(org_id, staff_id, day)
    if leave:
        kind = LEAVE_TYPES.get(leave["LeaveType"], "leave").lower()
        when = leave["StartDate"] if leave["StartDate"] == leave["EndDate"] else f"{leave['StartDate']} to {leave['EndDate']}"
        raise ApiError(409, f"{leave.get('FullName') or staff_id} is on approved {kind} on {day} ({when}).")


def shifts_during(org_id, staff_id, start, end):
    """Pending/approved shifts for the person starting within the leave dates."""
    items = query_all(
        KeyConditionExpression=Key("PK").eq(staff_shifts_pk(org_id, staff_id))
        & Key("SK").between(f"SHIFT#{start}#", f"SHIFT#{end}#~"),
    )
    return [i for i in items if effective_status(i) in ACTIVE_STATUSES]


def leave_authority(caller, profile):
    """'admin', 'manager' (may review), 'owner', or None."""
    if caller.is_admin:
        return "admin"
    if caller.is_manager and profile["StaffId"] != caller.staff_id and can_manage_person(caller, profile):
        return "manager"
    if profile["StaffId"] == caller.staff_id:
        return "owner"
    return None


def describe_conflicts(shifts):
    shown = []
    for s in sorted(shifts, key=lambda i: i["SK"])[:5]:
        start_time, end_time, _ = item_times(s)
        shown.append(f"{s['Date']} {start_time}–{end_time}")
    more = f" and {len(shifts) - 5} more" if len(shifts) > 5 else ""
    return ", ".join(shown) + more


def request_leave(caller, body, query):
    # Staff request for themselves; admins and managers can also add leave for others.
    if caller.is_reviewer and body.get("staff_id"):
        staff_id = clean_staff_id(body.get("staff_id"))
    else:
        staff_id = caller.staff_id
    profile = get_profile(caller.org_id, staff_id)
    if not profile or not leave_authority(caller, {**profile, "StaffId": staff_id}):
        raise ApiError(404, f"Staff ID '{staff_id}' not found.")
    if profile.get("IsActive") is False:
        raise ApiError(400, f"Staff {staff_id} is deactivated.")
    authority = leave_authority(caller, {**profile, "StaffId": staff_id})

    leave_type = str(body.get("leave_type") or "").strip().upper()
    if leave_type not in LEAVE_TYPES:
        raise ApiError(400, f"leave_type must be one of: {', '.join(sorted(LEAVE_TYPES))}.")
    start = parse_date(body.get("start_date"))
    end = parse_date(body.get("end_date") or body.get("start_date"))
    if end < start:
        raise ApiError(400, "The end date must be on or after the start date.")
    half_day = body.get("half_day") is True
    if half_day and start != end:
        raise ApiError(400, "A half day must be a single date.")
    days = leave_days(start, end, half_day)
    if days > MAX_LEAVE_DAYS:
        raise ApiError(400, f"A single leave request can be at most {MAX_LEAVE_DAYS} days. Split longer leave into several requests.")
    note = parse_reason(body.get("note"))

    existing = person_leave(caller.org_id, staff_id)
    for item in existing:
        if item.get("Status") in ("PENDING", "APPROVED") and item["StartDate"] <= end and start <= item["EndDate"]:
            raise ApiError(409, f"{profile.get('FullName')} already has {LEAVE_TYPES[item['LeaveType']].lower()} "
                                f"from {item['StartDate']} to {item['EndDate']} that overlaps these dates.")

    if leave_type == "HOLIDAY":
        for year in range(int(start[:4]), int(end[:4]) + 1):
            summary = holiday_summary(profile, existing, year)
            needed = leave_days(start, end, half_day, year)
            if needed > summary["remaining"]:
                raise ApiError(400, f"Not enough holiday left for {year}: {summary['remaining']} day(s) remaining "
                                    f"(including pending requests), {needed} requested.")

    auto_approve = authority in ("admin", "manager")
    conflicts = shifts_during(caller.org_id, staff_id, start, end)
    if auto_approve and conflicts:
        raise ApiError(409, f"{profile.get('FullName')} has {len(conflicts)} shift(s) during this leave "
                            f"({describe_conflicts(conflicts)}). Cancel them first, or add the leave as a request and approve it.")

    now = now_iso()
    leave_id = uuid.uuid4().hex[:12]
    item = {
        **leave_key(caller.org_id, staff_id, start, leave_id),
        "GSI1PK": org_leave_gsi_pk(caller.org_id),
        "GSI1SK": f"{start}#{staff_id}#{leave_id}",
        "Type": "LEAVE",
        "LeaveId": leave_id,
        "OrgId": caller.org_id,
        "StaffId": staff_id,
        "FullName": profile.get("FullName", ""),
        "LocationIds": sorted(staff_locations(profile)),  # who gets told about the request
        "LeaveType": leave_type,
        "StartDate": start,
        "EndDate": end,
        "HalfDay": half_day,
        "Days": days,
        "Note": note,
        "Status": "APPROVED" if auto_approve else "PENDING",
        "CreatedAt": now,
        "CreatedBy": caller.staff_id,
    }
    if auto_approve:
        item.update({"ReviewedBy": caller.staff_id, "ReviewedAt": now})
    table.put_item(Item=item)

    if auto_approve:
        message = f"{LEAVE_TYPES[leave_type]} added and approved for {profile.get('FullName')} ({days} day(s))."
    else:
        message = f"{LEAVE_TYPES[leave_type]} request sent for approval ({days} day(s))."
        visible = [c for c in conflicts if not c.get("Draft")]   # drafts aren't shown to staff yet
        if visible:
            message += f" Note: you have {len(visible)} shift(s) in this period; they'll be cancelled if the leave is approved."
    return response(201, {"message": message, "leave_id": leave_id, "status": item["Status"]})


def load_target_leave(caller, body):
    if caller.is_reviewer and body.get("staff_id"):
        staff_id = clean_staff_id(body.get("staff_id"))
    else:
        staff_id = caller.staff_id
    start = parse_date(body.get("start_date"))
    leave_id = str(body.get("leave_id") or "").strip().lower()
    if not LEAVE_ID_RE.match(leave_id):
        raise ApiError(400, "leave_id is missing or invalid.")
    item = table.get_item(Key=leave_key(caller.org_id, staff_id, start, leave_id)).get("Item")
    profile = get_profile(caller.org_id, staff_id)
    authority = leave_authority(caller, {**(profile or {}), "StaffId": staff_id}) if item and profile else None
    if not item or not authority:
        raise ApiError(404, "Leave request not found.")
    return item, authority


def update_leave_status(item, changes, remove_fields=()):
    """Change a leave item only if its status hasn't changed since we read it."""
    names = {"#s": "Status"}
    values = {":current": item["Status"]}
    sets = []
    for i, (field, value) in enumerate(changes.items()):
        names[f"#f{i}"] = field
        values[f":v{i}"] = value
        sets.append(f"#f{i} = :v{i}")
    expression = "SET " + ", ".join(sets)
    if remove_fields:
        names.update({f"#r{j}": f for j, f in enumerate(remove_fields)})
        expression += " REMOVE " + ", ".join(f"#r{j}" for j in range(len(remove_fields)))
    try:
        table.update_item(Key={"PK": item["PK"], "SK": item["SK"]}, UpdateExpression=expression,
                          ConditionExpression="#s = :current", ExpressionAttributeNames=names,
                          ExpressionAttributeValues=values)
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(409, "This leave request was changed by someone else. Refresh and try again.")
        raise


def review_leave(caller, body, query):
    require_reviewer(caller)
    item, authority = load_target_leave(caller, body)
    if authority == "owner":
        raise ApiError(403, "You can't review your own leave.")
    decision = str(body.get("decision") or "").strip().upper()
    if decision not in ("APPROVE", "REJECT"):
        raise ApiError(400, "decision must be APPROVE or REJECT.")
    if item["Status"] != "PENDING":
        raise ApiError(409, f"This leave request is already {item['Status'].lower()}.")
    now = now_iso()

    if decision == "REJECT":
        update_leave_status(item, {"Status": "REJECTED", "ReviewedBy": caller.staff_id, "ReviewedAt": now,
                                   "RejectionReason": parse_reason(body.get("reason")) or "No reason given"})
        return response(200, {"message": f"Leave rejected for {item.get('FullName')}."})

    conflicts = shifts_during(caller.org_id, item["StaffId"], item["StartDate"], item["EndDate"])
    started = [s for s in conflicts if s.get("ClockInAt")]
    if started:
        raise ApiError(409, f"{item.get('FullName')} has already worked during this leave "
                            f"({describe_conflicts(started)}). Change the leave dates instead.")
    if conflicts and body.get("cancel_conflicting_shifts") is not True:
        return response(409, {
            "error": f"{item.get('FullName')} has {len(conflicts)} shift(s) during this leave: "
                     f"{describe_conflicts(conflicts)}. Approve and cancel those shifts?",
            "conflicting_shifts": len(conflicts),
        })

    # Approve first (so nobody else can act on it), then cancel the clashing shifts.
    update_leave_status(item, {"Status": "APPROVED", "ReviewedBy": caller.staff_id, "ReviewedAt": now})
    kind = LEAVE_TYPES[item["LeaveType"]].lower()
    cancelled = 0
    for shift in conflicts:
        try:
            conditional_update(shift, {
                "Status": "CANCELLED", "CancelledBy": caller.staff_id, "CancelledAt": now,
                "CancelReason": f"On approved {kind} ({item['StartDate']} to {item['EndDate']})",
                "CancelledForLeave": True,   # the leave email covers it; no separate shift email
            })
            cancelled += 1
        except ApiError:
            pass  # already changed by someone else
    extra = f" {cancelled} shift(s) in that period were cancelled." if cancelled else ""
    return response(200, {"message": f"Leave approved for {item.get('FullName')}.{extra}", "cancelled_shifts": cancelled})


def cancel_leave(caller, body, query):
    item, authority = load_target_leave(caller, body)
    if item["Status"] not in ("PENDING", "APPROVED"):
        raise ApiError(409, f"This leave is already {item['Status'].lower()}.")
    if authority == "owner" and item["Status"] == "APPROVED" and item["StartDate"] <= datetime.now(timezone.utc).date().isoformat():
        raise ApiError(403, "This leave has already started. Ask your manager to change it.")
    update_leave_status(item, {
        "Status": "CANCELLED", "CancelledBy": caller.staff_id, "CancelledAt": now_iso(),
        "CancelReason": parse_reason(body.get("reason")) or f"Cancelled by {caller.staff_id}",
    })
    return response(200, {"message": "Leave cancelled."})


def list_leave(caller, body, query):
    """Leave overlapping ?from..?to (default: this year), visible to the caller."""
    this_year = datetime.now(timezone.utc).year
    start = parse_date(query.get("from") or f"{this_year}-01-01")
    end = parse_date(query.get("to") or f"{this_year}-12-31")
    if end < start:
        raise ApiError(400, "'to' must be on or after 'from'.")
    status_filter = str(query.get("status") or "").strip().upper()
    if status_filter and status_filter not in LEAVE_STATUSES:
        raise ApiError(400, f"status must be one of: {', '.join(sorted(LEAVE_STATUSES))}.")

    # Leave is at most MAX_LEAVE_DAYS long, so anything overlapping the range
    # starts no earlier than that many days before it.
    earliest = (date_cls.fromisoformat(start) - timedelta(days=MAX_LEAVE_DAYS)).isoformat()
    if caller.is_reviewer and not query.get("staff_id"):
        items = query_all(IndexName="GSI1",
                          KeyConditionExpression=Key("GSI1PK").eq(org_leave_gsi_pk(caller.org_id))
                          & Key("GSI1SK").between(f"{earliest}#", f"{end}#~"))
    else:
        staff_id = clean_staff_id(query["staff_id"]) if caller.is_reviewer else caller.staff_id
        items = query_all(KeyConditionExpression=Key("PK").eq(staff_shifts_pk(caller.org_id, staff_id))
                          & Key("SK").between(f"LEAVE#{earliest}#", f"LEAVE#{end}#~"))

    profiles = {p["StaffId"]: p for p in query_all(
        KeyConditionExpression=Key("PK").eq(f"ORG#{caller.org_id}") & Key("SK").begins_with("STAFF#"))}
    visible = [
        i for i in items
        if i["EndDate"] >= start and (not status_filter or i["Status"] == status_filter)
        and leave_authority(caller, profiles.get(i["StaffId"], {"StaffId": i["StaffId"], "Role": "ADMIN"}))
    ]
    visible.sort(key=lambda i: (i["StartDate"], i.get("FullName", "").lower()))
    return response(200, {"leave": [leave_to_json(i) for i in visible], "from": start, "to": end})


def leave_balance(caller, body, query):
    staff_id = clean_staff_id(query["staff_id"]) if caller.is_reviewer and query.get("staff_id") else caller.staff_id
    profile = get_profile(caller.org_id, staff_id)
    if not profile or not leave_authority(caller, {**profile, "StaffId": staff_id}):
        raise ApiError(404, f"Staff ID '{staff_id}' not found.")
    year = int(query.get("year") or datetime.now(timezone.utc).year)
    if not 2000 <= year <= 2100:
        raise ApiError(400, "year looks wrong.")
    return response(200, {"staff_id": staff_id, **holiday_summary(profile, person_leave(caller.org_id, staff_id), year)})


# ---------------------------------------------------------------- bulk scheduling
#
# Repeating shifts and "copy week" create many shifts at once. Each date is
# checked with the normal rules; dates that clash (leave, overlaps, ...) are
# skipped and reported instead of failing the whole request. People get ONE
# summary email instead of one per shift (a NOTICE record the notifier sends).

MAX_REPEAT_WEEKS = 12
MAX_BULK_SHIFTS = 150
NOTICE_TTL_DAYS = 7


def queue_notice(org_id, staff_id, subject, message):
    """Ask the notifier to email one person (picked up from the table's stream)."""
    notice_id = uuid.uuid4().hex[:12]
    table.put_item(Item={
        "PK": staff_shifts_pk(org_id, staff_id),
        "SK": f"NOTICE#{now_iso()}#{notice_id}",
        "Type": "NOTICE",
        "OrgId": org_id,
        "StaffId": staff_id,
        "Subject": subject,
        "Message": message,
        "ExpiresAt": int(datetime.now(timezone.utc).timestamp()) + NOTICE_TTL_DAYS * 86400,  # DynamoDB TTL
    })


def notify_scheduled(org_id, created, actor_id):
    """One email per person listing the shifts just scheduled for them."""
    by_person = {}
    for c in created:
        if c["staff_id"] != actor_id:
            by_person.setdefault(c["staff_id"], []).append(c)
    for staff_id, shifts in by_person.items():
        shifts.sort(key=lambda c: (c["date"], c["start_time"]))
        lines = []
        for c in shifts[:20]:
            day = date_cls.fromisoformat(c["date"]).strftime("%a %-d %b %Y")
            where = f" at {c['location_name']}" if c.get("location_name") else ""
            lines.append(f"• {day}, {c['start_time']}–{c['end_time']}{where}")
        if len(shifts) > 20:
            lines.append(f"• …and {len(shifts) - 20} more")
        count = f"{len(shifts)} shift{'s' if len(shifts) != 1 else ''}"
        queue_notice(org_id, staff_id, f"You've been scheduled for {count}",
                     f"You've been scheduled for {count}:\n" + "\n".join(lines))


def create_many(caller, requests):
    """Create shifts one by one; returns (created, skipped)."""
    created, skipped = [], []
    for req in requests:
        try:
            result = json.loads(log_shift(caller, req, {}, bulk=True)["body"])
            created.append({**req, "shift_id": result["shift_id"], "status": result["status"]})
        except ApiError as e:
            skipped.append({"staff_id": req["staff_id"], "date": req["date"], "reason": e.message})
    return created, skipped


def bulk_response(created, skipped, what):
    message = f"{what}: created {len(created)} shift(s)."
    if skipped:
        message += f" Skipped {len(skipped)}: " + "; ".join(f"{s['staff_id']} on {s['date']} ({s['reason']})" for s in skipped[:5])
        if len(skipped) > 5:
            message += f"; and {len(skipped) - 5} more"
    return response(201 if created else 409 if skipped else 200,
                    {"message": message, "created": created, "skipped": skipped})


def repeat_shift(caller, body, query):
    """The same shift on chosen weekdays for several weeks (managers/admins, for staff)."""
    require_reviewer(caller)
    staff_id = clean_staff_id(body.get("staff_id"))
    if staff_id == caller.staff_id and not caller.is_admin:
        raise ApiError(403, "Request your own shifts one at a time.")
    start = date_cls.fromisoformat(parse_date(body.get("start_date")))
    weekdays = body.get("weekdays")
    if not isinstance(weekdays, list) or not weekdays or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in weekdays):
        raise ApiError(400, "weekdays must be a list of numbers 0-6 (0 = Monday).")
    weeks = body.get("weeks")
    if not isinstance(weeks, int) or isinstance(weeks, bool) or not 1 <= weeks <= MAX_REPEAT_WEEKS:
        raise ApiError(400, f"weeks must be a whole number from 1 to {MAX_REPEAT_WEEKS}.")
    start_time, end_time = resolve_times(body)   # validate once up front

    dates = [start + timedelta(days=i) for i in range(weeks * 7) if (start + timedelta(days=i)).weekday() in set(weekdays)]
    if len(dates) > MAX_BULK_SHIFTS:
        raise ApiError(400, f"That would create more than {MAX_BULK_SHIFTS} shifts.")
    draft = body.get("draft") is True
    requests = [{"staff_id": staff_id, "date": d.isoformat(), "start_time": start_time, "end_time": end_time,
                 "location_id": body.get("location_id"), "draft": draft} for d in dates]
    created, skipped = create_many(caller, requests)
    locations = get_locations(caller.org_id)
    for c in created:
        c["location_name"] = locations.get(c.get("location_id"), {}).get("Name", "")
    if not draft:
        notify_scheduled(caller.org_id, created, caller.staff_id)
    return bulk_response(created, skipped, "Repeating shift")


def copy_week(caller, body, query):
    """Copy the approved shifts of one week into another (same weekday, times,
    person and location). Managers copy only shifts at their locations."""
    require_reviewer(caller)
    def monday(value, label):
        d = date_cls.fromisoformat(parse_date(value))
        return d - timedelta(days=d.weekday())
    source, target = monday(body.get("from_week"), "from_week"), monday(body.get("to_week"), "to_week")
    if source == target:
        raise ApiError(400, "Choose a different week to copy into.")
    location_filter = str(body.get("location_id") or "").strip().lower()

    items = query_all(IndexName="GSI1",
                      KeyConditionExpression=Key("GSI1PK").eq(org_shifts_gsi_pk(caller.org_id))
                      & Key("GSI1SK").between(f"{source.isoformat()}#", f"{(source + timedelta(days=6)).isoformat()}#~"))
    offset = target - source
    requests = []
    for item in sorted(items, key=lambda i: (i["Date"], i.get("StartAt", ""))):
        if effective_status(item) != "APPROVED" or shift_authority(caller, item) not in ("admin", "manager"):
            continue
        if location_filter and item.get("LocationId") != location_filter:
            continue
        start_time, end_time, _ = item_times(item)
        requests.append({"staff_id": item["StaffId"], "start_time": start_time, "end_time": end_time,
                         "date": (date_cls.fromisoformat(item["Date"]) + offset).isoformat(),
                         "location_id": item.get("LocationId"), "location_name": item.get("LocationName", ""),
                         "draft": body.get("draft") is True})
    if not requests:
        raise ApiError(400, f"No approved shifts to copy in the week of {source.isoformat()}.")
    if len(requests) > MAX_BULK_SHIFTS:
        raise ApiError(400, f"That week has more than {MAX_BULK_SHIFTS} shifts; copy one location at a time.")
    created, skipped = create_many(caller, requests)
    if body.get("draft") is not True:
        notify_scheduled(caller.org_id, created, caller.staff_id)
    return bulk_response(created, skipped, f"Copied week of {source.isoformat()}")


def publish_week(caller, body, query):
    """Make a week's draft shifts visible to staff, and email each person once."""
    require_reviewer(caller)
    d = date_cls.fromisoformat(parse_date(body.get("week")))
    monday = d - timedelta(days=d.weekday())
    location_filter = str(body.get("location_id") or "").strip().lower()
    items = query_all(IndexName="GSI1",
                      KeyConditionExpression=Key("GSI1PK").eq(org_shifts_gsi_pk(caller.org_id))
                      & Key("GSI1SK").between(f"{monday.isoformat()}#", f"{(monday + timedelta(days=6)).isoformat()}#~"))
    drafts = [i for i in items
              if i.get("Draft") and effective_status(i) in ACTIVE_STATUSES
              and shift_authority(caller, i) in ("admin", "manager")
              and (not location_filter or i.get("LocationId") == location_filter)]
    if not drafts:
        raise ApiError(400, f"There are no draft shifts to publish in the week of {monday.isoformat()}.")

    now = now_iso()
    published = []
    for item in drafts:
        try:
            table.update_item(
                Key={"PK": item["PK"], "SK": item["SK"]},
                UpdateExpression="SET PublishedAt = :t, PublishedBy = :by REMOVE #d",
                ConditionExpression="attribute_exists(#d)",   # not already published by someone else
                ExpressionAttributeNames={"#d": "Draft"},
                ExpressionAttributeValues={":t": now, ":by": caller.staff_id},
            )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                continue
            raise
        start_time, end_time, _ = item_times(item)
        published.append({"staff_id": item["StaffId"], "date": item["Date"], "start_time": start_time,
                          "end_time": end_time, "location_name": item.get("LocationName", "")})
    notify_scheduled(caller.org_id, published, caller.staff_id)
    people = len({p["staff_id"] for p in published})
    return response(200, {"message": f"Published {len(published)} shift(s); {people} person(s) notified.",
                          "published": len(published), "people": people})


# ---------------------------------------------------------------- availability
#
# Staff say when they can work: a weekly pattern (per weekday: available,
# unavailable, or available only between two times) plus one-off dates that
# override it. It's a preference, not a rule: scheduling someone outside it
# needs ignore_availability=true (the UI asks "schedule anyway?"), and bulk
# actions skip those dates.
#
#   Weekly pattern : PK = ORG#<org>#STAFF#<id>  SK = AVAIL#WEEKLY
#   One-off date   : PK = ORG#<org>#STAFF#<id>  SK = AVAIL#DATE#<date>

AVAIL_STATUSES = {"AVAILABLE", "UNAVAILABLE", "PARTIAL"}
WEEKDAY_NAMES = ["Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays"]


def avail_key(org_id, staff_id, suffix):
    return {"PK": staff_shifts_pk(org_id, staff_id), "SK": f"AVAIL#{suffix}"}


def parse_avail_entry(entry, label):
    if not isinstance(entry, dict):
        raise ApiError(400, f"{label}: expected an object with status (and from/to for PARTIAL).")
    status = str(entry.get("status") or "AVAILABLE").strip().upper()
    if status not in AVAIL_STATUSES:
        raise ApiError(400, f"{label}: status must be AVAILABLE, UNAVAILABLE or PARTIAL.")
    clean = {"Status": status}
    if status == "PARTIAL":
        start = parse_clock_time(entry.get("from"), f"{label} 'from'")
        end = parse_clock_time(entry.get("to"), f"{label} 'to'")
        if end <= start:
            raise ApiError(400, f"{label}: 'to' must be later than 'from' (same day).")
        clean.update({"From": start, "To": end})
    note = parse_reason(entry.get("note"))
    if note:
        clean["Note"] = note
    return clean


def person_availability(org_id, staff_id):
    items = query_all(KeyConditionExpression=Key("PK").eq(staff_shifts_pk(org_id, staff_id)) & Key("SK").begins_with("AVAIL#"))
    weekly = next((i for i in items if i["SK"] == "AVAIL#WEEKLY"), {})
    dates = {i["Date"]: i for i in items if i["SK"].startswith("AVAIL#DATE#")}
    return weekly, dates


def availability_on(weekly, dates, day):
    """(entry, source) for a date: the one-off entry if there is one, else the weekly pattern."""
    if day in dates:
        return dates[day], "date"
    entry = (weekly.get("Days") or {}).get(str(date_cls.fromisoformat(day).weekday()))
    return (entry or {"Status": "AVAILABLE"}), "weekly"


def availability_problem(org_id, staff_id, day, start_time, end_time, name=None):
    """A human-readable reason if the shift is outside the person's availability, else None."""
    weekly, dates = person_availability(org_id, staff_id)
    entry, source = availability_on(weekly, dates, day)
    who = name or staff_id
    when = f"on {day}" if source == "date" else f"on {WEEKDAY_NAMES[date_cls.fromisoformat(day).weekday()]}"
    note = f" ({entry['Note']})" if entry.get("Note") else ""
    if entry["Status"] == "UNAVAILABLE":
        return f"{who} is unavailable {when}{note}."
    if entry["Status"] == "PARTIAL":
        overnight = end_time <= start_time
        if overnight or start_time < entry["From"] or end_time > entry["To"]:
            return f"{who} is only available {entry['From']}–{entry['To']} {when}{note}."
    return None


def check_availability(caller, body, staff_id, day, start_time, end_time, name=None):
    """Scheduling someone else outside their availability needs confirmation."""
    if staff_id == caller.staff_id or body.get("ignore_availability") is True:
        return
    problem = availability_problem(caller.org_id, staff_id, day, start_time, end_time, name)
    if problem:
        raise ApiError(409, f"{problem} Schedule anyway?", {"unavailable": True})


def entry_to_json(entry):
    out = {"status": entry.get("Status", "AVAILABLE")}
    if entry.get("From"):
        out.update({"from": entry["From"], "to": entry["To"]})
    if entry.get("Note"):
        out["note"] = entry["Note"]
    return out


def availability_json(weekly, dates, start=None, end=None):
    days = {str(d): entry_to_json((weekly.get("Days") or {}).get(str(d)) or {}) for d in range(7)}
    one_off = sorted(
        ({"date": d, **entry_to_json(e)} for d, e in dates.items() if (not start or d >= start) and (not end or d <= end)),
        key=lambda x: x["date"])
    return {"weekly": days, "dates": one_off}


def get_availability(caller, body, query):
    staff_id = clean_staff_id(query["staff_id"]) if caller.is_reviewer and query.get("staff_id") else caller.staff_id
    if staff_id != caller.staff_id:
        load_managed_person(caller, staff_id)
    weekly, dates = person_availability(caller.org_id, staff_id)
    today = datetime.now(timezone.utc).date().isoformat()
    return response(200, {"staff_id": staff_id, **availability_json(weekly, dates, start=query.get("from") or today, end=query.get("to"))})


def team_availability(caller, body, query):
    """Availability of everyone the caller manages, for the dates shown on the rota."""
    require_reviewer(caller)
    start, end = parse_date(query.get("from")), parse_date(query.get("to"))
    if end < start or (date_cls.fromisoformat(end) - date_cls.fromisoformat(start)).days > 31:
        raise ApiError(400, "Choose a range of up to 31 days.")
    people = query_all(KeyConditionExpression=Key("PK").eq(f"ORG#{caller.org_id}") & Key("SK").begins_with("STAFF#"))
    result = {}
    for p in people:
        if p.get("IsActive") is False or not (caller.is_admin or can_manage_person(caller, p) or p["StaffId"] == caller.staff_id):
            continue
        weekly, dates = person_availability(caller.org_id, p["StaffId"])
        if weekly or dates:
            result[p["StaffId"]] = availability_json(weekly, dates, start, end)
    return response(200, {"availability": result, "from": start, "to": end})


def set_weekly_availability(caller, body, query):
    """People set their own weekly pattern."""
    days = body.get("days")
    if not isinstance(days, dict) or not set(days) <= {str(d) for d in range(7)}:
        raise ApiError(400, "days must be an object keyed by weekday 0-6 (0 = Monday).")
    clean = {k: parse_avail_entry(v, WEEKDAY_NAMES[int(k)]) for k, v in days.items()}
    table.put_item(Item={**avail_key(caller.org_id, caller.staff_id, "WEEKLY"), "Type": "AVAILABILITY",
                         "OrgId": caller.org_id, "StaffId": caller.staff_id, "Days": clean,
                         "UpdatedAt": now_iso()})
    return response(200, {"message": "Weekly availability saved."})


def set_date_availability(caller, body, query):
    day = parse_date(body.get("date"))
    if day < datetime.now(timezone.utc).date().isoformat():
        raise ApiError(400, "That date has already passed.")
    entry = parse_avail_entry(body, day)
    table.put_item(Item={**avail_key(caller.org_id, caller.staff_id, f"DATE#{day}"), "Type": "AVAILABILITY",
                         "OrgId": caller.org_id, "StaffId": caller.staff_id, "Date": day, **entry,
                         "UpdatedAt": now_iso()})
    return response(200, {"message": f"Availability for {day} saved."})


def delete_date_availability(caller, body, query):
    day = parse_date(body.get("date"))
    table.delete_item(Key=avail_key(caller.org_id, caller.staff_id, f"DATE#{day}"))
    return response(200, {"message": f"Removed the entry for {day}."})


# ---------------------------------------------------------------- open shifts
#
# A shift with nobody assigned yet. Staff at the location claim it:
#   * first come, first served (auto_approve) - a claim becomes a real shift at once
#   * "I'll choose" - claims wait for an admin/location manager to approve
# Approving creates a normal approved shift (so the usual "You've been
# scheduled" email goes out). When every place is filled, the open shift is
# FILLED and any remaining claims are turned down.
#
#   Open shift : PK = ORG#<org>#OPEN   SK = OPEN#<date>#<open_id>
#   Claims     : a map on the item, keyed by staff ID; Version guards against races.

OPEN_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")
MAX_OPEN_SLOTS = 20


def open_key(org_id, day, open_id):
    return {"PK": f"ORG#{org_id}#OPEN", "SK": f"OPEN#{day}#{open_id}"}


def claims_filled(item):
    return sum(1 for c in (item.get("Claims") or {}).values() if c.get("Status") == "APPROVED")


def open_to_json(item, caller):
    claims = item.get("Claims") or {}
    out = {
        "open_id": item["OpenId"], "date": item["Date"], "start_time": item["StartTime"], "end_time": item["EndTime"],
        "timezone": item.get("Timezone"), "start_at": item["StartAt"], "end_at": item["EndAt"], "hours": item["Hours"],
        "location_id": item["LocationId"], "location_name": item.get("LocationName", ""),
        "slots": item["Slots"], "filled": claims_filled(item), "auto_approve": item.get("AutoApprove", False),
        "note": item.get("Note", ""), "status": item["Status"], "created_by": item.get("CreatedBy"),
        "my_claim": (claims.get(caller.staff_id) or {}).get("Status"),
    }
    if caller.is_admin or (caller.is_manager and item["LocationId"] in caller.location_ids):
        out["claims"] = sorted(({"staff_id": sid, "full_name": c.get("FullName", ""), "status": c["Status"],
                                 "claimed_at": c.get("ClaimedAt")} for sid, c in claims.items()),
                               key=lambda c: c["claimed_at"] or "")
    return out


def can_manage_open(caller, item):
    return caller.is_admin or (caller.is_manager and item.get("LocationId") in caller.location_ids)


def org_profiles(org_id):
    return query_all(KeyConditionExpression=Key("PK").eq(f"ORG#{org_id}") & Key("SK").begins_with("STAFF#"))


def notify_open_reviewers(org_id, location_id, subject, message):
    for p in org_profiles(org_id):
        if p.get("IsActive") is False:
            continue
        if p.get("Role") == "ADMIN" or (p.get("Role") == "MANAGER" and location_id in staff_locations(p)):
            queue_notice(org_id, p["StaffId"], subject, message)


def describe_open(item):
    day = date_cls.fromisoformat(item["Date"]).strftime("%a %-d %b %Y")
    return f"{day}, {item['StartTime']}–{item['EndTime']} at {item.get('LocationName', '')}"


def post_open_shift(caller, body, query):
    require_reviewer(caller)
    locations = get_locations(caller.org_id)
    location_id = str(body.get("location_id") or "").strip().lower()
    loc = locations.get(location_id)
    if not loc or loc.get("IsActive") is False:
        raise ApiError(400, "Choose an active location for the open shift.")
    if caller.is_manager and location_id not in caller.location_ids:
        raise ApiError(403, f"You don't manage {loc.get('Name')}.")
    day = parse_date(body.get("date"))
    start_time, end_time = resolve_times(body)
    tz_name = location_timezone(loc)
    start_at, end_at = shift_window(day, start_time, end_time, tz_name)
    if start_at <= datetime.now(timezone.utc):
        raise ApiError(400, "An open shift must start in the future.")
    slots = body.get("slots", 1)
    if not isinstance(slots, int) or isinstance(slots, bool) or not 1 <= slots <= MAX_OPEN_SLOTS:
        raise ApiError(400, f"slots must be a whole number from 1 to {MAX_OPEN_SLOTS}.")
    open_id = uuid.uuid4().hex[:12]
    item = {
        **open_key(caller.org_id, day, open_id), "Type": "OPEN_SHIFT", "OpenId": open_id, "OrgId": caller.org_id,
        "LocationId": location_id, "LocationName": loc.get("Name", ""), "Date": day,
        "StartTime": start_time, "EndTime": end_time, "Timezone": tz_name,
        "StartAt": iso(start_at), "EndAt": iso(end_at), "Hours": window_hours(start_at, end_at),
        "Slots": slots, "AutoApprove": body.get("auto_approve") is True, "Note": parse_reason(body.get("note")),
        "Status": "OPEN", "Claims": {}, "Version": 0, "CreatedAt": now_iso(), "CreatedBy": caller.staff_id,
    }
    table.put_item(Item=item)

    # Tell the staff who could take it
    how = "first come, first served" if item["AutoApprove"] else "your manager will choose"
    places = f"{slots} people needed" if slots > 1 else "1 person needed"
    note = f" Note: {item['Note']}" if item["Note"] else ""
    told = 0
    for p in org_profiles(caller.org_id):
        if p.get("IsActive") is not False and p.get("Role", "STAFF") == "STAFF" and location_id in staff_locations(p):
            queue_notice(caller.org_id, p["StaffId"], f"Open shift: {describe_open(item)}",
                         f"An open shift is available: {describe_open(item)} ({places}, {how}). "
                         f"Open the app to claim it.{note}")
            told += 1
    return response(201, {"message": f"Open shift posted; {told} staff member(s) notified.", "open_id": open_id})


def list_open_shifts(caller, body, query):
    today = datetime.now(timezone.utc).date()
    start = parse_date(query.get("from") or (today - timedelta(days=1)).isoformat())
    end = parse_date(query.get("to") or (today + timedelta(days=90)).isoformat())
    items = query_all(KeyConditionExpression=Key("PK").eq(f"ORG#{caller.org_id}#OPEN")
                      & Key("SK").between(f"OPEN#{start}#", f"OPEN#{end}#~"))
    visible = []
    for item in items:
        if can_manage_open(caller, item):
            visible.append(item)
        elif caller.role == "STAFF" and item["LocationId"] in caller.location_ids and (
                item["Status"] == "OPEN" or caller.staff_id in (item.get("Claims") or {})):
            visible.append(item)
    visible.sort(key=lambda i: i["StartAt"])
    return response(200, {"open_shifts": [open_to_json(i, caller) for i in visible]})


def load_open(caller, body):
    day = parse_date(body.get("date"))
    open_id = str(body.get("open_id") or "").strip().lower()
    if not OPEN_ID_RE.match(open_id):
        raise ApiError(400, "open_id is missing or invalid.")
    item = table.get_item(Key=open_key(caller.org_id, day, open_id)).get("Item")
    if not item or not (can_manage_open(caller, item) or item["LocationId"] in caller.location_ids):
        raise ApiError(404, "Open shift not found.")
    return item


def save_open(item, changes):
    """Write changes only if nobody else changed the open shift meanwhile."""
    changes = {**changes, "Version": item.get("Version", 0) + 1}
    names = {f"#f{i}": k for i, k in enumerate(changes)}
    values = {f":v{i}": v for i, v in enumerate(changes.values())}
    values[":ver"] = item.get("Version", 0)
    try:
        table.update_item(Key={"PK": item["PK"], "SK": item["SK"]},
                          UpdateExpression="SET " + ", ".join(f"#f{i} = :v{i}" for i in range(len(changes))),
                          ConditionExpression="Version = :ver", ExpressionAttributeNames=names,
                          ExpressionAttributeValues=values)
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(409, "Someone else just updated this open shift. Refresh and try again.")
        raise


def create_claimed_shift(org_id, item, profile, actor_id):
    """Turn a claim into a normal approved shift. Checks the usual rules first."""
    staff_id = profile["StaffId"]
    locations = get_locations(org_id)
    start_at, end_at = datetime.fromisoformat(item["StartAt"]), datetime.fromisoformat(item["EndAt"])
    other = find_overlapping_shift(org_id, staff_id, start_at, end_at, locations)
    if other:
        raise overlap_error(staff_id, other, locations)
    check_not_on_leave(org_id, staff_id, item["Date"])
    now = now_iso()
    shift_id = uuid.uuid4().hex[:12]
    table.put_item(Item={
        **shift_key(org_id, staff_id, item["Date"], shift_id),
        "GSI1PK": org_shifts_gsi_pk(org_id), "GSI1SK": f"{item['Date']}#{staff_id}#{shift_id}",
        "Type": "SHIFT", "ShiftId": shift_id, "OrgId": org_id, "StaffId": staff_id,
        "FullName": profile.get("FullName", ""), "JobTitle": profile.get("JobTitle", ""),
        "Date": item["Date"], "StartTime": item["StartTime"], "EndTime": item["EndTime"], "Timezone": item["Timezone"],
        "StartAt": item["StartAt"], "EndAt": item["EndAt"], "ShiftType": classify_shift(item["StartTime"]),
        "Hours": item["Hours"], "Status": "APPROVED", "LocationId": item["LocationId"], "LocationName": item.get("LocationName", ""),
        "CreatedAt": now, "CreatedBy": actor_id, "ReviewedBy": actor_id, "ReviewedAt": now,
        "FromOpenShift": item["OpenId"],
    })
    return shift_id


def fill_status(item, claims):
    filled = sum(1 for c in claims.values() if c["Status"] == "APPROVED")
    if filled >= item["Slots"]:
        for c in claims.values():
            if c["Status"] == "PENDING":
                c["Status"] = "REJECTED"
                c["Reason"] = "All places were filled"
        return "FILLED"
    return "OPEN"


def claim_open_shift(caller, body, query):
    item = load_open(caller, body)
    if caller.role != "STAFF":
        raise ApiError(403, "Managers and admins schedule shifts directly instead of claiming them.")
    if item["LocationId"] not in caller.location_ids:
        raise ApiError(403, "You don't work at this location.")
    if item["Status"] != "OPEN":
        raise ApiError(409, f"This open shift is {item['Status'].lower()}.")
    if datetime.fromisoformat(item["StartAt"]) <= datetime.now(timezone.utc):
        raise ApiError(409, "This shift has already started.")
    claims = dict(item.get("Claims") or {})
    if caller.staff_id in claims and claims[caller.staff_id]["Status"] in ("PENDING", "APPROVED"):
        raise ApiError(409, "You've already claimed this shift.")
    # Check now that the person could actually work it
    locations = get_locations(caller.org_id)
    other = find_overlapping_shift(caller.org_id, caller.staff_id, datetime.fromisoformat(item["StartAt"]),
                                   datetime.fromisoformat(item["EndAt"]), locations)
    if other:
        raise overlap_error(caller.staff_id, other, locations)
    check_not_on_leave(caller.org_id, caller.staff_id, item["Date"])

    claim = {"Status": "PENDING", "FullName": caller.full_name, "ClaimedAt": now_iso()}
    if item.get("AutoApprove"):
        claim["ShiftId"] = create_claimed_shift(caller.org_id, item, caller.profile, caller.staff_id)
        claim["Status"] = "APPROVED"
    claims[caller.staff_id] = claim
    try:
        save_open(item, {"Claims": claims, "Status": fill_status(item, claims)})
    except ApiError:
        if claim.get("ShiftId"):   # lost a race for the last place: undo the shift we just made
            table.delete_item(Key=shift_key(caller.org_id, caller.staff_id, item["Date"], claim["ShiftId"]))
        raise
    if claim["Status"] == "APPROVED":
        notify_open_reviewers(caller.org_id, item["LocationId"], f"Open shift claimed by {caller.full_name}",
                              f"{caller.full_name} ({caller.staff_id}) took the open shift {describe_open(item)} (first come, first served).")
        return response(200, {"message": f"It's yours: {describe_open(item)}.", "status": "APPROVED"})
    notify_open_reviewers(caller.org_id, item["LocationId"], f"Claim for an open shift from {caller.full_name}",
                          f"{caller.full_name} ({caller.staff_id}) would like the open shift {describe_open(item)}. Approve or reject it in the app.")
    return response(200, {"message": "Claim sent. Your manager will confirm.", "status": "PENDING"})


def withdraw_claim(caller, body, query):
    item = load_open(caller, body)
    claims = dict(item.get("Claims") or {})
    if (claims.get(caller.staff_id) or {}).get("Status") != "PENDING":
        raise ApiError(409, "You have no pending claim on this shift.")
    claims[caller.staff_id] = {**claims[caller.staff_id], "Status": "WITHDRAWN"}
    save_open(item, {"Claims": claims})
    return response(200, {"message": "Claim withdrawn."})


def decide_claim(caller, body, query):
    require_reviewer(caller)
    item = load_open(caller, body)
    if not can_manage_open(caller, item):
        raise ApiError(404, "Open shift not found.")
    staff_id = clean_staff_id(body.get("staff_id"))
    claims = dict(item.get("Claims") or {})
    if (claims.get(staff_id) or {}).get("Status") != "PENDING":
        raise ApiError(409, "That claim isn't pending.")
    decision = str(body.get("decision") or "").strip().upper()
    if decision not in ("APPROVE", "REJECT"):
        raise ApiError(400, "decision must be APPROVE or REJECT.")
    claim = dict(claims[staff_id])
    if decision == "REJECT":
        claim.update({"Status": "REJECTED", "Reason": parse_reason(body.get("reason")) or "Not selected"})
        claims[staff_id] = claim
        save_open(item, {"Claims": claims})
        queue_notice(caller.org_id, staff_id, "Open shift: not this time",
                     f"Your claim for the open shift {describe_open(item)} wasn't accepted. Reason: {claim['Reason']}")
        return response(200, {"message": f"Claim from {claim.get('FullName')} rejected."})

    if item["Status"] != "OPEN":
        raise ApiError(409, f"This open shift is {item['Status'].lower()}.")
    profile = get_profile(caller.org_id, staff_id)
    if not profile or profile.get("IsActive") is False:
        raise ApiError(400, f"Staff {staff_id} is no longer active.")
    profile.setdefault("StaffId", staff_id)
    claim["ShiftId"] = create_claimed_shift(caller.org_id, item, profile, caller.staff_id)
    claim["Status"] = "APPROVED"
    claims[staff_id] = claim
    status = fill_status(item, claims)
    try:
        save_open(item, {"Claims": claims, "Status": status})
    except ApiError:
        table.delete_item(Key=shift_key(caller.org_id, staff_id, item["Date"], claim["ShiftId"]))
        raise
    for sid, c in claims.items():   # tell anyone turned down because it's now full
        if c["Status"] == "REJECTED" and c.get("Reason") == "All places were filled" and (item.get("Claims") or {}).get(sid, {}).get("Status") == "PENDING":
            queue_notice(caller.org_id, sid, "Open shift: not this time",
                         f"The open shift {describe_open(item)} has been filled.")
    extra = " All places are now filled." if status == "FILLED" else ""
    return response(200, {"message": f"{claim.get('FullName')} gets the shift.{extra}"})


def cancel_open_shift(caller, body, query):
    require_reviewer(caller)
    item = load_open(caller, body)
    if not can_manage_open(caller, item):
        raise ApiError(404, "Open shift not found.")
    if item["Status"] == "CANCELLED":
        raise ApiError(409, "This open shift is already cancelled.")
    claims = dict(item.get("Claims") or {})
    for sid, c in claims.items():
        if c["Status"] == "PENDING":
            claims[sid] = {**c, "Status": "REJECTED", "Reason": "Open shift cancelled"}
            queue_notice(caller.org_id, sid, "Open shift cancelled", f"The open shift {describe_open(item)} has been cancelled.")
    save_open(item, {"Status": "CANCELLED", "Claims": claims, "CancelledBy": caller.staff_id})
    filled = claims_filled(item)
    extra = f" The {filled} shift(s) already given out stay on the rota." if filled else ""
    return response(200, {"message": f"Open shift cancelled.{extra}"})


# ---------------------------------------------------------------- shift swaps
#
#   request ──► PENDING_COLLEAGUE ──accept──► PENDING_MANAGER ──approve──► APPROVED
#                  │ decline ► DECLINED          │ reject ► REJECTED
#                  └ requester cancels ► CANCELLED (also while waiting for the manager)
#
# GIVE: the requester's shift goes to the colleague.
# SWAP: the two people exchange shifts.
# Approval moves the shift(s) in ONE DynamoDB transaction, with conditions that
# each shift is still approved and not started - so a swap can never half-happen.
#
#   Swap : PK = ORG#<org>#SWAPS  SK = SWAP#<swap_id>

SWAP_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")
SWAP_OPEN = {"PENDING_COLLEAGUE", "PENDING_MANAGER"}


def swap_key(org_id, swap_id):
    return {"PK": f"ORG#{org_id}#SWAPS", "SK": f"SWAP#{swap_id}"}


def shift_ref_json(item):
    start_time, end_time, _ = item_times(item)
    return {"staff_id": item["StaffId"], "date": item["Date"], "shift_id": item["ShiftId"],
            "start_time": start_time, "end_time": end_time, "location_id": item.get("LocationId"),
            "location_name": item.get("LocationName", "")}


def describe_ref(ref):
    day = date_cls.fromisoformat(ref["date"]).strftime("%a %-d %b")
    where = f" at {ref['location_name']}" if ref.get("location_name") else ""
    return f"{day} {ref['start_time']}–{ref['end_time']}{where}"


def get_shift(org_id, ref):
    return table.get_item(Key=shift_key(org_id, ref["staff_id"], ref["date"], ref["shift_id"])).get("Item")


def swappable(item, owner_id):
    """The shift must belong to owner_id, be approved and published, and not started."""
    if not item or item["StaffId"] != owner_id:
        return "That shift no longer exists or has changed hands."
    if effective_status(item) != "APPROVED" or item.get("Draft"):
        return "Only approved shifts can be swapped."
    if item.get("ClockInAt"):
        return "That shift has already started."
    if item_window(item)[0] <= datetime.now(timezone.utc):
        return "That shift has already started."
    return None


def swap_problems(org_id, swap):
    """Re-check a swap against the current data. Returns (problem, from_item, to_item)."""
    from_item = get_shift(org_id, swap["FromShift"])
    problem = swappable(from_item, swap["FromStaffId"])
    to_item = None
    if not problem and swap.get("ToShift"):
        to_item = get_shift(org_id, swap["ToShift"])
        problem = swappable(to_item, swap["ToStaffId"])
    if problem:
        return problem, from_item, to_item
    locations = get_locations(org_id)
    profiles = {p["StaffId"]: p for p in org_profiles(org_id)}
    # Each person, after the swap: must work at the location, not be on leave, not double-booked
    moves = [(swap["ToStaffId"], from_item, to_item)]
    if to_item:
        moves.append((swap["FromStaffId"], to_item, from_item))
    for person, shift, giving_up in moves:
        profile = profiles.get(person)
        if not profile or profile.get("IsActive") is False:
            return f"{person} is no longer active.", from_item, to_item
        if shift.get("LocationId") and shift["LocationId"] not in staff_locations(profile):
            return f"{profile.get('FullName')} doesn't work at {shift.get('LocationName')}.", from_item, to_item
        start_at, end_at = item_window(shift, locations)
        other = find_overlapping_shift(org_id, person, start_at, end_at, locations,
                                       exclude_shift_id=giving_up["ShiftId"] if giving_up else None)
        if other:
            return overlap_error(person, other, locations).message, from_item, to_item
        leave = approved_leave_on(org_id, person, shift["Date"])
        if leave:
            return f"{profile.get('FullName')} is on approved leave on {shift['Date']}.", from_item, to_item
    return None, from_item, to_item


def swap_to_json(item, caller):
    return {
        "swap_id": item["SwapId"], "kind": item["Kind"], "status": item["Status"], "note": item.get("Note", ""),
        "from_staff_id": item["FromStaffId"], "from_name": item.get("FromName", ""), "from_shift": item["FromShift"],
        "to_staff_id": item["ToStaffId"], "to_name": item.get("ToName", ""), "to_shift": item.get("ToShift"),
        "reason": item.get("Reason", ""), "created_at": item.get("CreatedAt"),
        "can_approve": item["Status"] == "PENDING_MANAGER" and can_approve_swap(caller, item),
    }


def swap_locations(item):
    """Locations of the shift(s) in a swap (stored with lower-case keys, see shift_ref_json)."""
    return {item["FromShift"].get("location_id")} | ({item["ToShift"].get("location_id")} if item.get("ToShift") else set())


def can_approve_swap(caller, item):
    if caller.staff_id in (item["FromStaffId"], item["ToStaffId"]):
        return False   # never approve a swap you're part of
    if caller.is_admin:
        return True
    locs = swap_locations(item)
    return caller.is_manager and locs <= caller.location_ids


def swap_reviewers(org_id, item):
    locs = swap_locations(item)
    for p in org_profiles(org_id):
        if p.get("IsActive") is False or p["StaffId"] in (item["FromStaffId"], item["ToStaffId"]):
            continue
        if p.get("Role") == "ADMIN" or (p.get("Role") == "MANAGER" and locs <= staff_locations(p)):
            yield p["StaffId"]


def swap_colleagues(caller, body, query):
    """Who the caller could give a shift to / swap with, and their swappable shifts."""
    ref = {"staff_id": caller.staff_id, "date": parse_date(query.get("date")), "shift_id": str(query.get("shift_id") or "").lower()}
    if not SHIFT_ID_RE.match(ref["shift_id"]):
        raise ApiError(400, "shift_id is missing or invalid.")
    item = get_shift(caller.org_id, ref)
    problem = swappable(item, caller.staff_id)
    if problem:
        raise ApiError(400, problem)
    now = datetime.now(timezone.utc)
    result = []
    for p in sorted(org_profiles(caller.org_id), key=lambda p: p.get("FullName", "").lower()):
        if p["StaffId"] == caller.staff_id or p.get("IsActive") is False or item.get("LocationId") not in staff_locations(p):
            continue
        theirs = []
        for s in query_all(KeyConditionExpression=Key("PK").eq(staff_shifts_pk(caller.org_id, p["StaffId"]))
                           & Key("SK").between(f"SHIFT#{now.date().isoformat()}#", "SHIFT#9999#")):
            if not swappable(s, p["StaffId"]) and (not s.get("LocationId") or s["LocationId"] in caller.location_ids):
                theirs.append(shift_ref_json(s))
        result.append({"staff_id": p["StaffId"], "full_name": p.get("FullName", ""),
                       "shifts": sorted(theirs, key=lambda s: (s["date"], s["start_time"]))[:30]})
    return response(200, {"colleagues": result})


def request_swap(caller, body, query):
    kind = str(body.get("kind") or "").strip().upper()
    if kind not in ("GIVE", "SWAP"):
        raise ApiError(400, "kind must be GIVE or SWAP.")
    from_ref = {"staff_id": caller.staff_id, "date": parse_date(body.get("date")), "shift_id": str(body.get("shift_id") or "").lower()}
    if not SHIFT_ID_RE.match(from_ref["shift_id"]):
        raise ApiError(400, "shift_id is missing or invalid.")
    to_staff = clean_staff_id(body.get("to_staff_id"))
    if to_staff == caller.staff_id:
        raise ApiError(400, "Choose a colleague.")
    colleague = get_profile(caller.org_id, to_staff)
    if not colleague:
        raise ApiError(404, f"Staff ID '{to_staff}' not found.")
    swap = {"Kind": kind, "FromStaffId": caller.staff_id, "ToStaffId": to_staff,
            "FromShift": {"staff_id": caller.staff_id, "date": from_ref["date"], "shift_id": from_ref["shift_id"]}}
    if kind == "SWAP":
        to_ref = {"staff_id": to_staff, "date": parse_date(body.get("their_date")), "shift_id": str(body.get("their_shift_id") or "").lower()}
        if not SHIFT_ID_RE.match(to_ref["shift_id"]):
            raise ApiError(400, "Choose which of their shifts you'd take.")
        swap["ToShift"] = to_ref
    problem, from_item, to_item = swap_problems(caller.org_id, swap)
    if problem:
        raise ApiError(409, problem)
    # one open request per shift
    mine = {from_item["ShiftId"]} | ({to_item["ShiftId"]} if to_item else set())
    for other in query_all(KeyConditionExpression=Key("PK").eq(f"ORG#{caller.org_id}#SWAPS")):
        theirs = {other["FromShift"]["shift_id"]} | ({other["ToShift"]["shift_id"]} if other.get("ToShift") else set())
        if other["Status"] in SWAP_OPEN and mine & theirs:
            raise ApiError(409, "There's already a swap request open for one of these shifts.")

    swap_id = uuid.uuid4().hex[:12]
    item = {**swap_key(caller.org_id, swap_id), "Type": "SWAP", "SwapId": swap_id, "OrgId": caller.org_id,
            "Kind": kind, "Status": "PENDING_COLLEAGUE", "Note": parse_reason(body.get("note")),
            "FromStaffId": caller.staff_id, "FromName": caller.full_name, "FromShift": shift_ref_json(from_item),
            "ToStaffId": to_staff, "ToName": colleague.get("FullName", ""),
            "CreatedAt": now_iso(), "Version": 0}
    if to_item:
        item["ToShift"] = shift_ref_json(to_item)
    table.put_item(Item=item)
    what = (f"take your {describe_ref(item['ToShift'])} in exchange for their {describe_ref(item['FromShift'])}"
            if to_item else f"give you their shift {describe_ref(item['FromShift'])}")
    note = f" Note: {item['Note']}" if item["Note"] else ""
    queue_notice(caller.org_id, to_staff, f"Shift swap request from {caller.full_name}",
                 f"{caller.full_name} would like to {what}. Accept or decline it in the app.{note}")
    return response(201, {"message": f"Request sent to {colleague.get('FullName')}.", "swap_id": swap_id})


def list_swaps(caller, body, query):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    items = query_all(KeyConditionExpression=Key("PK").eq(f"ORG#{caller.org_id}#SWAPS"))
    visible = [i for i in items
               if (i["Status"] in SWAP_OPEN or i.get("CreatedAt", "") >= cutoff)
               and (caller.staff_id in (i["FromStaffId"], i["ToStaffId"]) or (caller.is_reviewer and can_approve_swap(caller, i)))]
    visible.sort(key=lambda i: i.get("CreatedAt", ""), reverse=True)
    return response(200, {"swaps": [swap_to_json(i, caller) for i in visible]})


def load_swap(caller, body):
    swap_id = str(body.get("swap_id") or "").strip().lower()
    if not SWAP_ID_RE.match(swap_id):
        raise ApiError(400, "swap_id is missing or invalid.")
    item = table.get_item(Key=swap_key(caller.org_id, swap_id)).get("Item")
    if not item or not (caller.staff_id in (item["FromStaffId"], item["ToStaffId"]) or can_approve_swap(caller, item)):
        raise ApiError(404, "Swap request not found.")
    return item


def set_swap(item, changes):
    changes = {**changes, "Version": item.get("Version", 0) + 1, "UpdatedAt": now_iso()}
    names = {f"#f{i}": k for i, k in enumerate(changes)}
    values = {f":v{i}": v for i, v in enumerate(changes.values())}
    values[":ver"] = item.get("Version", 0)
    try:
        table.update_item(Key={"PK": item["PK"], "SK": item["SK"]},
                          UpdateExpression="SET " + ", ".join(f"#f{i} = :v{i}" for i in range(len(changes))),
                          ConditionExpression="Version = :ver", ExpressionAttributeNames=names, ExpressionAttributeValues=values)
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            raise ApiError(409, "This swap was just changed by someone else. Refresh and try again.")
        raise


def respond_swap(caller, body, query):
    """The colleague accepts or declines."""
    item = load_swap(caller, body)
    if caller.staff_id != item["ToStaffId"]:
        raise ApiError(403, "Only the colleague who was asked can answer this.")
    if item["Status"] != "PENDING_COLLEAGUE":
        raise ApiError(409, f"This request is already {item['Status'].lower().replace('_', ' ')}.")
    decision = str(body.get("decision") or "").strip().upper()
    if decision not in ("ACCEPT", "DECLINE"):
        raise ApiError(400, "decision must be ACCEPT or DECLINE.")
    if decision == "DECLINE":
        set_swap(item, {"Status": "DECLINED", "Reason": parse_reason(body.get("reason")) or "Declined"})
        queue_notice(caller.org_id, item["FromStaffId"], "Shift swap declined",
                     f"{caller.full_name} declined your request about {describe_ref(item['FromShift'])}.")
        return response(200, {"message": "Request declined."})
    problem, _, _ = swap_problems(caller.org_id, item)
    if problem:
        raise ApiError(409, f"This swap can't go ahead: {problem}")
    set_swap(item, {"Status": "PENDING_MANAGER"})
    for reviewer in swap_reviewers(caller.org_id, item):
        queue_notice(caller.org_id, reviewer, "Shift swap waiting for approval",
                     f"{item['FromName']} and {item['ToName']} have agreed a swap ({describe_ref(item['FromShift'])}"
                     + (f" ↔ {describe_ref(item['ToShift'])}" if item.get("ToShift") else ", given away") + "). Approve or reject it in the app.")
    return response(200, {"message": "Accepted. It now needs a manager's approval."})


def moved_shift_ops(item, new_staff, profile, actor_id, swap_id):
    """Transaction steps moving one shift to another person (only if unchanged and not started)."""
    new_item = {**item, **shift_key(item["OrgId"], new_staff, item["Date"], item["ShiftId"]),
                "GSI1SK": f"{item['Date']}#{new_staff}#{item['ShiftId']}", "StaffId": new_staff,
                "FullName": profile.get("FullName", ""), "JobTitle": profile.get("JobTitle", ""),
                "SwapId": swap_id, "UpdatedAt": now_iso(), "UpdatedBy": actor_id}
    new_item.pop("ReassignedFrom", None)
    return [
        {"Put": {"TableName": table.name, "Item": {k: serializer.serialize(v) for k, v in new_item.items()},
                 "ConditionExpression": "attribute_not_exists(PK)"}},
        {"Delete": {"TableName": table.name,
                    "Key": {"PK": serializer.serialize(item["PK"]), "SK": serializer.serialize(item["SK"])},
                    "ConditionExpression": "#s = :st AND attribute_not_exists(ClockInAt)",
                    "ExpressionAttributeNames": {"#s": "Status"},
                    "ExpressionAttributeValues": {":st": serializer.serialize(item["Status"])}}},
    ]


def decide_swap(caller, body, query):
    """A manager/admin approves (shifts change hands) or rejects."""
    require_reviewer(caller)
    item = load_swap(caller, body)
    if not can_approve_swap(caller, item):
        raise ApiError(403, "You can't approve this swap.")
    if item["Status"] != "PENDING_MANAGER":
        raise ApiError(409, f"This swap is {item['Status'].lower().replace('_', ' ')}.")
    decision = str(body.get("decision") or "").strip().upper()
    if decision not in ("APPROVE", "REJECT"):
        raise ApiError(400, "decision must be APPROVE or REJECT.")
    people = (item["FromStaffId"], item["ToStaffId"])
    if decision == "REJECT":
        reason = parse_reason(body.get("reason")) or "Not approved"
        set_swap(item, {"Status": "REJECTED", "Reason": reason, "DecidedBy": caller.staff_id})
        for p in people:
            queue_notice(caller.org_id, p, "Shift swap not approved",
                         f"The swap about {describe_ref(item['FromShift'])} wasn't approved. Reason: {reason}")
        return response(200, {"message": "Swap rejected."})

    problem, from_item, to_item = swap_problems(caller.org_id, item)
    if problem:
        raise ApiError(409, f"This swap can't go ahead any more: {problem} Reject it, or ask them to request again.")
    profiles = {p["StaffId"]: p for p in org_profiles(caller.org_id)}
    ops = moved_shift_ops(from_item, item["ToStaffId"], profiles[item["ToStaffId"]], caller.staff_id, item["SwapId"])
    if to_item:
        ops += moved_shift_ops(to_item, item["FromStaffId"], profiles[item["FromStaffId"]], caller.staff_id, item["SwapId"])
    set_swap(item, {"Status": "APPROVED", "DecidedBy": caller.staff_id})   # claim the decision first
    try:
        ddb_client.transact_write_items(TransactItems=ops)
    except ClientError as e:
        if e.response["Error"]["Code"] != "TransactionCanceledException":
            raise
        fresh = table.get_item(Key={"PK": item["PK"], "SK": item["SK"]}).get("Item")
        set_swap(fresh, {"Status": "PENDING_MANAGER"})   # nothing moved: put it back
        raise ApiError(409, "One of the shifts changed at the same moment. Refresh and try again.")
    queue_notice(caller.org_id, item["ToStaffId"], "Shift swap approved",
                 f"Approved: you now work {describe_ref(item['FromShift'])}"
                 + (f" instead of {describe_ref(item['ToShift'])}." if to_item else "."))
    queue_notice(caller.org_id, item["FromStaffId"], "Shift swap approved",
                 (f"Approved: you now work {describe_ref(item['ToShift'])} instead of {describe_ref(item['FromShift'])}."
                  if to_item else f"Approved: {item['ToName']} now works {describe_ref(item['FromShift'])}. You're off that shift."))
    return response(200, {"message": f"Swap approved: {item['FromName']} and {item['ToName']} have been updated."})


def cancel_swap(caller, body, query):
    item = load_swap(caller, body)
    if caller.staff_id != item["FromStaffId"]:
        raise ApiError(403, "Only the person who asked can cancel the request.")
    if item["Status"] not in SWAP_OPEN:
        raise ApiError(409, f"This request is already {item['Status'].lower().replace('_', ' ')}.")
    set_swap(item, {"Status": "CANCELLED"})
    queue_notice(caller.org_id, item["ToStaffId"], "Shift swap request withdrawn",
                 f"{item['FromName']} withdrew their request about {describe_ref(item['FromShift'])}.")
    return response(200, {"message": "Request cancelled."})


ROUTES = {
    ("GET", "/me"): get_me,
    ("GET", "/locations"): list_locations,
    ("POST", "/locations"): create_location,
    ("POST", "/locations/update"): update_location,
    ("GET", "/volunteers"): list_staff,
    ("POST", "/volunteers"): create_staff,
    ("POST", "/volunteers/update"): update_staff,
    ("POST", "/volunteers/status"): set_staff_status,
    ("POST", "/volunteers/password"): reset_staff_password,
    ("POST", "/volunteers/email"): set_staff_email,
    ("GET", "/shifts"): list_shifts,
    ("POST", "/shifts/log"): log_shift,
    ("POST", "/shifts/repeat"): repeat_shift,
    ("POST", "/shifts/copy-week"): copy_week,
    ("POST", "/shifts/publish"): publish_week,
    ("POST", "/shifts/review"): review_shift,
    ("POST", "/shifts/update"): update_shift,
    ("POST", "/shifts/cancel"): cancel_shift,
    ("POST", "/shifts/clock"): clock_shift,
    ("GET", "/timesheets"): list_timesheets,
    ("POST", "/timesheets/adjust"): adjust_timesheet,
    ("POST", "/timesheets/approve"): approve_timesheet,
    ("GET", "/leave"): list_leave,
    ("POST", "/leave"): request_leave,
    ("POST", "/leave/review"): review_leave,
    ("POST", "/leave/cancel"): cancel_leave,
    ("GET", "/leave/balance"): leave_balance,
    ("GET", "/open-shifts"): list_open_shifts,
    ("POST", "/open-shifts"): post_open_shift,
    ("POST", "/open-shifts/claim"): claim_open_shift,
    ("POST", "/open-shifts/withdraw"): withdraw_claim,
    ("POST", "/open-shifts/decide"): decide_claim,
    ("POST", "/open-shifts/cancel"): cancel_open_shift,
    ("GET", "/swaps"): list_swaps,
    ("GET", "/swaps/colleagues"): swap_colleagues,
    ("POST", "/swaps"): request_swap,
    ("POST", "/swaps/respond"): respond_swap,
    ("POST", "/swaps/decide"): decide_swap,
    ("POST", "/swaps/cancel"): cancel_swap,
    ("GET", "/availability"): get_availability,
    ("GET", "/availability/team"): team_availability,
    ("POST", "/availability/weekly"): set_weekly_availability,
    ("POST", "/availability/date"): set_date_availability,
    ("POST", "/availability/date/delete"): delete_date_availability,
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
        return response(e.status_code, {"error": e.message, **e.extra})
    except Exception as e:  # don't leak internals to the client; details go to CloudWatch
        print(f"Unhandled error on {method} {path}: {e!r}")
        return response(500, {"error": "Something went wrong. Please try again."})
