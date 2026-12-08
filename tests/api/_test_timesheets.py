print("\n--- clock in/out & timesheets (org: ts) ---")
import datetime as _dt
class FakeClock(_dt.datetime):
    current = _dt.datetime(2027, 3, 1, 7, 0, tzinfo=_dt.timezone.utc)
    @classmethod
    def now(cls, tz=None): return cls.current
real_datetime = app.datetime
app.datetime = FakeClock
def at(h, m=0, day=1): FakeClock.current = _dt.datetime(2027, 3, day, h, m, tzinfo=_dt.timezone.utc)

T.put_item({"PK": "ORG#ts", "SK": "STAFF#TSADMIN", "StaffId": "TSADMIN", "OrgId": "ts", "FullName": "TS Admin", "Role": "ADMIN", "IsActive": True})
TA = {"cognito:username": "TSADMIN", "custom:org_id": "ts"}
def u(sid): return {"cognito:username": sid, "custom:org_id": "ts"}
LX = ev("POST", "/locations", TA, {"name": "Site X"})[1]["location_id"]
LY = ev("POST", "/locations", TA, {"name": "Site Y"})[1]["location_id"]
for sid, role, locs in [("TM", "MANAGER", [LX]), ("T1", "STAFF", [LX]), ("T2", "STAFF", [LY])]:
    ev("POST", "/volunteers", TA, {"staff_id": sid, "full_name": sid, "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": locs})
TM, T1, T2 = u("TM"), u("T1"), u("T2")
def sched(sid, d, typ="MORNING_SHIFT", hours=8, loc=None):
    return ev("POST", "/shifts/log", TA, {"staff_id": sid, "date": d, "shift_type": typ, "hours": hours, "location_id": loc or LX})[1]["shift_id"]
def sched_times(sid, d, start, end, loc=None):
    return ev("POST", "/shifts/log", TA, {"staff_id": sid, "date": d, "start_time": start, "end_time": end, "location_id": loc or LX})[1]["shift_id"]
s1 = sched_times("T1", "2027-03-01", "07:00", "12:30"); r1 = {"date": "2027-03-01", "shift_id": s1}
s1b = sched_times("T1", "2027-03-01", "12:30", "18:30")
def clock(c, ref, action): return ev("POST", "/shifts/clock", c, {**ref, "action": action})
def ts(c, **q): return ev("GET", "/timesheets", c, query={"from": "2027-03-01", "to": "2027-03-07", **q})
def row(c, sid): return next(r for r in ts(c)[1]["timesheets"] if r["shift_id"] == sid)

# pending shifts can't be clocked
s, b = ev("POST", "/shifts/log", T1, {"date": "2027-03-02", "shift_type": "MORNING_SHIFT", "hours": 8, "location_id": LX}); pend = b["shift_id"]
check("can't clock into pending shift", clock(T1, {"date": "2027-03-02", "shift_id": pend}, "IN")[0], 409)
check("can't clock out before in", clock(T1, r1, "OUT")[0], 409)
check("bad action -> 400", clock(T1, r1, "DANCE")[0], 400)
check("can't clock someone else's shift", clock(T2, {**r1, "staff_id": "T1"}, "IN")[0], 404)
check("manager can't clock in for staff", clock(TM, {**r1, "staff_id": "T1"}, "IN")[0], 404)

at(6, 55)
s, b = clock(T1, r1, "IN"); check("clock in", s, 200)
check("status IN_PROGRESS + time stored", (row(TA, s1)["timesheet_status"], row(TA, s1)["clock_in"]), ("IN_PROGRESS", "2027-03-01T06:55:00+00:00"))
check("double clock-in -> 409", clock(T1, r1, "IN")[0], 409)
s, b = clock(T1, {"date": "2027-03-01", "shift_id": s1b}, "IN")
check("2nd shift (12:30) can't be clocked into at 06:55", (s, b["error"]), (400, "Too early: you can clock in from 12:00 today (30 minutes before the shift starts)."))
check("2nd shift unchanged", "clock_in" in row(TA, s1b) and row(TA, s1b)["clock_in"] is None, True)
check("profile marker set", T.items[("ORG#ts", "STAFF#T1")].get("ActiveShift"), f"2027-03-01#{s1}")
check("started shift can't be edited", ev("POST", "/shifts/update", TA, {"staff_id": "T1", **r1, "hours": 4})[0], 409)
check("started shift can't be cancelled", ev("POST", "/shifts/cancel", TA, {"staff_id": "T1", **r1})[0], 409)

