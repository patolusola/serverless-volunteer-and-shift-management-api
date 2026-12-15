# Drives the real API code, turns each table change into a DynamoDB-stream-style
# record, and feeds it to the real notifier code.
#
# Run from anywhere:  python3 tests/notifier/test_notifier.py
import copy, json
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "tests", "fake_aws"))   # in-memory stand-ins for DynamoDB, Cognito, SES
sys.path.insert(0, os.path.join(REPO, "api")); sys.path.insert(0, os.path.join(REPO, "notifier"))
os.environ["SENDER_EMAIL"] = "pat.sender@gmail.com"; os.environ["APP_URL"] = "https://d123.cloudfront.net/"
import boto3, app, notifier
T, C, SES = boto3._res.t, boto3._cog, boto3._ses
fails = 0; seq = [0]
def check(name, got, want):
    global fails
    ok = got == want; fails += not ok
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))

def stream_records(before, after):
    recs = []
    for k in after:
        if k not in before: recs.append(("INSERT", None, after[k]))
        elif after[k] != before[k]: recs.append(("MODIFY", before[k], after[k]))
    for k in before:
        if k not in after: recs.append(("REMOVE", before[k], None))
    out = []
    for name, old, new in recs:
        seq[0] += 1
        d = {"SequenceNumber": str(seq[0])}
        if old: d["OldImage"] = old
        if new: d["NewImage"] = new
        out.append({"eventName": name, "dynamodb": d})
    return out

def act(claims, method, path, body=None):
    """Call the API, then run the notifier on the resulting stream records. Returns emails sent."""
    before = copy.deepcopy(T.items); SES.sent.clear()
    e = {"requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": claims}}},
         "rawPath": path, "body": json.dumps(body) if body else None, "queryStringParameters": None}
    r = app.lambda_handler(e, None)
    assert r["statusCode"] < 300, r
    res = notifier.lambda_handler({"Records": stream_records(before, T.items)}, None)
    assert res == {"batchItemFailures": []}, res
    return json.loads(r["body"]), list(SES.sent)

def to_subj(sent): return sorted((m["to"], m["subject"]) for m in sent)

T.put_item({"PK": "ORG#demo", "SK": "STAFF#ADMIN", "Type": "STAFF", "StaffId": "ADMIN", "OrgId": "demo", "FullName": "Pat", "Role": "ADMIN", "IsActive": True, "Email": "pat@gmail.com"})
A = {"cognito:username": "ADMIN", "custom:org_id": "demo", "cognito:groups": "[ADMIN]"}
S = {"cognito:username": "S001", "custom:org_id": "demo", "cognito:groups": "[STAFF]"}

b, sent = act(A, "POST", "/volunteers", {"staff_id": "S001", "full_name": "Ada <b>Obi</b>", "email": "pat+ada@gmail.com", "password": "Password123"})
check("welcome email to new staff", to_subj(sent), [("pat+ada@gmail.com", "Welcome to Shift Manager")])
check("welcome mentions staff id, sender name", ("S001" in sent[0]["text"], sent[0]["from"]), (True, "Shift Manager <pat.sender@gmail.com>"))
act(A, "POST", "/volunteers", {"staff_id": "A002", "full_name": "Second Admin", "role": "ADMIN", "email": "pat+admin2@gmail.com", "password": "Password123"})
act(A, "POST", "/volunteers", {"staff_id": "A003", "full_name": "No-mail Admin", "role": "ADMIN", "email": "x@y.com", "password": "Password123"})
T.items[("ORG#demo", "STAFF#A003")]["IsActive"] = False   # deactivated admin gets nothing

b, sent = act(S, "POST", "/shifts/log", {"date": "2026-12-01", "shift_type": "MORNING_SHIFT", "hours": 8})
sid = b["shift_id"]
check("staff request -> all active admins", to_subj(sent), [("pat+admin2@gmail.com", "Shift request from Ada <b>Obi</b>"), ("pat@gmail.com", "Shift request from Ada <b>Obi</b>")])
check("request text describes shift", "Morning shift on Tue 1 Dec 2026, 07:00–15:00 (8 hours)" in sent[0]["text"], True)
check("user text escaped in HTML", ("&lt;b&gt;Obi" in sent[0]["html"], "<b>Obi" in sent[0]["html"]), (True, False))
check("app link included", "https://d123.cloudfront.net/" in sent[0]["html"], True)

