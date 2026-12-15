"""Email notifier.

Triggered by the DynamoDB stream of the VolunteerManagement table. Every time
a shift or staff profile is written, this function decides whether anyone
should hear about it and sends the email through Amazon SES.

Because it runs separately from the API, a slow or failing email never slows
down or breaks the app. Records that keep failing end up in an SQS
dead-letter queue instead of being lost.
"""

import html
import os
from datetime import date as date_cls

import boto3
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeDeserializer
from botocore.exceptions import ClientError

dynamodb = boto3.resource("dynamodb")
table = dynamodb.Table(os.environ.get("TABLE_NAME", "VolunteerManagement"))
ses = boto3.client("sesv2")
deserializer = TypeDeserializer()

SENDER_EMAIL = os.environ.get("SENDER_EMAIL", "")
APP_URL = os.environ.get("APP_URL", "")
APP_NAME = "Shift Manager"

# SES errors that retrying won't fix (e.g. an unverified recipient while the
# account is in the SES sandbox). These are logged and skipped.
PERMANENT_SES_ERRORS = {
    "MessageRejected",
    "MailFromDomainNotVerifiedException",
    "AccountSuspendedException",
    "SendingPausedException",
    "BadRequestException",
    "NotFoundException",
}

SHIFT_NAMES = {"MORNING_SHIFT": "Morning", "AFTERNOON_SHIFT": "Afternoon", "NIGHT_SHIFT": "Night"}
LEGACY_STATUS_MAP = {"SCHEDULED": "APPROVED", "IN_PROGRESS": "APPROVED", "COMPLETED": "APPROVED"}


# ---------------------------------------------------------------- helpers
def unmarshal(image):
    return {k: deserializer.deserialize(v) for k, v in (image or {}).items()}


def status_of(item):
    status = item.get("Status", "PENDING")
    return LEGACY_STATUS_MAP.get(status, status)


def describe_shift(item):
    """e.g. 'Morning shift at Ikeja on Tue 1 Dec 2026, 07:00–15:00 (8 hours)'"""
    try:
        day = date_cls.fromisoformat(item.get("Date", "")).strftime("%a %-d %b %Y")
    except ValueError:
        day = item.get("Date", "")
    hours = item.get("Hours", 0)
    hours_text = f"{int(hours)}" if hours == int(hours) else f"{float(hours):g}"
    shift_name = SHIFT_NAMES.get(item.get("ShiftType"), item.get("ShiftType", ""))
    where = f" at {item['LocationName']}" if item.get("LocationName") else ""
    times = f", {item['StartTime']}–{item['EndTime']}" if item.get("StartTime") and item.get("EndTime") else ""
    return f"{shift_name} shift{where} on {day}{times} ({hours_text} hours)"


def details_changed(old, new):
    return any(old.get(f) != new.get(f) for f in ("Date", "StartTime", "EndTime", "Hours", "LocationId"))


# ---------------------------------------------------------------- decisions
# Each notification is (audience, subject, message). audience is "staff"
# (the person the record belongs to) or "reviewers" (active admins, plus the
# active managers of the shift's location, or of any of the person's locations for leave).

