print("\n--- availability (org: av) ---")
import datetime as _dta
T.put_item({"PK": "ORG#av", "SK": "STAFF#VADMIN", "StaffId": "VADMIN", "OrgId": "av", "FullName": "Av Admin", "Role": "ADMIN", "IsActive": True})
VA = {"cognito:username": "VADMIN", "custom:org_id": "av"}
def avc(sid): return {"cognito:username": sid, "custom:org_id": "av"}
VX = ev("POST", "/locations", VA, {"name": "Site X"})[1]["location_id"]
VY = ev("POST", "/locations", VA, {"name": "Site Y"})[1]["location_id"]
for sid, role, locs in [("VM", "MANAGER", [VX]), ("V1", "STAFF", [VX]), ("V2", "STAFF", [VY])]:
    ev("POST", "/volunteers", VA, {"staff_id": sid, "full_name": sid + " Name", "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": locs})
VM, V1 = avc("VM"), avc("V1")

# weekly pattern
check("bad weekday key -> 400", ev("POST", "/availability/weekly", V1, {"days": {"7": {"status": "UNAVAILABLE"}}})[0], 400)
check("bad status -> 400", ev("POST", "/availability/weekly", V1, {"days": {"6": {"status": "MAYBE"}}})[0], 400)
check("partial needs from < to -> 400", ev("POST", "/availability/weekly", V1, {"days": {"5": {"status": "PARTIAL", "from": "14:00", "to": "09:00"}}})[0], 400)
s, b = ev("POST", "/availability/weekly", V1, {"days": {"6": {"status": "UNAVAILABLE", "note": "Church"}, "5": {"status": "PARTIAL", "from": "09:00", "to": "14:00"}}})
check("save weekly pattern", s, 200)
w = ev("GET", "/availability", V1)[1]["weekly"]
check("pattern read back; unset days = available", (w["6"], w["5"], w["0"]), ({"status": "UNAVAILABLE", "note": "Church"}, {"status": "PARTIAL", "from": "09:00", "to": "14:00"}, {"status": "AVAILABLE"}))

# one-off dates
check("past date -> 400", ev("POST", "/availability/date", V1, {"date": "2020-01-01", "status": "UNAVAILABLE"})[0], 400)
check("one-off unavailable (Mon)", ev("POST", "/availability/date", V1, {"date": "2027-05-03", "status": "UNAVAILABLE", "note": "Exam"})[0], 200)
check("one-off overrides weekly (a Sunday made available)", ev("POST", "/availability/date", V1, {"date": "2027-05-09", "status": "AVAILABLE"})[0], 200)
check("one-off dates listed", [d["date"] for d in ev("GET", "/availability", V1)[1]["dates"]], ["2027-05-03", "2027-05-09"])

# scheduling warnings (managers/admins scheduling someone else)
def log(c, d, st="09:00", en="17:00", **x): return ev("POST", "/shifts/log", c, {"staff_id": "V1", "date": d, "start_time": st, "end_time": en, "location_id": VX, **x})
s, b = log(VM, "2027-05-02")   # Sunday
check("Sunday -> 409 asks to confirm, with the note", (s, b.get("unavailable"), b["error"]), (409, True, "V1 Name is unavailable on Sundays (Church). Schedule anyway?"))
check("schedule anyway", log(VM, "2027-05-02", ignore_availability=True)[0], 201)
s, b = log(VM, "2027-05-03")
check("one-off date -> 409", (s, "unavailable on 2027-05-03 (Exam)" in b["error"]), (409, True))
s, b = log(VM, "2027-05-08", "12:00", "18:00")   # Saturday partial 09-14
check("outside partial window -> 409", (s, "only available 09:00–14:00 on Saturdays" in b["error"]), (409, True))
check("inside partial window -> ok", log(VM, "2027-05-08", "09:30", "13:30")[0], 201)
check("Sunday overridden as available -> ok", log(VM, "2027-05-09")[0], 201)
check("normal weekday -> ok", log(VM, "2027-05-04")[0], 201)
check("staff requesting their own shift isn't warned", ev("POST", "/shifts/log", V1, {"date": "2027-05-16", "start_time": "09:00", "end_time": "12:00", "location_id": VX})[0], 201)

# moving / bulk
sid = log(VA, "2027-05-05")[1]["shift_id"]
s, b = ev("POST", "/shifts/update", VA, {"staff_id": "V1", "date": "2027-05-05", "shift_id": sid, "new_date": "2027-05-23"})
check("moving onto an unavailable day warns", (s, b.get("unavailable")), (409, True))
check("...and works with ignore_availability", ev("POST", "/shifts/update", VA, {"staff_id": "V1", "date": "2027-05-05", "shift_id": sid, "new_date": "2027-05-23", "ignore_availability": True})[0], 200)
s, b = ev("POST", "/shifts/repeat", VM, {"staff_id": "V1", "start_date": "2027-05-24", "weekdays": [5, 6], "weeks": 1, "start_time": "09:00", "end_time": "17:00", "location_id": VX})
check("repeat skips unavailable dates and says why", (len(b["created"]), sorted(x["date"] for x in b["skipped"]), any("Schedule anyway" in x["reason"] for x in b["skipped"])), (0, ["2027-05-29", "2027-05-30"], True))

# visibility
ev("POST", "/availability/weekly", VM, {"staff_id": "V1", "days": {"0": {"status": "UNAVAILABLE"}}})   # staff_id is ignored
check("people can only set their own availability (staff_id ignored)",
      (ev("GET", "/availability", VM)[1]["weekly"]["0"]["status"], ev("GET", "/availability", V1)[1]["weekly"]["0"]["status"]), ("UNAVAILABLE", "AVAILABLE"))
check("manager reads their staff's availability", ev("GET", "/availability", VM, query={"staff_id": "V1"})[1]["weekly"]["6"]["status"], "UNAVAILABLE")
check("manager can't read another site's staff", ev("GET", "/availability", VM, query={"staff_id": "V2"})[0], 404)
check("staff can't read colleagues (falls back to own)", ev("GET", "/availability", V1, query={"staff_id": "V2"})[1]["staff_id"], "V1")
ev("POST", "/availability/weekly", avc("V2"), {"days": {"0": {"status": "UNAVAILABLE"}}})
team = ev("GET", "/availability/team", VM, query={"from": "2027-05-03", "to": "2027-05-09"})[1]["availability"]
check("team view: manager sees their staff (+ self), not other sites; dates in range", (sorted(team), [d["date"] for d in team["V1"]["dates"]]), (["V1", "VM"], ["2027-05-03", "2027-05-09"]))
check("team view: admin sees everyone with availability", sorted(ev("GET", "/availability/team", VA, query={"from": "2027-05-03", "to": "2027-05-09"})[1]["availability"]), ["V1", "V2", "VM"])
check("team view: staff can't", ev("GET", "/availability/team", V1, query={"from": "2027-05-03", "to": "2027-05-09"})[0], 403)
check("team view: range too long -> 400", ev("GET", "/availability/team", VM, query={"from": "2027-05-01", "to": "2027-07-01"})[0], 400)
check("delete a one-off date", (ev("POST", "/availability/date/delete", V1, {"date": "2027-05-03"})[0], [d["date"] for d in ev("GET", "/availability", V1)[1]["dates"]]), (200, ["2027-05-09"]))