ref = {"staff_id": "S001", "date": "2026-12-01", "shift_id": sid}
b, sent = act(S, "POST", "/shifts/update", {**ref, "hours": 6})
check("staff editing own pending -> no email", sent, [])
b, sent = act(A, "POST", "/shifts/review", {**ref, "decision": "APPROVE"})
check("approve -> staff emailed", to_subj(sent), [("pat+ada@gmail.com", "Your shift has been approved")])
check("approved text has hours 6", "(6 hours)" in sent[0]["text"], True)
b, sent = act(A, "POST", "/shifts/update", {**ref, "hours": 7.5})
check("admin edits approved -> staff told of change", (to_subj(sent), "(7.5 hours)" in sent[0]["text"]), ([("pat+ada@gmail.com", "Your shift has been changed")], True))
b, sent = act(A, "POST", "/shifts/update", {**ref, "new_date": "2026-12-04"})
check("admin moves date -> one change email", (to_subj(sent), "Fri 4 Dec 2026" in sent[0]["text"]), ([("pat+ada@gmail.com", "Your shift has been changed")], True))
ref["date"] = "2026-12-04"
b, sent = act(A, "POST", "/shifts/cancel", {**ref, "reason": "Ward closed"})
check("admin cancels -> staff emailed with reason", (to_subj(sent), "Ward closed" in sent[0]["text"]), ([("pat+ada@gmail.com", "Your shift has been cancelled")], True))

b, sent = act(S, "POST", "/shifts/log", {"date": "2026-12-05", "shift_type": "NIGHT_SHIFT", "hours": 10})
b, sent = act(A, "POST", "/shifts/review", {"staff_id": "S001", "date": "2026-12-05", "shift_id": b["shift_id"], "decision": "REJECT", "reason": "Fully staffed"})
check("reject -> staff emailed with reason", (to_subj(sent), "Fully staffed" in sent[0]["text"]), ([("pat+ada@gmail.com", "Your shift request was not approved")], True))

b, sent = act(S, "POST", "/shifts/log", {"date": "2026-12-06", "shift_type": "NIGHT_SHIFT", "hours": 10})
b, sent = act(S, "POST", "/shifts/cancel", {"staff_id": "S001", "date": "2026-12-06", "shift_id": b["shift_id"]})
check("staff cancelling own -> no email", sent, [])

b, sent = act(A, "POST", "/shifts/log", {"staff_id": "S001", "date": "2026-12-07", "shift_type": "AFTERNOON_SHIFT", "hours": 5})
check("admin schedules staff -> staff emailed", to_subj(sent), [("pat+ada@gmail.com", "You've been scheduled for a shift")])
b, sent = act(A, "POST", "/shifts/log", {"staff_id": "ADMIN", "date": "2026-12-07", "shift_type": "AFTERNOON_SHIFT", "hours": 5})
check("admin logging own shift -> no email", sent, [])
b, sent = act(A, "POST", "/volunteers/status", {"staff_id": "S001", "is_active": False})
check("deactivation -> no email", sent, [])
b, sent = act(A, "POST", "/shifts/log", {"staff_id": "A002", "date": "2026-12-08", "shift_type": "MORNING_SHIFT", "hours": 5})
b, sent = act(A, "POST", "/volunteers/email", {"staff_id": "A002", "email": "pat+unverified@gmail.com"})
check("email change -> no email", sent, [])
b, sent = act(A, "POST", "/shifts/log", {"staff_id": "A002", "date": "2026-12-09", "shift_type": "MORNING_SHIFT", "hours": 5})
check("sandbox-unverified recipient skipped, no failure", sent, [])

# a deactivated staff member is not emailed
T.items[("ORG#demo", "STAFF#S001")]["IsActive"] = True
b, _ = act(A, "POST", "/shifts/log", {"staff_id": "S001", "date": "2026-12-10", "shift_type": "MORNING_SHIFT", "hours": 5})
T.items[("ORG#demo", "STAFF#S001")]["IsActive"] = False
before = copy.deepcopy(T.items)
T.items[("ORG#demo#STAFF#S001", f"SHIFT#2026-12-10#{b['shift_id']}")]["Status"] = "CANCELLED"
T.items[("ORG#demo#STAFF#S001", f"SHIFT#2026-12-10#{b['shift_id']}")]["CancelledBy"] = "ADMIN"
SES.sent.clear(); notifier.lambda_handler({"Records": stream_records(before, T.items)}, None)
check("deactivated staff not emailed", SES.sent, [])
T.items[("ORG#demo", "STAFF#S001")]["IsActive"] = True