def decide(event_name, old, new):
    record_type = new.get("Type")
    notes = []

    if record_type == "STAFF":
        if event_name == "INSERT":
            notes.append(("staff", f"Welcome to {APP_NAME}",
                          f"An account has been created for you. Your Staff ID is {new.get('StaffId')}. "
                          "Your administrator will give you a temporary password; you'll choose your own "
                          "the first time you sign in."))
        return notes

    if record_type == "LEAVE":
        return decide_leave(event_name, old, new)

    if record_type == "NOTICE":
        # A ready-made message from the API (e.g. a summary of many new shifts)
        return [("staff", new.get("Subject", APP_NAME), new.get("Message", ""))] if event_name == "INSERT" else []

    if record_type != "SHIFT":
        return notes

    staff_id = new.get("StaffId")
    shift = describe_shift(new)
    status = status_of(new)

    # Drafts are invisible to staff, so nobody is emailed about them. Publishing
    # sends one summary per person (a NOTICE), so that change is skipped here too.
    if new.get("Draft") or (event_name == "MODIFY" and old.get("Draft")):
        return notes

    # Shifts moved by an approved swap: the swap's own notices tell both people
    if event_name == "INSERT" and new.get("SwapId") and new.get("SwapId") != old.get("SwapId"):
        return notes

    if event_name == "INSERT" and new.get("ReassignedFrom"):
        # A manager moved this shift from someone else to this person
        return [
            ("staff", "You've been scheduled for a shift", f"You've been scheduled for a {shift}."),
            ("previous", "Your shift has been reassigned",
             f"Your {shift} has been given to someone else. You no longer need to work it."),
        ]

    if event_name == "INSERT":
        if not new.get("UpdatedAt"):
            # A brand-new shift
            if status == "PENDING":
                notes.append(("reviewers", f"Shift request from {new.get('FullName')}",
                              f"{new.get('FullName')} ({staff_id}) has requested a {shift}. "
                              "It is waiting for your approval."))
            elif status == "APPROVED" and new.get("CreatedBy") != staff_id and not new.get("Bulk"):
                notes.append(("staff", "You've been scheduled for a shift",
                              f"You've been scheduled for a {shift}."))
        elif new.get("UpdatedBy") != staff_id and status in ("PENDING", "APPROVED"):
            # A shift moved to another date (stored as a new record) by an admin
            notes.append(("staff", "Your shift has been changed",
                          f"An administrator changed your shift. It is now a {shift}."))
        return notes

    if event_name == "MODIFY":
        old_status = status_of(old)
        if old_status != status:
            if status == "APPROVED":
                notes.append(("staff", "Your shift has been approved",
                              f"Good news: your {shift} has been approved."))
            elif status == "REJECTED":
                reason = new.get("RejectionReason") or "No reason given"
                notes.append(("staff", "Your shift request was not approved",
                              f"Your request for a {shift} was not approved. Reason: {reason}"))
            elif status == "CANCELLED" and new.get("CancelledBy") != staff_id and not new.get("CancelledForLeave"):
                reason = new.get("CancelReason") or "No reason given"
                notes.append(("staff", "Your shift has been cancelled",
                              f"Your {shift} has been cancelled. Reason: {reason}"))
        elif details_changed(old, new) and new.get("UpdatedBy") != staff_id and status in ("PENDING", "APPROVED"):
            notes.append(("staff", "Your shift has been changed",
                          f"An administrator changed your shift. It is now a {shift}."))
    return notes


LEAVE_NAMES = {"HOLIDAY": "Holiday", "SICK": "Sick leave", "UNPAID": "Unpaid leave", "OTHER": "Other leave"}


def describe_leave(item):
    """e.g. 'Holiday, Mon 3 May – Fri 7 May 2027 (5 days)'"""
    def fmt(d, with_year=True):
        try:
            return date_cls.fromisoformat(d).strftime("%a %-d %b %Y" if with_year else "%a %-d %b")
        except ValueError:
            return d
    start, end = item.get("StartDate", ""), item.get("EndDate", "")
    when = fmt(start) if start == end else f"{fmt(start, start[:4] != end[:4])} – {fmt(end)}"
    days = item.get("Days", 0)
    days_text = "half a day" if item.get("HalfDay") else f"{int(days) if days == int(days) else float(days):g} day{'s' if days != 1 else ''}"
    return f"{LEAVE_NAMES.get(item.get('LeaveType'), 'Leave')}, {when} ({days_text})"


def decide_leave(event_name, old, new):
    staff_id, leave = new.get("StaffId"), describe_leave(new)
    status = new.get("Status")
    if event_name == "INSERT":
        if status == "PENDING":
            note = f" Note: {new['Note']}" if new.get("Note") else ""
            return [("reviewers", f"Leave request from {new.get('FullName')}",
                     f"{new.get('FullName')} ({staff_id}) has requested {leave}. It is waiting for your approval.{note}")]
        if status == "APPROVED" and new.get("CreatedBy") != staff_id:
            return [("staff", "Leave has been added for you", f"Your manager has added {leave}. It is approved.")]
        return []
    if event_name == "MODIFY" and old.get("Status") != status:
        if status == "APPROVED":
            return [("staff", "Your leave has been approved",
                     f"Good news: your request for {leave} has been approved. Any shifts you had on those days have been cancelled.")]
        if status == "REJECTED":
            return [("staff", "Your leave request was not approved",
                     f"Your request for {leave} was not approved. Reason: {new.get('RejectionReason') or 'No reason given'}")]
        if status == "CANCELLED" and new.get("CancelledBy") != staff_id:
            return [("staff", "Your leave has been cancelled",
                     f"Your {leave} has been cancelled. Reason: {new.get('CancelReason') or 'No reason given'}")]
    return []


