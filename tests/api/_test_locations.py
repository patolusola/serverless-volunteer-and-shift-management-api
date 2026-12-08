print("\n--- locations & managers (org: acme) ---")
T.put_item({"PK": "ORG#acme", "SK": "STAFF#BOSS1", "StaffId": "BOSS1", "OrgId": "acme", "FullName": "Boss", "Role": "ADMIN", "IsActive": True})
C.users["BOSS1"] = {"enabled": True, "groups": ["ADMIN"], "attrs": {}}
AD = {"cognito:username": "BOSS1", "custom:org_id": "acme"}
def who(sid): return {"cognito:username": sid, "custom:org_id": "acme"}
def mk(sid, role="STAFF", locs=None, claims=None):
    return ev("POST", "/volunteers", claims or AD, {"staff_id": sid, "full_name": sid.title(), "email": f"{sid.lower()}@x.com",
                                                    "password": "Password123", "role": role, "location_ids": locs or []})

# locations
s, b = ev("POST", "/locations", AD, {"name": "  Lagos   Island "}); L1 = b["location_id"]
check("create location", s, 201)
check("duplicate name (case-insensitive) -> 409", ev("POST", "/locations", AD, {"name": "lagos island"})[0], 409)
check("empty name -> 400", ev("POST", "/locations", AD, {"name": "  "})[0], 400)
L2 = ev("POST", "/locations", AD, {"name": "Ikeja"})[1]["location_id"]
L3 = ev("POST", "/locations", AD, {"name": "Lekki"})[1]["location_id"]
check("names normalised + sorted", [l["name"] for l in ev("GET", "/locations", AD)[1]["locations"]], ["Ikeja", "Lagos Island", "Lekki"])
check("other org sees none of them", ev("GET", "/locations", O)[1]["locations"], [])
check("other org can't rename", ev("POST", "/locations/update", O, {"location_id": L1, "name": "Hacked"})[0], 404)

# staff with roles + locations
check("create manager w/o location -> 400", mk("MGR1", "MANAGER")[0], 400)
check("create manager for Lagos Island", mk("MGR1", "MANAGER", [L1])[0], 201)
check("manager in MANAGER group", C.users["MGR1"]["groups"], ["MANAGER"])
check("bad location id -> 400", mk("BAD1", "STAFF", ["ffffffffffff"])[0], 400)
check("staff at L1", mk("ST1", "STAFF", [L1])[0], 201)
check("staff at L2", mk("ST2", "STAFF", [L2])[0], 201)
check("float staff at L1+L2", mk("ST3", "STAFF", [L1, L2])[0], 201)
M = who("MGR1"); S1 = who("ST1"); S2 = who("ST2"); S3 = who("ST3")

# manager creating staff
check("manager can't create a manager", mk("X1", "MANAGER", [L1], M)[0], 403)
check("manager can't create an admin", mk("X1", "ADMIN", [L1], M)[0], 403)
check("manager can't add staff to other location", mk("X1", "STAFF", [L2], M)[0], 403)
check("manager must give a location", mk("X1", "STAFF", [], M)[0], 400)
check("manager adds staff to own location", mk("ST4", "STAFF", [L1], M)[0], 201)
check("manager can't create locations", ev("POST", "/locations", M, {"name": "Mine"})[0], 403)
check("manager sees only own locations", [l["name"] for l in ev("GET", "/locations", M)[1]["locations"]], ["Lagos Island"])
s, b = ev("GET", "/me", M)
check("/me: role from profile + locations", (b["role"], [l["name"] for l in b["locations"]]), ("MANAGER", ["Lagos Island"]))