at(10, 0); check("break start", clock(T1, r1, "BREAK_START")[0], 200)
check("double break start -> 409", clock(T1, r1, "BREAK_START")[0], 409)
at(10, 30); s, b = clock(T1, r1, "BREAK_END"); check("break end = 30 min", (s, row(TA, s1)["break_minutes"]), (200, 30))
check("break end again -> 409", clock(T1, r1, "BREAK_END")[0], 409)
at(12, 0); clock(T1, r1, "BREAK_START")
at(12, 10); check("can't clock into 2nd shift while still clocked in to 1st", clock(T1, {"date": "2027-03-01", "shift_id": s1b}, "IN")[0], 409)
at(12, 15); s, b = clock(T1, r1, "OUT")   # clocking out while on a break ends it
r = row(TA, s1)
check("clock out on break: 45 min breaks, 4.58h worked", (s, r["break_minutes"], r["worked_hours"], r["timesheet_status"], r["on_break_since"]), (200, 45, 4.58, "SUBMITTED", None))
check("profile marker cleared", "ActiveShift" in T.items[("ORG#ts", "STAFF#T1")], False)
check("can clock out only once", clock(T1, r1, "OUT")[0], 409)
check("now can clock into 2nd shift", clock(T1, {"date": "2027-03-01", "shift_id": s1b}, "IN")[0], 200)

# date window
s_far = sched("T2", "2027-03-05", loc=LY)
check("can't clock in days early", clock(T2, {"date": "2027-03-05", "shift_id": s_far}, "IN")[0], 400)

# timesheet visibility
check("staff sees own timesheet only", {r["staff_id"] for r in ts(T1)[1]["timesheets"]}, {"T1"})
check("staff can't request others", {r["staff_id"] for r in ts(T1, staff_id="T2")[1]["timesheets"]}, {"T1"})
check("manager sees Site X only", {r["location_name"] for r in ts(TM)[1]["timesheets"]}, {"Site X"})
check("pending shifts excluded", pend in {r["shift_id"] for r in ts(TA)[1]["timesheets"]}, False)
check("admin location filter", {r["location_name"] for r in ts(TA, location_id=LY)[1]["timesheets"]}, {"Site Y"})
check("range outside -> empty", ev("GET", "/timesheets", TA, query={"from": "2027-04-01", "to": "2027-04-07"})[1]["timesheets"], [])
check("bad range -> 400", ev("GET", "/timesheets", TA, query={"from": "2027-03-07", "to": "2027-03-01"})[0], 400)
check("huge range -> 400", ev("GET", "/timesheets", TA, query={"from": "2027-01-01", "to": "2027-12-31"})[0], 400)
check("missing dates -> 400", ev("GET", "/timesheets", TA)[0], 400)

# approval
ref1 = {"staff_id": "T1", **r1}
check("staff can't approve", ev("POST", "/timesheets/approve", T1, ref1)[0], 403)
check("other-site manager can't see it", ev("POST", "/timesheets/approve", u("T2"), ref1)[0], 403)
check("can't approve in-progress", ev("POST", "/timesheets/approve", TA, {"staff_id": "T1", "date": "2027-03-01", "shift_id": s1b})[0], 409)
s, b = ev("POST", "/timesheets/approve", TM, ref1)
check("manager approves", (s, row(TA, s1)["timesheet_status"], row(TA, s1)["timesheet_approved_by"]), (200, "APPROVED", "TM"))
check("approve twice -> 409", ev("POST", "/timesheets/approve", TM, ref1)[0], 409)

# manager's own timesheet
sm = sched("TM", "2027-03-01", "AFTERNOON_SHIFT", 8); refm = {"staff_id": "TM", "date": "2027-03-01", "shift_id": sm}
at(14, 45); clock(TM, refm, "IN"); at(22, 0); clock(TM, refm, "OUT")
check("manager can't approve own timesheet", ev("POST", "/timesheets/approve", TM, refm)[0], 403)
check("manager can't correct own timesheet", ev("POST", "/timesheets/adjust", TM, {**refm, "clock_in": "2027-03-01T13:00:00Z", "note": "fix"})[0], 403)
check("admin approves manager's", ev("POST", "/timesheets/approve", TA, refm)[0], 200)

