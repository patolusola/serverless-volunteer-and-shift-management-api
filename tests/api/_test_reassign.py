print("\n--- reassigning shifts (org: ra) ---")
T.put_item({"PK": "ORG#ra", "SK": "STAFF#RADMIN", "StaffId": "RADMIN", "OrgId": "ra", "FullName": "Ra Admin", "Role": "ADMIN", "IsActive": True})
RA = {"cognito:username": "RADMIN", "custom:org_id": "ra"}
def ra(sid): return {"cognito:username": sid, "custom:org_id": "ra"}
X = ev("POST", "/locations", RA, {"name": "Site X"})[1]["location_id"]
Y = ev("POST", "/locations", RA, {"name": "Site Y"})[1]["location_id"]
for sid, role, locs in [("RM", "MANAGER", [X]), ("R1", "STAFF", [X]), ("R2", "STAFF", [X]), ("R3", "STAFF", [Y]), ("R4", "STAFF", [X])]:
    ev("POST", "/volunteers", RA, {"staff_id": sid, "full_name": sid + " Name", "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": locs})
RM = ra("RM")
def sched(sid, d, st="09:00", en="17:00", c=RA, loc=X):
    return ev("POST", "/shifts/log", c, {"staff_id": sid, "date": d, "start_time": st, "end_time": en, "location_id": loc})[1].get("shift_id")
def move(c, sid, d, shift_id, **b): return ev("POST", "/shifts/update", c, {"staff_id": sid, "date": d, "shift_id": shift_id, **b})
def find(shift_id): return next(x for x in ev("GET", "/shifts", RA)[1]["shifts"] if x["shift_id"] == shift_id)

a = sched("R1", "2027-03-01")
s, b = move(RM, "R1", "2027-03-01", a, new_staff_id="R2")
x = find(a)
check("manager reassigns R1 -> R2", (s, x["staff_id"], x["full_name"], x["status"], x["date"]), (200, "R2", "R2 Name", "APPROVED", "2027-03-01"))
check("old copy gone", ("ORG#ra#STAFF#R1", f"SHIFT#2027-03-01#{a}") in T.items, False)
check("new copy records who it came from", T.items[("ORG#ra#STAFF#R2", f"SHIFT#2027-03-01#{a}")]["ReassignedFrom"], "R1")
s, b = move(RM, "R2", "2027-03-01", a, new_staff_id="R4", new_date="2027-03-02")
x = find(a)
check("move to another person AND day in one go", (s, x["staff_id"], x["date"]), (200, "R4", "2027-03-02"))
s, b = move(RM, "R4", "2027-03-02", a, new_date="2027-03-03")
check("later plain date move clears ReassignedFrom", "ReassignedFrom" in T.items[("ORG#ra#STAFF#R4", f"SHIFT#2027-03-03#{a}")], False)

check("can't give to someone not at that location", move(RA, "R4", "2027-03-03", a, new_staff_id="R3")[0], 400)
check("manager can't give to admin", move(RM, "R4", "2027-03-03", a, new_staff_id="RADMIN")[0], 404)
check("manager can't give to themselves", move(RM, "R4", "2027-03-03", a, new_staff_id="RM")[0], 403)
check("staff can't reassign", move(ra("R4"), "R4", "2027-03-03", a, new_staff_id="R1")[0], 403)
check("unknown person -> 404", move(RA, "R4", "2027-03-03", a, new_staff_id="NOBODY")[0], 404)
sched("R1", "2027-03-03", "12:00", "20:00")
check("target already busy -> 409", move(RA, "R4", "2027-03-03", a, new_staff_id="R1")[0], 409)
ev("POST", "/leave", RA, {"staff_id": "R2", "leave_type": "HOLIDAY", "start_date": "2027-03-03", "end_date": "2027-03-03"})
check("target on leave -> 409", move(RA, "R4", "2027-03-03", a, new_staff_id="R2")[0], 409)
s, b = ev("POST", "/shifts/log", ra("R1"), {"date": "2027-03-10", "start_time": "09:00", "end_time": "12:00", "location_id": X}); p = b["shift_id"]
check("pending request can't be given to someone else", move(RM, "R1", "2027-03-10", p, new_staff_id="R2")[0], 400)
ev("POST", "/volunteers/status", RA, {"staff_id": "R2", "is_active": False})
check("can't give to deactivated staff", move(RA, "R4", "2027-03-03", a, new_staff_id="R2", new_date="2027-03-04")[0], 400)
check("admin can move across locations with the person", (move(RA, "R4", "2027-03-03", a, new_staff_id="R3", location_id=Y)[0], find(a)["location_id"] == Y), (200, True))
