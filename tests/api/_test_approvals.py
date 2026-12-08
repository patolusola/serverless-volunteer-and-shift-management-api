print("\n--- approval workflow ---")
def log(claims, **body):
    return ev("POST", "/shifts/log", claims, {"shift_type": "MORNING_SHIFT", "hours": 8, **body})
def shifts(claims, **q):
    return ev("GET", "/shifts", claims, query=q or None)[1]["shifts"]
def find(claims, sid):
    return next(x for x in shifts(claims) if x["shift_id"] == sid)

s, b = log(S, date="2026-12-01"); pid = b["shift_id"]
check("staff shift starts PENDING", (s, b["status"]), (201, "PENDING"))
s, b = log(A, staff_id="S001", date="2026-12-02"); aid = b["shift_id"]
check("admin shift starts APPROVED", b["status"], "APPROVED")
check("duplicate active shift -> 409", log(S, date="2026-12-01")[0], 409)
check("different type same day ok", log(S, date="2026-12-01", shift_type="NIGHT_SHIFT")[0], 201)
check("status filter", {x["shift_id"] for x in shifts(A, status="APPROVED")} >= {aid} and pid not in {x["shift_id"] for x in shifts(A, status="APPROVED")}, True)
check("bad status filter -> 400", ev("GET", "/shifts", A, query={"status": "NOPE"})[0], 400)
check("legacy statuses show as APPROVED", {x["status"] for x in shifts(A)} <= {"PENDING", "APPROVED"}, True)

ref = {"staff_id": "S001", "date": "2026-12-01", "shift_id": pid}
check("staff cannot review", ev("POST", "/shifts/review", S, {**ref, "decision": "APPROVE"})[0], 403)
check("bad decision -> 400", ev("POST", "/shifts/review", A, {**ref, "decision": "MAYBE"})[0], 400)
check("wrong date -> 404", ev("POST", "/shifts/review", A, {**ref, "date": "2026-12-09", "decision": "APPROVE"})[0], 404)
check("bad shift id -> 400", ev("POST", "/shifts/review", A, {**ref, "shift_id": "../x", "decision": "APPROVE"})[0], 400)

# staff edits own pending shift: hours, then move date (transaction)
check("staff edits pending hours", ev("POST", "/shifts/update", S, {**ref, "hours": 6})[0], 200)
check("hours saved", find(A, pid)["hours"], 6)
check("no-op edit -> 400", ev("POST", "/shifts/update", S, {**ref, "hours": 6})[0], 400)
s, b = ev("POST", "/shifts/update", S, {**ref, "new_date": "2026-12-03"})
check("staff moves pending shift to new date", s, 200)
moved = find(A, pid)
check("moved shift: new date, still pending, one copy", (moved["date"], moved["status"], sum(x["shift_id"] == pid for x in shifts(A))), ("2026-12-03", "PENDING", 1))
check("old key gone", ("ORG#demo#STAFF#S001", f"SHIFT#2026-12-01#{pid}") in T.items, False)
ref = {**ref, "date": "2026-12-03"}
check("move onto clashing shift -> 409", ev("POST", "/shifts/update", S, {**ref, "new_date": "2026-12-02"})[0], 409)

# admin approves; then staff can't edit/cancel it
s, b = ev("POST", "/shifts/review", A, {**ref, "decision": "APPROVE"})
check("admin approves", (s, find(A, pid)["status"], find(A, pid)["reviewed_by"]), (200, "APPROVED", "ADMIN"))
check("approve twice -> 409", ev("POST", "/shifts/review", A, {**ref, "decision": "APPROVE"})[0], 409)
check("staff can't edit approved", ev("POST", "/shifts/update", S, {**ref, "hours": 5})[0], 403)
check("staff can't cancel approved", ev("POST", "/shifts/cancel", S, ref)[0], 403)
check("admin edits approved, stays approved", (ev("POST", "/shifts/update", A, {**ref, "shift_type": "AFTERNOON_SHIFT"})[0], find(A, pid)["status"]), (200, "APPROVED"))

# reject with reason; staff sees reason
s, b = log(S, date="2026-12-05"); rid = b["shift_id"]
rref = {"staff_id": "S001", "date": "2026-12-05", "shift_id": rid}
check("admin rejects with reason", ev("POST", "/shifts/review", A, {**rref, "decision": "REJECT", "reason": "Fully staffed"})[0], 200)
mine = find(S, rid)
check("staff sees rejection + reason", (mine["status"], mine["reason"]), ("REJECTED", "Fully staffed"))
check("can't edit rejected", ev("POST", "/shifts/update", A, {**rref, "hours": 4})[0], 409)
check("rejected doesn't block re-submitting", log(S, date="2026-12-05")[0], 201)

# cancel
s, b = log(S, date="2026-12-06"); cid = b["shift_id"]
cref = {"staff_id": "S001", "date": "2026-12-06", "shift_id": cid}
check("staff cancels own pending", ev("POST", "/shifts/cancel", S, cref)[0], 200)
check("cancel twice -> 409", ev("POST", "/shifts/cancel", A, cref)[0], 409)
check("admin cancels approved", ev("POST", "/shifts/cancel", A, {"staff_id": "S001", "date": "2026-12-02", "shift_id": aid, "reason": "Closed"})[0], 200)
check("cancel reason shown", find(S, aid)["reason"], "Closed")

# staff can't reach another staff member's shift (even with their IDs)
ev("POST", "/volunteers", A, {"email": "test@example.com", "staff_id": "S002", "full_name": "Bola", "password": "Password123"})
S2 = {"cognito:username": "S002", "custom:org_id": "demo", "cognito:groups": "[STAFF]"}
s, b = log(S2, date="2026-12-07"); oid = b["shift_id"]
oref = {"staff_id": "S002", "date": "2026-12-07", "shift_id": oid}
check("staff can't cancel colleague's shift", ev("POST", "/shifts/cancel", S, oref)[0], 404)
check("staff can't edit colleague's shift", ev("POST", "/shifts/update", S, {**oref, "hours": 1})[0], 404)
check("colleague shift untouched", find(A, oid)["status"], "PENDING")
check("other org can't review", ev("POST", "/shifts/review", O, {**oref, "decision": "APPROVE"})[0], 404)

# race: status changed between read and write -> 409
orig_get = T.get_item
def stale_get(Key):
    r = orig_get(Key)
    if Key["SK"].endswith(oid) and "Item" in r:
        T.items[(Key["PK"], Key["SK"])]["Status"] = "CANCELLED"   # someone else cancels meanwhile
    return r
T.get_item = stale_get
check("concurrent change -> 409", ev("POST", "/shifts/review", A, {**oref, "decision": "APPROVE"})[0], 409)
T.get_item = orig_get
check("losing write didn't overwrite", find(A, oid)["status"], "CANCELLED")