# ---------------------------------------------------------------- recipients
def staff_email(org_id, staff_id):
    profile = table.get_item(Key={"PK": f"ORG#{org_id}", "SK": f"STAFF#{staff_id}"}).get("Item")
    if not profile or profile.get("IsActive") is False:
        return []
    return [profile["Email"]] if profile.get("Email") else []


def reviewer_emails(org_id, location_ids, exclude_staff_id):
    """Active admins, plus active managers of this location - but never the
    person who made the request (e.g. a manager requesting their own shift)."""
    emails, kwargs = [], {
        "KeyConditionExpression": Key("PK").eq(f"ORG#{org_id}") & Key("SK").begins_with("STAFF#")
    }
    while True:
        result = table.query(**kwargs)
        for item in result.get("Items", []):
            if item.get("IsActive") is False or not item.get("Email") or item.get("StaffId") == exclude_staff_id:
                continue
            is_admin = item.get("Role") == "ADMIN"
            is_site_manager = item.get("Role") == "MANAGER" and bool(set(location_ids) & set(item.get("LocationIds") or []))
            if is_admin or is_site_manager:
                emails.append(item["Email"])
        if not result.get("LastEvaluatedKey"):
            return emails
        kwargs["ExclusiveStartKey"] = result["LastEvaluatedKey"]


# ---------------------------------------------------------------- sending
def render_html(subject, message):
    # Names and reasons come from users, so everything is escaped.
    link = (f'<p><a href="{html.escape(APP_URL)}" style="background:#FFD700;color:#121212;'
            'padding:10px 18px;border-radius:4px;text-decoration:none;font-weight:600;">'
            f'Open {APP_NAME}</a></p>') if APP_URL else ""
    return (
        '<div style="font-family:Arial,sans-serif;max-width:560px;margin:auto;color:#222;">'
        f'<h2 style="color:#121212;">{html.escape(subject)}</h2>'
        f'<p style="font-size:15px;line-height:1.5;">{html.escape(message).replace(chr(10), "<br>")}</p>'
        f'{link}'
        f'<p style="color:#888;font-size:12px;">You are receiving this because you have an account on {APP_NAME}.</p>'
        '</div>'
    )


def send_email(to_address, subject, message):
    text = message + (f"\n\nOpen {APP_NAME}: {APP_URL}" if APP_URL else "")
    try:
        ses.send_email(
            FromEmailAddress=f"{APP_NAME} <{SENDER_EMAIL}>",
            Destination={"ToAddresses": [to_address]},
            Content={"Simple": {
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": {
                    "Text": {"Data": text, "Charset": "UTF-8"},
                    "Html": {"Data": render_html(subject, message), "Charset": "UTF-8"},
                },
            }},
        )
        print(f"Sent '{subject}' to {to_address}")
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code in PERMANENT_SES_ERRORS:
            # e.g. in the SES sandbox, the recipient address isn't verified yet
            print(f"Skipped '{subject}' to {to_address}: {code} - {e.response['Error'].get('Message', '')}")
            return
        raise  # throttling / temporary errors: let the record be retried


def process_record(record):
    event_name = record["eventName"]
    old = unmarshal(record["dynamodb"].get("OldImage"))
    new = unmarshal(record["dynamodb"].get("NewImage"))
    if not new:
        return

    org_id = new.get("OrgId")
    for audience, subject, message in decide(event_name, old, new):
        if audience == "staff":
            recipients = staff_email(org_id, new.get("StaffId"))
        elif audience == "previous":
            recipients = staff_email(org_id, new.get("ReassignedFrom"))
        else:
            # A shift has one location; a leave request covers all of the person's locations
            location_ids = new.get("LocationIds") or ([new["LocationId"]] if new.get("LocationId") else [])
            recipients = reviewer_emails(org_id, location_ids, new.get("StaffId"))
        for address in sorted(set(recipients)):
            send_email(address, subject, message)


def lambda_handler(event, context):
    # Stream records must be handled in order. If one fails, stop and report
    # it: Lambda retries from that record onward, so the records before it
    # (whose emails already went out) are not sent twice.
    for record in event.get("Records", []):
        try:
            process_record(record)
        except Exception as e:
            sequence_number = record["dynamodb"]["SequenceNumber"]
            print(f"Failed record {sequence_number}: {e!r}")
            return {"batchItemFailures": [{"itemIdentifier": sequence_number}]}
    return {"batchItemFailures": []}
