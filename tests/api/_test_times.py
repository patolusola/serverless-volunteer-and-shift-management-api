print("\n--- start/end times & timezones (org: tz) ---")
import datetime as _dt
from decimal import Decimal as _D
T.put_item({"PK": "ORG#tz", "SK": "STAFF#ZADMIN", "StaffId": "ZADMIN", "OrgId": "tz", "FullName": "Tz Admin", "Role": "ADMIN", "IsActive": True})
ZA = {"cognito:username": "ZADMIN", "custom:org_id": "tz"}
def z(sid): return {"cognito:username": sid, "custom:org_id": "tz"}

# --- timezones on locations
s, b = ev("POST", "/locations", ZA, {"name": "London"}); LON = b["location_id"]
check("new location defaults to Europe/London", ev("GET", "/locations", ZA)[1]["locations"][0]["timezone"], "Europe/London")
s, b = ev("POST", "/locations", ZA, {"name": "Amsterdam", "timezone": "Europe/Amsterdam"}); AMS = b["location_id"]
check("create with timezone", s, 201)
check("bad timezone -> 400", ev("POST", "/locations", ZA, {"name": "Mars", "timezone": "Mars/Olympus"})[0], 400)
check("path-like timezone -> 400", ev("POST", "/locations/update", ZA, {"location_id": LON, "timezone": "../../etc/passwd"})[0], 400)
s, b = ev("POST", "/locations", ZA, {"name": "Sydney"}); SYD = b["location_id"]
check("change timezone", ev("POST", "/locations/update", ZA, {"location_id": SYD, "timezone": "Australia/Sydney"})[0], 200)
ev("POST", "/volunteers", ZA, {"staff_id": "Z1", "full_name": "Zed", "email": "z1@x.com", "password": "Password123", "location_ids": [LON, AMS, SYD]})
ev("POST", "/volunteers", ZA, {"staff_id": "ZM", "full_name": "Zara Mgr", "role": "MANAGER", "email": "zm@x.com", "password": "Password123", "location_ids": [LON]})
Z1 = z("Z1")
check("/me shows timezones", sorted(l["timezone"] for l in ev("GET", "/me", Z1)[1]["locations"]), ["Australia/Sydney", "Europe/Amsterdam", "Europe/London"])

def log(c, **b): return ev("POST", "/shifts/log", c, {"location_id": LON, **b})
def shift(sid_or_id): return next(x for x in ev("GET", "/shifts", ZA)[1]["shifts"] if x["shift_id"] == sid_or_id)

# --- times, hours, types
s, b = log(ZA, staff_id="Z1", date="2027-01-11", start_time="07:00", end_time="15:30"); a1 = b["shift_id"]
x = shift(a1)
check("times stored, hours computed, type derived", (s, x["start_time"], x["end_time"], x["hours"], x["shift_type"]), (201, "07:00", "15:30", 8.5, "MORNING_SHIFT"))
check("UTC start/end (London winter = UTC)", (x["start_at"], x["end_at"]), ("2027-01-11T07:00:00+00:00", "2027-01-11T15:30:00+00:00"))
s, b = log(ZA, staff_id="Z1", date="2027-01-11", start_time="22:00", end_time="06:00"); n1 = b["shift_id"]
x = shift(n1)
check("overnight 22:00-06:00 = 8h, ends next day", (s, x["hours"], x["shift_type"], x["end_at"]), (201, 8, "NIGHT_SHIFT", "2027-01-12T06:00:00+00:00"))
check("start = end -> 400", log(ZA, staff_id="Z1", date="2027-01-12", start_time="09:00", end_time="09:00")[0], 400)
check("bad time -> 400", log(ZA, staff_id="Z1", date="2027-01-12", start_time="25:00", end_time="09:00")[0], 400)
check("bad time format -> 400", log(ZA, staff_id="Z1", date="2027-01-12", start_time="7am", end_time="15:00")[0], 400)
check("start + hours works", (lambda r: (r[0], shift(r[1]["shift_id"])["end_time"]))(log(ZA, staff_id="Z1", date="2027-01-20", start_time="09:15", hours=7.5)), (201, "16:45"))
check("legacy type + hours still works", (lambda r: (shift(r[1]["shift_id"])["start_time"], shift(r[1]["shift_id"])["end_time"]))(log(ZA, staff_id="Z1", date="2027-01-21", shift_type="AFTERNOON_SHIFT", hours=8)), ("15:00", "23:00"))
check("missing times -> 400", log(ZA, staff_id="Z1", date="2027-01-22")[0], 400)