# who the manager can see/manage
seen = sorted(v["staff_id"] for v in ev("GET", "/volunteers", M)[1]["volunteers"])
check("manager roster = self + staff at L1 (incl. float)", seen, ["MGR1", "ST1", "ST3", "ST4"])
check("roster shows location names", next(v for v in ev("GET", "/volunteers", AD)[1]["volunteers"] if v["staff_id"] == "ST3")["location_names"], ["Lagos Island", "Ikeja"] if L1 < L2 else ["Ikeja", "Lagos Island"])
check("manager can't deactivate staff at other site", ev("POST", "/volunteers/status", M, {"staff_id": "ST2", "is_active": False})[0], 404)
check("manager can't deactivate admin", ev("POST", "/volunteers/status", M, {"staff_id": "BOSS1", "is_active": False})[0], 404)
check("manager deactivates own staff", ev("POST", "/volunteers/status", M, {"staff_id": "ST4", "is_active": False})[0], 200)
check("manager resets own staff pw", ev("POST", "/volunteers/password", M, {"staff_id": "ST1", "password": "NewPass1234"})[0], 200)
check("manager can't reset other site pw", ev("POST", "/volunteers/password", M, {"staff_id": "ST2", "password": "NewPass1234"})[0], 404)
check("manager sets own staff email", ev("POST", "/volunteers/email", M, {"staff_id": "ST3", "email": "st3@new.com"})[0], 200)
check("manager sets own email", ev("POST", "/volunteers/email", M, {"staff_id": "MGR1", "email": "mgr@new.com"})[0], 200)
check("staff can't set own email", ev("POST", "/volunteers/email", S1, {"staff_id": "ST1", "email": "me@new.com"})[0], 403)
check("manager can't change roles", ev("POST", "/volunteers/update", M, {"staff_id": "ST1", "role": "MANAGER"})[0], 403)

# shifts with locations
def log(c, **b): return ev("POST", "/shifts/log", c, {"shift_type": "MORNING_SHIFT", "hours": 8, **b})
check("staff must choose location", log(S1, date="2027-01-01")[0], 400)
check("staff can't use unassigned location", log(S1, date="2027-01-01", location_id=L2)[0], 400)
s, b = log(S1, date="2027-01-01", location_id=L1); p1 = b["shift_id"]
check("staff requests at own location -> PENDING", (s, b["status"]), (201, "PENDING"))
s, b = log(S2, date="2027-01-01", location_id=L2); p2 = b["shift_id"]
s, b = log(S3, date="2027-01-01", location_id=L2); p3 = b["shift_id"]
check("float staff can request at 2nd location", s, 201)
check("same person, same day+type at another site -> 409", log(S3, date="2027-01-01", location_id=L1)[0], 409)

mine = {x["shift_id"] for x in ev("GET", "/shifts", M)[1]["shifts"]}
check("manager sees L1 shifts only", (p1 in mine, p2 in mine, p3 in mine), (True, False, False))
check("location name on shift", next(x for x in ev("GET", "/shifts", AD)[1]["shifts"] if x["shift_id"] == p1)["location_name"], "Lagos Island")
check("admin location filter", {x["location_id"] for x in ev("GET", "/shifts", AD, query={"location_id": L2})[1]["shifts"]}, {L2})
check("manager approves L1 shift", ev("POST", "/shifts/review", M, {"staff_id": "ST1", "date": "2027-01-01", "shift_id": p1, "decision": "APPROVE"})[0], 200)
check("manager can't review L2 shift", ev("POST", "/shifts/review", M, {"staff_id": "ST2", "date": "2027-01-01", "shift_id": p2, "decision": "APPROVE"})[0], 404)
check("manager can't cancel L2 shift", ev("POST", "/shifts/cancel", M, {"staff_id": "ST2", "date": "2027-01-01", "shift_id": p2})[0], 404)
check("staff can't review", ev("POST", "/shifts/review", S1, {"staff_id": "ST1", "date": "2027-01-01", "shift_id": p1, "decision": "APPROVE"})[0], 403)

# manager's own shift: pending, can't self-approve, admin can
s, b = log(M, date="2027-01-02", location_id=L1); mp = b["shift_id"]
check("manager's own shift is PENDING", b["status"], "PENDING")
check("manager can't approve own shift", ev("POST", "/shifts/review", M, {"staff_id": "MGR1", "date": "2027-01-02", "shift_id": mp, "decision": "APPROVE"})[0], 403)
check("manager can edit own pending", ev("POST", "/shifts/update", M, {"staff_id": "MGR1", "date": "2027-01-02", "shift_id": mp, "hours": 6})[0], 200)
check("admin approves manager's shift", ev("POST", "/shifts/review", AD, {"staff_id": "MGR1", "date": "2027-01-02", "shift_id": mp, "decision": "APPROVE"})[0], 200)

