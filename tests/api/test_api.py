"""API tests: the real Lambda code (api/app.py) against in-memory fake AWS services.

Run from anywhere:  python3 tests/api/test_api.py
"""
import json
import os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, "tests", "fake_aws"))   # in-memory stand-ins for DynamoDB, Cognito, SES
sys.path.insert(0, os.path.join(REPO, "api"))
import boto3, app

T = boto3._res.t; C = boto3._cog
fails = 0
def ev(method, path, claims=None, body=None, query=None):
    e = {"requestContext": {"http": {"method": method}}, "rawPath": path,
         "body": json.dumps(body) if body is not None else None, "queryStringParameters": query}
    if claims: e["requestContext"]["authorizer"] = {"jwt": {"claims": claims}}
    r = app.lambda_handler(e, None); return r["statusCode"], json.loads(r["body"])
def check(name, got, want):
    global fails
    ok = got == want; fails += not ok
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  got={got} want={want}"))

# bootstrap admin like create_admin.sh
T.put_item({"PK": "ORG#demo", "SK": "STAFF#ADMIN", "StaffId": "ADMIN", "OrgId": "demo", "FullName": "Pat", "Role": "ADMIN", "IsActive": True})
C.users["ADMIN"] = {"enabled": True, "groups": ["ADMIN"]}
A = {"cognito:username": "admin", "custom:org_id": "demo", "cognito:groups": "[ADMIN]"}

check("no token -> 401", ev("GET", "/me")[0], 401)
check("unknown route -> 404", ev("GET", "/nope", A)[0], 404)
s, b = ev("GET", "/me", A); check("me as admin", (s, b["role"], b["staff_id"]), (200, "ADMIN", "ADMIN"))

s, b = ev("POST", "/volunteers", A, {"email": "test@example.com", "staff_id": "s001", "full_name": "Ada", "job_title": "Nurse", "role": "STAFF", "password": "Password123"})
check("admin creates staff", s, 201)
check("cognito user in STAFF group", C.users["S001"]["groups"], ["STAFF"])
check("duplicate id -> 409", ev("POST", "/volunteers", A, {"email": "test@example.com", "staff_id": "S001", "full_name": "X", "password": "Password123"})[0], 409)
check("weak password -> 400", ev("POST", "/volunteers", A, {"email": "test@example.com", "staff_id": "S002", "full_name": "X", "password": "short"})[0], 400)
check("bad role -> 400", ev("POST", "/volunteers", A, {"email": "test@example.com", "staff_id": "S003", "full_name": "X", "role": "GOD", "password": "Password123"})[0], 400)
check("bad staff id -> 400", ev("POST", "/volunteers", A, {"email": "test@example.com", "staff_id": "a b<", "full_name": "X", "password": "Password123"})[0], 400)

S = {"cognito:username": "S001", "custom:org_id": "demo", "cognito:groups": "[STAFF]"}
check("staff cannot create staff", ev("POST", "/volunteers", S, {"email": "test@example.com", "staff_id": "HACK", "full_name": "X", "role": "ADMIN", "password": "Password123"})[0], 403)
check("staff cannot reset admin pw", ev("POST", "/volunteers/password", S, {"staff_id": "ADMIN", "password": "Password123"})[0], 403)
check("staff cannot list staff", ev("GET", "/volunteers", S)[0], 403)
check("staff cannot deactivate", ev("POST", "/volunteers/status", S, {"staff_id": "ADMIN", "is_active": False})[0], 403)
check("no groups claim = staff", ev("GET", "/volunteers", {"cognito:username": "S001", "custom:org_id": "demo"})[0], 403)

# staff logs shift for someone else -> logged for self
s, b = ev("POST", "/shifts/log", S, {"staff_id": "ADMIN", "date": "2026-11-23", "shift_type": "MORNING_SHIFT", "hours": 8, "status": "COMPLETED"})
check("staff logs shift", s, 201)
for i in range(4):
    ev("POST", "/shifts/log", S, {"date": f"2026-11-2{4+i}", "shift_type": "NIGHT_SHIFT", "hours": 6})
s, b = ev("GET", "/shifts", S, query={"staff_id": "ADMIN"})
check("staff sees only own shifts (5, paginated, no overwrite)", (len(b["shifts"]), {x["staff_id"] for x in b["shifts"]}), (5, {"S001"}))
check("newest first", b["shifts"][0]["date"], "2026-11-27")

for bad, name in [({"date": "23/11/2026", "shift_type": "MORNING_SHIFT", "hours": 8}, "bad date"),
                  ({"date": "2026-11-23", "shift_type": "X", "hours": 8}, "bad shift type"),
                  ({"date": "2026-11-23", "shift_type": "MORNING_SHIFT", "hours": -3}, "negative hours"),
                  ({"date": "2026-11-23", "shift_type": "MORNING_SHIFT", "hours": "NaN"}, "NaN hours"),
                  ({"date": "2026-11-23", "shift_type": "MORNING_SHIFT", "hours": 30}, "30 hours")]:
    check(name + " -> 400", ev("POST", "/shifts/log", S, bad)[0], 400)