# --- overlaps
s, b = log(ZA, staff_id="Z1", date="2027-01-12", start_time="05:00", end_time="09:00")
check("overlaps the overnight shift from the day before -> 409", (s, "overlaps" in b.get("error", "")), (409, True))
check("starts exactly when overnight ends -> ok", log(ZA, staff_id="Z1", date="2027-01-12", start_time="06:00", end_time="10:00")[0], 201)
check("ends exactly when morning starts -> ok", log(ZA, staff_id="Z1", date="2027-01-11", start_time="03:00", end_time="07:00")[0], 201)
check("inside another shift -> 409", log(ZA, staff_id="Z1", date="2027-01-11", start_time="12:00", end_time="13:00")[0], 409)
s, b = log(ZA, staff_id="Z1", date="2027-01-11", start_time="15:30", end_time="18:00", location_id=AMS)
check("Amsterdam 15:30 = 14:30 UTC overlaps London 07:00-15:30 -> 409 (different site, different timezone)", s, 409)
check("Amsterdam 16:30 local (15:30 UTC) ok", log(ZA, staff_id="Z1", date="2027-01-11", start_time="16:30", end_time="18:00", location_id=AMS)[0], 201)
ev("POST", "/shifts/cancel", ZA, {"staff_id": "Z1", "date": "2027-01-11", "shift_id": a1, "reason": "x"})
check("cancelled shifts don't block", log(ZA, staff_id="Z1", date="2027-01-11", start_time="12:00", end_time="13:00")[0], 201)

# --- clocks change (London: 28 Mar 2027 01:00 -> 02:00; 31 Oct 2027 02:00 -> 01:00)
s, b = log(ZA, staff_id="Z1", date="2027-03-27", start_time="22:00", end_time="06:00")
check("overnight across spring-forward = 7h", shift(b["shift_id"])["hours"], 7)
s, b = log(ZA, staff_id="Z1", date="2027-10-30", start_time="22:00", end_time="06:00")
check("overnight across fall-back = 9h", shift(b["shift_id"])["hours"], 9)
s, b = log(ZA, staff_id="Z1", date="2027-07-01", start_time="09:00", end_time="17:00"); summer = b["shift_id"]
check("summer: 09:00 London = 08:00 UTC", shift(summer)["start_at"], "2027-07-01T08:00:00+00:00")
s, b = log(ZA, staff_id="Z1", date="2027-07-01", start_time="09:00", end_time="17:00", location_id=SYD)
check("Sydney 09:00 = previous evening UTC (no clash with London)", (s, shift(b["shift_id"])["start_at"]), (201, "2027-06-30T23:00:00+00:00"))

# --- editing
ref = {"staff_id": "Z1", "date": "2027-07-01", "shift_id": summer}
check("edit times", (ev("POST", "/shifts/update", ZA, {**ref, "start_time": "10:00", "end_time": "18:00"})[0], shift(summer)["start_time"]), (200, "10:00"))
check("no-op edit -> 400", ev("POST", "/shifts/update", ZA, {**ref, "start_time": "10:00", "end_time": "18:00"})[0], 400)
check("edit only end time", (ev("POST", "/shifts/update", ZA, {**ref, "end_time": "19:00"})[0], shift(summer)["hours"]), (200, 9))
log(ZA, staff_id="Z1", date="2027-07-02", start_time="08:00", end_time="12:00")
s, b = ev("POST", "/shifts/update", ZA, {**ref, "new_date": "2027-07-02", "start_time": "11:00", "end_time": "14:00"})
check("moving onto an overlapping time -> 409", s, 409)
s, b = ev("POST", "/shifts/update", ZA, {**ref, "new_date": "2027-07-02", "start_time": "13:00", "end_time": "19:00"})
check("move date + times", (s, shift(summer)["date"], shift(summer)["start_at"]), (200, "2027-07-02", "2027-07-02T12:00:00+00:00"))
ref["date"] = "2027-07-02"
s, b = ev("POST", "/shifts/update", ZA, {**ref, "location_id": AMS})
check("moving to Amsterdam re-reads 13:00 in Amsterdam time", (s, shift(summer)["timezone"], shift(summer)["start_at"]), (200, "Europe/Amsterdam", "2027-07-02T11:00:00+00:00"))

# --- clock-in window + lateness
class ZClock(_dt.datetime):
    current = _dt.datetime(2027, 1, 1, 12, 0, tzinfo=_dt.timezone.utc)
    @classmethod
    def now(cls, tz=None): return cls.current