# manager scheduling others
s, b = log(M, staff_id="ST1", date="2027-01-03", location_id=L1)
check("manager schedules own staff -> APPROVED", (s, b["status"]), (201, "APPROVED"))
check("manager can't schedule at other site", log(M, staff_id="ST3", date="2027-01-03", location_id=L2)[0], 403)
check("manager can't schedule other-site staff", log(M, staff_id="ST2", date="2027-01-03", location_id=L1)[0], 400)
check("manager can't schedule admin", log(M, staff_id="BOSS1", date="2027-01-03", location_id=L1)[0], 404)

# moving a shift between locations
ref = {"staff_id": "ST3", "date": "2027-01-01", "shift_id": p3}
check("manager can't touch L2 shift even if staff is shared", ev("POST", "/shifts/update", M, {**ref, "location_id": L1})[0], 404)
check("staff moves own pending to other assigned site", ev("POST", "/shifts/update", S3, {**ref, "location_id": L1})[0], 200)
check("now visible to L1 manager", p3 in {x["shift_id"] for x in ev("GET", "/shifts", M)[1]["shifts"]}, True)
check("manager can't move it to a site they don't run", ev("POST", "/shifts/update", M, {**ref, "location_id": L2})[0], 403)
check("staff can't move to unassigned site", ev("POST", "/shifts/update", S3, {**ref, "location_id": L3})[0], 400)

# admin edits staff: role + locations, takes effect immediately
check("admin can't change own role", ev("POST", "/volunteers/update", AD, {"staff_id": "BOSS1", "role": "STAFF"})[0], 400)
check("promote ST2 to manager of Ikeja", ev("POST", "/volunteers/update", AD, {"staff_id": "ST2", "role": "MANAGER", "job_title": "Site lead"})[0], 200)
check("Cognito group swapped", C.users["ST2"]["groups"], ["MANAGER"])
check("new manager can approve immediately (no re-login)", ev("POST", "/shifts/review", S2, {"staff_id": "ST3", "date": "2027-01-01", "shift_id": p3, "decision": "APPROVE"})[0], 404)  # p3 moved to L1, not ST2's site
s, b = log(S3, date="2027-01-05", location_id=L2); p5 = b["shift_id"]
check("new manager approves Ikeja shift", ev("POST", "/shifts/review", S2, {"staff_id": "ST3", "date": "2027-01-05", "shift_id": p5, "decision": "APPROVE"})[0], 200)
check("demote MGR1 to staff", ev("POST", "/volunteers/update", AD, {"staff_id": "MGR1", "role": "STAFF"})[0], 200)
check("demoted manager loses access immediately", ev("GET", "/volunteers", M)[0], 403)
check("manager with no locations -> 400", ev("POST", "/volunteers/update", AD, {"staff_id": "ST1", "role": "MANAGER", "location_ids": []})[0], 400)
check("nothing to change -> 400", ev("POST", "/volunteers/update", AD, {"staff_id": "ST1"})[0], 400)
check("reassign ST1 to Lekki", ev("POST", "/volunteers/update", AD, {"staff_id": "ST1", "location_ids": [L3]})[0], 200)
check("ST1 /me shows Lekki", [l["name"] for l in ev("GET", "/me", S1)[1]["locations"]], ["Lekki"])

# deactivating a location
check("deactivate Lekki", ev("POST", "/locations/update", AD, {"location_id": L3, "is_active": False})[0], 200)
check("can't request at inactive location", log(S1, date="2027-01-09", location_id=L3)[0], 400)
check("inactive hidden from staff /me", ev("GET", "/me", S1)[1]["locations"], [])
check("admin still sees it (inactive)", next(l for l in ev("GET", "/locations", AD)[1]["locations"] if l["location_id"] == L3)["is_active"], False)
check("updating ST1 keeps inactive assignment", (ev("POST", "/volunteers/update", AD, {"staff_id": "ST1", "location_ids": [L3, L1]})[0], T.items[("ORG#acme", "STAFF#ST1")]["LocationIds"]), (200, [L3, L1]))
check("but can't newly assign inactive", ev("POST", "/volunteers/update", AD, {"staff_id": "ST3", "location_ids": [L3]})[0], 400)
check("rename location", ev("POST", "/locations/update", AD, {"location_id": L1, "name": "Victoria Island"})[0], 200)
check("shift shows new name", next(x for x in ev("GET", "/shifts", AD)[1]["shifts"] if x["shift_id"] == p1)["location_name"], "Victoria Island")
check("rename to existing name -> 409", ev("POST", "/locations/update", AD, {"location_id": L1, "name": "ikeja"})[0], 409)