# temporary SES failure -> stop at that record, report it, earlier records not re-sent
recs = []
for d in ("2026-12-11", "2026-12-12", "2026-12-13"):
    before = copy.deepcopy(T.items)
    app.lambda_handler({"requestContext": {"http": {"method": "POST"}, "authorizer": {"jwt": {"claims": A}}}, "rawPath": "/shifts/log",
                        "body": json.dumps({"staff_id": "S001", "date": d, "shift_type": "MORNING_SHIFT", "hours": 5}), "queryStringParameters": None}, None)
    recs += stream_records(before, T.items)
SES.sent.clear()
orig = SES.send_email; calls = [0]
def flaky(**kw):
    calls[0] += 1
    if calls[0] == 2: SES.fail_next = "TooManyRequestsException"
    return orig(**kw)
SES.send_email = flaky
res = notifier.lambda_handler({"Records": recs}, None)
SES.send_email = orig
check("throttled -> reports 2nd record, stops", (res["batchItemFailures"], len(SES.sent)), ([{"itemIdentifier": recs[1]["dynamodb"]["SequenceNumber"]}], 1))
check("other record types ignored", notifier.decide("INSERT", {}, {"Type": "SOMETHING"}), [])


print("\n--- location-aware reviewers ---")
def mkloc(name): return act(A, "POST", "/locations", {"name": name})[0]["location_id"]
LA, LB = mkloc("Ikeja"), mkloc("Lekki")
act(A, "POST", "/volunteers", {"staff_id": "MA", "full_name": "Mgr A", "role": "MANAGER", "location_ids": [LA], "email": "pat+mgra@gmail.com", "password": "Password123"})
act(A, "POST", "/volunteers", {"staff_id": "MB", "full_name": "Mgr B", "role": "MANAGER", "location_ids": [LB], "email": "pat+mgrb@gmail.com", "password": "Password123"})
act(A, "POST", "/volunteers", {"staff_id": "MA2", "full_name": "Mgr A2", "role": "MANAGER", "location_ids": [LA], "email": "pat+mgra2@gmail.com", "password": "Password123"})
act(A, "POST", "/volunteers", {"staff_id": "SA", "full_name": "Staff A", "location_ids": [LA], "email": "pat+sa@gmail.com", "password": "Password123"})
SA = {"cognito:username": "SA", "custom:org_id": "demo"}; MA = {"cognito:username": "MA", "custom:org_id": "demo"}
b, sent = act(SA, "POST", "/shifts/log", {"date": "2027-02-01", "shift_type": "MORNING_SHIFT", "hours": 8, "location_id": LA})
check("request -> admins + Ikeja managers only (unverified admin2 skipped, Lekki mgr excluded)", sorted(m["to"] for m in sent), ["pat+mgra2@gmail.com", "pat+mgra@gmail.com", "pat@gmail.com"])
check("location in email text", "Morning shift at Ikeja on Mon 1 Feb 2027" in sent[0]["text"], True)
b, sent = act(MA, "POST", "/shifts/log", {"date": "2027-02-02", "shift_type": "MORNING_SHIFT", "hours": 8, "location_id": LA})
check("manager's own request: not emailed to themselves", sorted(m["to"] for m in sent), ["pat+mgra2@gmail.com", "pat@gmail.com"])
b, sent = act(MA, "POST", "/shifts/log", {"staff_id": "SA", "date": "2027-02-03", "shift_type": "MORNING_SHIFT", "hours": 8, "location_id": LA})
check("manager schedules staff -> staff emailed", to_subj(sent), [("pat+sa@gmail.com", "You've been scheduled for a shift")])
print("\n--- timesheet events send no email ---")
import datetime as _d
from zoneinfo import ZoneInfo as _Z
_start = _d.datetime.now(_Z("Europe/London")) - _d.timedelta(minutes=10)   # a shift that started 10 minutes ago
today = _start.date().isoformat()
b, _ = act(MA, "POST", "/shifts/log", {"staff_id": "SA", "date": today, "start_time": _start.strftime("%H:%M"), "hours": 8, "location_id": LA})
ref = {"date": today, "shift_id": b["shift_id"]}
for action in ["IN", "BREAK_START", "BREAK_END", "OUT"]:
    _, sent = act(SA, "POST", "/shifts/clock", {**ref, "action": action})
    check(f"clock {action}: no email", sent, [])