check("non-object body -> 400", ev("POST", "/shifts/log", S, [1, 2])[0], 400)

s, b = ev("POST", "/shifts/log", A, {"staff_id": "s001", "date": "2026-11-28", "shift_type": "AFTERNOON_SHIFT", "hours": 7.5})
check("admin logs for staff", s, 201)
s, b = ev("GET", "/shifts", A); check("admin sees all org shifts", len(b["shifts"]), 6)
check("hours decimal serialised", b["shifts"][0]["hours"], 7.5)
s, b = ev("GET", "/volunteers", A); check("admin lists staff", sorted(v["staff_id"] for v in b["volunteers"]), ["ADMIN", "S001"])

# Other organisation cannot see or touch demo data
T.put_item({"PK": "ORG#other", "SK": "STAFF#BOSS", "StaffId": "BOSS", "OrgId": "other", "FullName": "B", "Role": "ADMIN", "IsActive": True})
O = {"cognito:username": "BOSS", "custom:org_id": "other", "cognito:groups": "[ADMIN]"}
check("other org sees no shifts", ev("GET", "/shifts", O)[1]["shifts"], [])
check("other org sees only own staff", [v["staff_id"] for v in ev("GET", "/volunteers", O)[1]["volunteers"]], ["BOSS"])
check("other org cannot deactivate demo staff", ev("POST", "/volunteers/status", O, {"staff_id": "S001", "is_active": False})[0], 404)
check("other org cannot reset demo pw", ev("POST", "/volunteers/password", O, {"staff_id": "S001", "password": "Password123"})[0], 404)
check("other org cannot log demo shift", ev("POST", "/shifts/log", O, {"staff_id": "S001", "date": "2026-11-23", "shift_type": "MORNING_SHIFT", "hours": 8})[0], 404)
check("no phantom profile created", ("ORG#other", "STAFF#S001") in T.items, False)

check("admin can't deactivate self", ev("POST", "/volunteers/status", A, {"staff_id": "ADMIN", "is_active": False})[0], 400)
check("is_active must be bool", ev("POST", "/volunteers/status", A, {"staff_id": "S001", "is_active": "false"})[0], 400)
check("deactivate staff", ev("POST", "/volunteers/status", A, {"staff_id": "S001", "is_active": False})[0], 200)
check("cognito disabled + signed out", (C.users["S001"]["enabled"], ("signout", "S001") in C.calls), (False, True))
check("deactivated staff's live token rejected", ev("GET", "/me", S)[0], 403)
check("can't log shift for deactivated staff", ev("POST", "/shifts/log", A, {"staff_id": "S001", "date": "2026-11-23", "shift_type": "MORNING_SHIFT", "hours": 8})[0], 400)
check("history kept after deactivation", len(ev("GET", "/shifts", A, query={"staff_id": "S001"})[1]["shifts"]), 6)
check("reactivate", (ev("POST", "/volunteers/status", A, {"staff_id": "S001", "is_active": True})[0], C.users["S001"]["enabled"]), (200, True))
check("admin reset pw", ev("POST", "/volunteers/password", A, {"staff_id": "S001", "password": "NewPass1234"})[0], 200)

# rollback: profile write fails -> cognito user removed
orig = T.put_item
def boom(*a, **k): raise RuntimeError("dynamo down")
T.put_item = boom
s, b = ev("POST", "/volunteers", A, {"email": "test@example.com", "staff_id": "S009", "full_name": "Z", "password": "Password123"})
T.put_item = orig
check("failure -> 500 generic msg, cognito rolled back", (s, "dynamo" in b["error"], "S009" in C.users), (500, False, False))
exec(open(os.path.join(HERE, "_test_approvals.py")).read())
exec(open(os.path.join(HERE, "_test_emails_api.py")).read())
exec(open(os.path.join(HERE, "_test_locations.py")).read())
exec(open(os.path.join(HERE, "_test_timesheets.py")).read())
exec(open(os.path.join(HERE, "_test_geofence.py")).read())
exec(open(os.path.join(HERE, "_test_times.py")).read())
exec(open(os.path.join(HERE, "_test_leave.py")).read())
exec(open(os.path.join(HERE, "_test_reassign.py")).read())
exec(open(os.path.join(HERE, "_test_bulk.py")).read())
exec(open(os.path.join(HERE, "_test_drafts.py")).read())
exec(open(os.path.join(HERE, "_test_availability.py")).read())
exec(open(os.path.join(HERE, "_test_open.py")).read())
exec(open(os.path.join(HERE, "_test_swaps.py")).read())
print("\nFAILURES:", fails)
sys.exit(1 if fails else 0)