# corrections
ref1b = {"staff_id": "T1", "date": "2027-03-01", "shift_id": s1b}
check("note required", ev("POST", "/timesheets/adjust", TM, {**ref1b, "clock_in": "2027-03-01T22:00:00Z", "clock_out": "2027-03-02T04:00:00Z"})[0], 400)
check("out before in -> 400", ev("POST", "/timesheets/adjust", TM, {**ref1b, "clock_in": "2027-03-01T22:00:00Z", "clock_out": "2027-03-01T21:00:00Z", "note": "fix"})[0], 400)
check("bad date-time -> 400", ev("POST", "/timesheets/adjust", TM, {**ref1b, "clock_in": "not-a-time", "note": "fix"})[0], 400)
check(">24h -> 400", ev("POST", "/timesheets/adjust", TM, {**ref1b, "clock_in": "2027-03-01T22:00:00Z", "clock_out": "2027-03-02T23:00:00Z", "note": "fix"})[0], 400)
check("break >= shift -> 400", ev("POST", "/timesheets/adjust", TM, {**ref1b, "clock_in": "2027-03-01T22:00:00Z", "clock_out": "2027-03-01T23:00:00Z", "break_minutes": 60, "note": "fix"})[0], 400)
check("fractional break -> 400", ev("POST", "/timesheets/adjust", TM, {**ref1b, "clock_in": "2027-03-01T22:00:00Z", "clock_out": "2027-03-02T04:00:00Z", "break_minutes": 2.5, "note": "fix"})[0], 400)
s, b = ev("POST", "/timesheets/adjust", TM, {**ref1b, "clock_in": "2027-03-01T22:00:00+01:00", "clock_out": "2027-03-02T04:30:00+01:00", "break_minutes": 30, "note": "Forgot to clock out"})
r = row(TA, s1b)
check("forgotten clock-out fixed (tz converted to UTC)", (s, r["clock_in"], r["clock_out"], r["worked_hours"], r["timesheet_status"], r["adjusted_by"], r["adjust_note"]),
      (200, "2027-03-01T21:00:00+00:00", "2027-03-02T03:30:00+00:00", 6, "SUBMITTED", "TM", "Forgot to clock out"))
check("forgotten clock-out releases marker", "ActiveShift" in T.items[("ORG#ts", "STAFF#T1")], False)
s, b = ev("POST", "/timesheets/adjust", TA, {**ref1, "clock_in": "2027-03-01T07:00:00Z", "note": "Started at 7"})
r = row(TA, s1)
check("correcting approved timesheet -> back to SUBMITTED, keeps clock-out", (s, r["timesheet_status"], r["clock_out"], r["timesheet_approved_by"], r["worked_hours"]), (200, "SUBMITTED", "2027-03-01T12:15:00+00:00", None, 4.5))
s_ns = sched("T1", "2027-03-03"); ref_ns = {"staff_id": "T1", "date": "2027-03-03", "shift_id": s_ns}
check("no-show: need both times", ev("POST", "/timesheets/adjust", TA, {**ref_ns, "clock_in": "2027-03-03T07:00:00Z", "note": "paper sheet"})[0], 400)
check("no-show: both times ok", ev("POST", "/timesheets/adjust", TA, {**ref_ns, "clock_in": "2027-03-03T07:00:00Z", "clock_out": "2027-03-03T15:00:00Z", "note": "paper sheet"})[0], 200)
check("clock-in far from shift date -> 400", ev("POST", "/timesheets/adjust", TA, {**ref_ns, "clock_in": "2027-03-09T07:00:00Z", "clock_out": "2027-03-09T15:00:00Z", "note": "x fix"})[0], 400)
check("not-started shows NOT_STARTED", row(TA, s_far)["timesheet_status"], "NOT_STARTED")

# concurrency: someone else clocks out between read and write
s_c = sched("T2", "2027-03-01", loc=LY); refc = {"date": "2027-03-01", "shift_id": s_c}
at(8, 0); clock(T2, refc, "IN")
orig_get = T.get_item
def racing_get(Key):
    r = orig_get(Key)
    if Key["SK"].endswith(s_c) and "Item" in r: T.items[(Key["PK"], Key["SK"])]["ClockOutAt"] = "2027-03-01T09:00:00+00:00"
    return r
T.get_item = racing_get
at(10, 0); check("race on clock-out -> 409", clock(T2, refc, "OUT")[0], 409)
T.get_item = orig_get
check("losing write didn't overwrite", row(TA, s_c)["clock_out"], "2027-03-01T09:00:00+00:00")
app.datetime = real_datetime
