print("\n--- drafts & publishing (org: df) ---")
import datetime as _dtd
T.put_item({"PK": "ORG#df", "SK": "STAFF#DADMIN", "StaffId": "DADMIN", "OrgId": "df", "FullName": "Df Admin", "Role": "ADMIN", "IsActive": True})
DA = {"cognito:username": "DADMIN", "custom:org_id": "df"}
def dfc(sid): return {"cognito:username": sid, "custom:org_id": "df"}
DX = ev("POST", "/locations", DA, {"name": "Site X"})[1]["location_id"]
DY = ev("POST", "/locations", DA, {"name": "Site Y"})[1]["location_id"]
for sid, role, locs in [("DM", "MANAGER", [DX]), ("DM2", "MANAGER", [DY]), ("D1", "STAFF", [DX]), ("D2", "STAFF", [DX])]:
    ev("POST", "/volunteers", DA, {"staff_id": sid, "full_name": sid + " Name", "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": locs})
DM, D1 = dfc("DM"), dfc("D1")
def ids(c, **q): return {x["shift_id"] for x in ev("GET", "/shifts", c, query=q or None)[1]["shifts"]}
def draft_log(c, sid, d, st="09:00", en="17:00", **extra):
    return ev("POST", "/shifts/log", c, {"staff_id": sid, "date": d, "start_time": st, "end_time": en, "location_id": DX, "draft": True, **extra})

s, b = draft_log(DM, "D1", "2027-04-05"); d1 = b["shift_id"]
check("manager adds a draft", (s, b["status"], "won't see it until you publish" in b["message"]), (201, "APPROVED", True))
check("draft flagged in the API", next(x for x in ev("GET", "/shifts", DA)[1]["shifts"] if x["shift_id"] == d1)["draft"], True)
check("staff can't see the draft", d1 in ids(D1), False)
check("the location's manager sees it", d1 in ids(DM), True)
check("another site's manager doesn't", d1 in ids(dfc("DM2")), False)
check("staff can't clock into a draft", ev("POST", "/shifts/clock", D1, {"date": "2027-04-05", "shift_id": d1, "action": "IN"})[0], 404)
check("staff can't cancel a draft", ev("POST", "/shifts/cancel", D1, {"date": "2027-04-05", "shift_id": d1})[0], 404)
check("drafts still block overlapping shifts", ev("POST", "/shifts/log", DA, {"staff_id": "D1", "date": "2027-04-05", "start_time": "12:00", "end_time": "13:00", "location_id": DX})[0], 409)
check("drafts not in timesheets", d1 in {r["shift_id"] for r in ev("GET", "/timesheets", DA, query={"from": "2027-04-05", "to": "2027-04-11"})[1]["timesheets"]}, False)
s, b = ev("POST", "/shifts/log", D1, {"date": "2027-04-06", "start_time": "09:00", "end_time": "12:00", "location_id": DX, "draft": True})
check("staff requests ignore 'draft' (stay pending + visible)", (b["status"], b["shift_id"] in ids(D1)), ("PENDING", True))
s, b = ev("POST", "/shifts/log", DM, {"date": "2027-04-07", "start_time": "09:00", "end_time": "12:00", "location_id": DX, "draft": True})
check("manager's own request isn't a draft either", (b["status"], b["shift_id"] in ids(DM)), ("PENDING", True))

# drafts can be changed freely
check("move a draft to another person", ev("POST", "/shifts/update", DM, {"staff_id": "D1", "date": "2027-04-05", "shift_id": d1, "new_staff_id": "D2"})[0], 200)
check("still a draft after moving", next(x for x in ev("GET", "/shifts", DA)[1]["shifts"] if x["shift_id"] == d1)["draft"], True)
check("new person can't see it either", d1 in ids(dfc("D2")), False)

# bulk drafts
s, b = ev("POST", "/shifts/repeat", DM, {"staff_id": "D1", "start_date": "2027-04-05", "weekdays": [1, 2, 3], "weeks": 1, "start_time": "14:00", "end_time": "20:00", "location_id": DX, "draft": True})
check("repeat as drafts: 3 created, no summary email queued", (len(b["created"]), len([k for k in T.items if k[0] == "ORG#df#STAFF#D1" and k[1].startswith("NOTICE#")])), (3, 0))
ev("POST", "/shifts/log", DA, {"staff_id": "D2", "date": "2027-03-30", "start_time": "07:00", "end_time": "11:00", "location_id": DX})
s, b = ev("POST", "/shifts/copy-week", DM, {"from_week": "2027-03-29", "to_week": "2027-04-05", "location_id": DX, "draft": True})
check("copy week as drafts", (s, ids(DM) >= {c["shift_id"] for c in b["created"]}, any(c["shift_id"] in ids(dfc("D2")) for c in b["created"])), (201, True, False))

# publish
check("staff can't publish", ev("POST", "/shifts/publish", D1, {"week": "2027-04-05"})[0], 403)
check("nothing to publish in an empty week -> 400", ev("POST", "/shifts/publish", DM, {"week": "2027-06-07"})[0], 400)
s, b = ev("POST", "/shifts/publish", DM, {"week": "2027-04-08", "location_id": DX})
check("publish the week (any date in it): 5 shifts, 2 people", (s, b["published"], b["people"]), (200, 5, 2))
check("staff now see their shifts", {x["date"] for x in ev("GET", "/shifts", D1)[1]["shifts"] if x["start_time"] == "14:00"}, {"2027-04-06", "2027-04-07", "2027-04-08"})
check("draft flag gone", any(x["draft"] for x in ev("GET", "/shifts", DA)[1]["shifts"]), False)
n1 = [i for k, i in T.items.items() if k[0] == "ORG#df#STAFF#D1" and k[1].startswith("NOTICE#")]
check("one summary email per person", (len(n1), n1[0]["Subject"]), (1, "You've been scheduled for 3 shifts"))
check("publishing again -> nothing left (400)", ev("POST", "/shifts/publish", DM, {"week": "2027-04-05"})[0], 400)
draft_log(DA, "D1", "2027-04-19")
check("other site's manager can't publish Site X drafts", ev("POST", "/shifts/publish", dfc("DM2"), {"week": "2027-04-19"})[0], 400)
check("leave request message ignores hidden drafts", "shift(s) in this period" in ev("POST", "/leave", D1, {"leave_type": "HOLIDAY", "start_date": "2027-04-19", "end_date": "2027-04-19"})[1]["message"], False)