real_dt2 = app.datetime; app.datetime = ZClock
def at(y, mo, d, h, mi): ZClock.current = _dt.datetime(y, mo, d, h, mi, tzinfo=_dt.timezone.utc)
s, b = log(ZA, staff_id="Z1", date="2027-02-01", start_time="09:00", end_time="17:00"); w = b["shift_id"]
wref = {"date": "2027-02-01", "shift_id": w}
at(2027, 2, 1, 8, 29); s, b = ev("POST", "/shifts/clock", Z1, {**wref, "action": "IN"})
check("31 min early -> 400 with opening time", (s, b["error"]), (400, "Too early: you can clock in from 08:30 today (30 minutes before the shift starts)."))
at(2027, 1, 31, 20, 0); s, b = ev("POST", "/shifts/clock", Z1, {**wref, "action": "IN"})
check("day before -> message names the day", (s, "08:30 Mon 1 Feb" in b["error"]), (400, True))
at(2027, 2, 1, 9, 12); check("12 min late is allowed", ev("POST", "/shifts/clock", Z1, {**wref, "action": "IN"})[0], 200)
at(2027, 2, 1, 16, 40); ev("POST", "/shifts/clock", Z1, {**wref, "action": "OUT"})
x = shift(w)
check("late 12 min, left 20 min early", (x["late_minutes"], x["left_early_minutes"]), (12, 20))
s, b = log(ZA, staff_id="Z1", date="2027-02-02", start_time="09:00", end_time="17:00")
at(2027, 2, 2, 17, 0); s, b = ev("POST", "/shifts/clock", Z1, {"date": "2027-02-02", "shift_id": b["shift_id"], "action": "IN"})
check("after the shift ended -> 400", (s, "already ended" in b["error"]), (400, True))
s, b = log(ZA, staff_id="Z1", date="2027-02-03", start_time="22:00", end_time="06:00"); nn = b["shift_id"]
at(2027, 2, 4, 1, 0); check("overnight shift: can clock in at 01:00 next day (late)", ev("POST", "/shifts/clock", Z1, {"date": "2027-02-03", "shift_id": nn, "action": "IN"})[0], 200)
at(2027, 2, 4, 6, 0); ev("POST", "/shifts/clock", Z1, {"date": "2027-02-03", "shift_id": nn, "action": "OUT"})
check("on-time clock-out -> 0 min early; 180 min late", (shift(nn)["left_early_minutes"], shift(nn)["late_minutes"]), (0, 180))
s, b = log(ZA, staff_id="Z1", date="2027-02-05", start_time="09:00", end_time="17:00", location_id=AMS); am = b["shift_id"]
at(2027, 2, 5, 7, 45); s, b = ev("POST", "/shifts/clock", Z1, {"date": "2027-02-05", "shift_id": am, "action": "IN"})
check("Amsterdam 09:00 = 08:00 UTC: 07:45 UTC is 15 min early, allowed", s, 200)
app.datetime = real_dt2

# --- corrections in site-local time
ev("POST", "/shifts/clock", Z1, {"date": "2027-02-05", "shift_id": am, "action": "OUT"})
s, b = ev("POST", "/timesheets/adjust", ZA, {"staff_id": "Z1", "date": "2027-02-05", "shift_id": am, "clock_in": "2027-02-05T09:00", "clock_out": "2027-02-05T17:00", "note": "fixed"})
x = shift(am)
check("correction without offset = Amsterdam time", (s, x["clock_in"], x["clock_out"], x["worked_hours"], x["late_minutes"]), (200, "2027-02-05T08:00:00+00:00", "2027-02-05T16:00:00+00:00", 8, 0))

# --- older shifts (no times stored) still work
T.put_item({"PK": "ORG#tz#STAFF#Z1", "SK": "SHIFT#2027-04-01#aaaaaaaaaaaa", "GSI1PK": "ORG#tz#SHIFTS", "GSI1SK": "2027-04-01#Z1#aaaaaaaaaaaa",
            "Type": "SHIFT", "ShiftId": "aaaaaaaaaaaa", "OrgId": "tz", "StaffId": "Z1", "FullName": "Zed", "Date": "2027-04-01",
            "ShiftType": "NIGHT_SHIFT", "Hours": _D("8"), "Status": "COMPLETED", "LocationId": LON})
x = shift("aaaaaaaaaaaa")
check("old night shift gets 23:00-07:00 (summer: 22:00 UTC)", (x["start_time"], x["end_time"], x["start_at"]), ("23:00", "07:00", "2027-04-01T22:00:00+00:00"))
check("old shift blocks overlapping new one", log(ZA, staff_id="Z1", date="2027-04-02", start_time="05:00", end_time="09:00")[0], 409)