_, sent = act(MA, "POST", "/timesheets/adjust", {"staff_id": "SA", **ref, "clock_in": f"{today}T06:00:00Z", "clock_out": f"{today}T14:00:00Z", "note": "fix times"})
check("correction: no email", sent, [])
_, sent = act(MA, "POST", "/timesheets/approve", {"staff_id": "SA", **ref})
check("timesheet approval: no email", sent, [])
print("\n--- leave emails ---")
b, sent = act(SA, "POST", "/leave", {"leave_type": "HOLIDAY", "start_date": "2027-05-03", "end_date": "2027-05-07", "note": "Family wedding"})
lref = {"staff_id": "SA", "start_date": "2027-05-03", "leave_id": b["leave_id"]}
check("leave request -> admins + managers of her site", sorted(m["to"] for m in sent), ["pat+mgra2@gmail.com", "pat+mgra@gmail.com", "pat@gmail.com"])
check("request text: type, dates, days, note", ("Holiday, Mon 3 May – Fri 7 May 2027 (5 days)" in sent[0]["text"], "Family wedding" in sent[0]["text"]), (True, True))
act(MA, "POST", "/shifts/log", {"staff_id": "SA", "date": "2027-05-04", "start_time": "09:00", "end_time": "17:00", "location_id": LA})
b, sent = act(MA, "POST", "/leave/review", {**lref, "decision": "APPROVE", "cancel_conflicting_shifts": True})
check("approval: one leave email, no separate shift-cancelled email", to_subj(sent), [("pat+sa@gmail.com", "Your leave has been approved")])
b, sent = act(SA, "POST", "/leave", {"leave_type": "SICK", "start_date": "2027-06-01", "end_date": "2027-06-01", "half_day": True})
check("half day described", "Sick leave, Tue 1 Jun 2027 (half a day)" in sent[0]["text"], True)
b, sent = act(MA, "POST", "/leave/review", {"staff_id": "SA", "start_date": "2027-06-01", "leave_id": b["leave_id"], "decision": "REJECT", "reason": "Please book via HR"})
check("rejection with reason", (to_subj(sent), "Please book via HR" in sent[0]["text"]), ([("pat+sa@gmail.com", "Your leave request was not approved")], True))
b, sent = act(MA, "POST", "/leave", {"staff_id": "SA", "leave_type": "UNPAID", "start_date": "2027-12-30", "end_date": "2028-01-02"})
check("manager adds leave -> staff told; dates across years", (to_subj(sent), "Thu 30 Dec 2027 – Sun 2 Jan 2028 (4 days)" in sent[0]["text"]), ([("pat+sa@gmail.com", "Leave has been added for you")], True))
b, sent = act(SA, "POST", "/leave/cancel", lref)
check("staff cancelling own leave -> no email", sent, [])
b2, _ = act(SA, "POST", "/leave", {"leave_type": "OTHER", "start_date": "2027-08-02", "end_date": "2027-08-02"})
b, sent = act(MA, "POST", "/leave/cancel", {"staff_id": "SA", "start_date": "2027-08-02", "leave_id": b2["leave_id"], "reason": "Duplicate"})
check("manager cancels -> staff told", to_subj(sent), [("pat+sa@gmail.com", "Your leave has been cancelled")])
print("\n--- reassignment emails ---")
act(A, "POST", "/volunteers", {"staff_id": "SB", "full_name": "Staff B", "location_ids": [LA], "email": "pat+sb@gmail.com", "password": "Password123"})
b, _ = act(MA, "POST", "/shifts/log", {"staff_id": "SA", "date": "2027-09-01", "start_time": "09:00", "end_time": "17:00", "location_id": LA})
b, sent = act(MA, "POST", "/shifts/update", {"staff_id": "SA", "date": "2027-09-01", "shift_id": b["shift_id"], "new_staff_id": "SB"})
check("reassign: new person scheduled, previous person told", to_subj(sent), [("pat+sa@gmail.com", "Your shift has been reassigned"), ("pat+sb@gmail.com", "You've been scheduled for a shift")])
print("\n--- bulk scheduling: one summary email ---")
b, sent = act(MA, "POST", "/shifts/repeat", {"staff_id": "SB", "start_date": "2027-10-04", "weekdays": [0, 1, 2], "weeks": 2, "start_time": "08:00", "end_time": "16:00", "location_id": LA})
check("6 shifts -> exactly one email to the person", to_subj(sent), [("pat+sb@gmail.com", "You've been scheduled for 6 shifts")])
check("summary lists the shifts, line by line in HTML", ("Mon 4 Oct 2027, 08:00–16:00 at Ikeja" in sent[0]["text"], sent[0]["html"].count("<br>")), (True, 6))
print("\n--- drafts: no emails until published ---")
b, sent = act(MA, "POST", "/shifts/log", {"staff_id": "SB", "date": "2027-11-01", "start_time": "09:00", "end_time": "17:00", "location_id": LA, "draft": True})
check("adding a draft sends nothing", sent, [])
dref = {"staff_id": "SB", "date": "2027-11-01", "shift_id": b["shift_id"]}
_, sent = act(MA, "POST", "/shifts/update", {**dref, "end_time": "15:00"})
check("editing a draft sends nothing", sent, [])
act(MA, "POST", "/shifts/repeat", {"staff_id": "SB", "start_date": "2027-11-02", "weekdays": [1, 2], "weeks": 1, "start_time": "09:00", "end_time": "17:00", "location_id": LA, "draft": True})
_, sent = act(MA, "POST", "/shifts/publish", {"week": "2027-11-01"})
check("publishing: exactly one email listing the week", to_subj(sent), [("pat+sb@gmail.com", "You've been scheduled for 3 shifts")])
_, sent = act(MA, "POST", "/shifts/update", {**dref, "end_time": "16:00"})
check("after publishing, changes email as normal", to_subj(sent), [("pat+sb@gmail.com", "Your shift has been changed")])
print("\n--- open shift emails ---")
b, sent = act(MA, "POST", "/open-shifts", {"location_id": LA, "date": "2027-12-06", "start_time": "09:00", "end_time": "17:00", "slots": 1})
check("posting emails the location's staff", sorted(m["subject"].startswith("Open shift:") for m in sent) == [True] * len(sent) and {m["to"] for m in sent} >= {"pat+sa@gmail.com", "pat+sb@gmail.com"}, True)
oref = {"date": "2027-12-06", "open_id": b["open_id"]}
_, sent = act(SA, "POST", "/open-shifts/claim", oref)
check("a claim emails the managers/admins", {m["subject"] for m in sent}, {"Claim for an open shift from Staff A"})
_, sent = act(MA, "POST", "/open-shifts/decide", {**oref, "staff_id": "SA", "decision": "APPROVE"})
check("approving: the usual 'scheduled' email", to_subj(sent), [("pat+sa@gmail.com", "You've been scheduled for a shift")])
print("\n--- swap emails ---")
x1, _ = act(MA, "POST", "/shifts/log", {"staff_id": "SA", "date": "2027-12-13", "start_time": "09:00", "end_time": "17:00", "location_id": LA})
b, sent = act(SA, "POST", "/swaps", {"kind": "GIVE", "date": "2027-12-13", "shift_id": x1["shift_id"], "to_staff_id": "SB"})
check("request -> colleague emailed", to_subj(sent), [("pat+sb@gmail.com", "Shift swap request from Staff A")])
_, sent = act({"cognito:username": "SB", "custom:org_id": "demo"}, "POST", "/swaps/respond", {"swap_id": b["swap_id"], "decision": "ACCEPT"})
check("accept -> managers/admins emailed", {m["subject"] for m in sent}, {"Shift swap waiting for approval"})
_, sent = act(MA, "POST", "/swaps/decide", {"swap_id": b["swap_id"], "decision": "APPROVE"})
check("approve -> exactly one email each, no extra 'shift changed' emails", to_subj(sent), [("pat+sa@gmail.com", "Shift swap approved"), ("pat+sb@gmail.com", "Shift swap approved")])
_, sent = act(MA, "POST", "/shifts/update", {"staff_id": "SB", "date": "2027-12-13", "shift_id": x1["shift_id"], "new_date": "2027-12-14"})
check("a later move of the swapped shift emails as normal", to_subj(sent), [("pat+sb@gmail.com", "Your shift has been changed")])
print("\nFAILURES:", fails)
sys.exit(1 if fails else 0)
