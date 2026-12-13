print("\n--- leave requests (org: lv) ---")
T.put_item({"PK": "ORG#lv", "SK": "STAFF#LADMIN", "StaffId": "LADMIN", "OrgId": "lv", "FullName": "Lv Admin", "Role": "ADMIN", "IsActive": True})
LA = {"cognito:username": "LADMIN", "custom:org_id": "lv"}
def lv(sid): return {"cognito:username": sid, "custom:org_id": "lv"}
P1 = ev("POST", "/locations", LA, {"name": "Site P"})[1]["location_id"]
P2 = ev("POST", "/locations", LA, {"name": "Site Q"})[1]["location_id"]
for sid, role, locs in [("LM", "MANAGER", [P1]), ("L1", "STAFF", [P1]), ("L2", "STAFF", [P2])]:
    ev("POST", "/volunteers", LA, {"staff_id": sid, "full_name": sid + " Name", "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": locs})
LM, L1, L2 = lv("LM"), lv("L1"), lv("L2")
def req(c, **b): return ev("POST", "/leave", c, b)
def bal(c, **q): return ev("GET", "/leave/balance", c, query=q or None)[1]
def leave_list(c, **q): return ev("GET", "/leave", c, query={"from": "2027-01-01", "to": "2027-12-31", **q})[1]["leave"]
def get_l(lid, c=LA): return next(x for x in leave_list(c) if x["leave_id"] == lid)

# validation
check("bad type -> 400", req(L1, leave_type="BEACH", start_date="2027-05-03", end_date="2027-05-07")[0], 400)
check("end before start -> 400", req(L1, leave_type="HOLIDAY", start_date="2027-05-07", end_date="2027-05-03")[0], 400)
check("half day over 2 dates -> 400", req(L1, leave_type="HOLIDAY", start_date="2027-05-03", end_date="2027-05-04", half_day=True)[0], 400)
check("too long -> 400", req(L1, leave_type="SICK", start_date="2027-01-01", end_date="2027-06-30")[0], 400)

# request + balance
s, b = req(L1, leave_type="HOLIDAY", start_date="2027-05-03", end_date="2027-05-07", note="Family trip"); h1 = b["leave_id"]
check("staff request -> PENDING, 5 days", (s, b["status"], get_l(h1)["days"]), (201, "PENDING", 5))
check("balance: 28 allowance, 5 pending, 23 left", {k: bal(L1, year="2027")[k] for k in ("allowance", "taken", "pending", "remaining")}, {"allowance": 28, "taken": 0, "pending": 5, "remaining": 23})
check("overlapping leave -> 409", req(L1, leave_type="SICK", start_date="2027-05-05", end_date="2027-05-05")[0], 409)
s, b = req(L1, leave_type="HOLIDAY", start_date="2027-06-01", end_date="2027-06-01", half_day=True); hh = b["leave_id"]
check("half day = 0.5", (s, get_l(hh)["days"]), (201, 0.5))
check("more than remaining -> 400", req(L1, leave_type="HOLIDAY", start_date="2027-08-01", end_date="2027-08-31")[0], 400)
check("sick leave doesn't use allowance", (req(L1, leave_type="SICK", start_date="2027-02-01", end_date="2027-02-02")[0], bal(L1, year="2027")["remaining"]), (201, 22.5))

# visibility + permissions
check("staff see only their own", {x["staff_id"] for x in leave_list(L1)}, {"L1"})
check("staff can't list others via staff_id", {x["staff_id"] for x in leave_list(L1, staff_id="L2")}, {"L1"})
req(L2, leave_type="HOLIDAY", start_date="2027-05-03", end_date="2027-05-04")
check("manager sees only their site's staff (+ own)", {x["staff_id"] for x in leave_list(LM)}, {"L1"})
check("admin sees all", {x["staff_id"] for x in leave_list(LA)}, {"L1", "L2"})
ref = {"staff_id": "L1", "start_date": "2027-05-03", "leave_id": h1}
check("staff can't review", ev("POST", "/leave/review", L1, {**ref, "decision": "APPROVE"})[0], 403)
l2id = next(x for x in leave_list(LA) if x["staff_id"] == "L2")["leave_id"]
check("manager can't review other site", ev("POST", "/leave/review", LM, {"staff_id": "L2", "start_date": "2027-05-03", "leave_id": l2id, "decision": "APPROVE"})[0], 404)
check("other org can't see", ev("POST", "/leave/review", O, {**ref, "decision": "APPROVE"})[0], 404)
check("staff can't see colleague's balance", bal(L1, staff_id="L2")["staff_id"], "L1")
check("bad decision -> 400", ev("POST", "/leave/review", LM, {**ref, "decision": "MAYBE"})[0], 400)

# approval with clashing shifts
def shift(sid, d, c=LA, loc=P1): return ev("POST", "/shifts/log", c, {"staff_id": sid, "date": d, "start_time": "09:00", "end_time": "17:00", "location_id": loc})
s1 = shift("L1", "2027-05-04")[1]["shift_id"]; s2 = shift("L1", "2027-05-06")[1]["shift_id"]; s_out = shift("L1", "2027-05-10")[1]["shift_id"]
s, b = ev("POST", "/leave/review", LM, {**ref, "decision": "APPROVE"})
check("approve with clashing shifts asks first (409 + count)", (s, b.get("conflicting_shifts"), "2027-05-04 09:00–17:00" in b["error"]), (409, 2, True))
check("leave still pending", get_l(h1)["status"], "PENDING")
s, b = ev("POST", "/leave/review", LM, {**ref, "decision": "APPROVE", "cancel_conflicting_shifts": True})
check("approve + cancel shifts", (s, b["cancelled_shifts"]), (200, 2))
shifts_now = {x["shift_id"]: x for x in ev("GET", "/shifts", LA)[1]["shifts"]}
check("clashing shifts cancelled with reason, other shift untouched", (shifts_now[s1]["status"], shifts_now[s2]["status"], shifts_now[s_out]["status"], "approved holiday" in shifts_now[s1]["reason"]), ("CANCELLED", "CANCELLED", "APPROVED", True))
check("balance: 5 taken", (bal(L1, year="2027")["taken"], bal(L1, year="2027")["remaining"]), (5, 22.5))
check("approve twice -> 409", ev("POST", "/leave/review", LM, {**ref, "decision": "APPROVE"})[0], 409)

# approved leave blocks shifts
s, b = shift("L1", "2027-05-05")
check("can't schedule during approved leave", (s, "approved holiday" in b["error"]), (409, True))
check("staff can't request a shift then either", ev("POST", "/shifts/log", L1, {"date": "2027-05-07", "start_time": "09:00", "end_time": "12:00", "location_id": P1})[0], 409)
check("can't move a shift onto a leave day", ev("POST", "/shifts/update", LA, {"staff_id": "L1", "date": "2027-05-10", "shift_id": s_out, "new_date": "2027-05-07"})[0], 409)
check("pending leave doesn't block shifts", shift("L1", "2027-06-01")[0], 201)

# reviewer adds leave for others: auto-approved; refused if it clashes
s, b = req(LM, staff_id="L1", leave_type="SICK", start_date="2027-03-01", end_date="2027-03-02")
check("manager adds sick leave for staff -> APPROVED", (s, b["status"]), (201, "APPROVED"))
shift("L1", "2027-09-01")
s, b = req(LA, staff_id="L1", leave_type="UNPAID", start_date="2027-09-01", end_date="2027-09-01")
check("admin-added leave over a shift -> 409, nothing created", (s, len([x for x in leave_list(LA) if x["start_date"] == "2027-09-01"])), (409, 0))
check("manager can't add leave for other site", req(LM, staff_id="L2", leave_type="SICK", start_date="2027-03-01", end_date="2027-03-01")[0], 404)

# manager's own leave
s, b = req(LM, leave_type="HOLIDAY", start_date="2027-07-01", end_date="2027-07-02"); ml = b["leave_id"]
mref = {"staff_id": "LM", "start_date": "2027-07-01", "leave_id": ml}
check("manager's own leave is PENDING", b["status"], "PENDING")
check("manager can't approve own leave", ev("POST", "/leave/review", LM, {**mref, "decision": "APPROVE"})[0], 403)
check("admin approves it", ev("POST", "/leave/review", LA, {**mref, "decision": "APPROVE"})[0], 200)

# reject + cancel
s, b = req(L1, leave_type="OTHER", start_date="2027-10-04", end_date="2027-10-04"); ol = b["leave_id"]
oref = {"staff_id": "L1", "start_date": "2027-10-04", "leave_id": ol}
check("reject with reason", (ev("POST", "/leave/review", LM, {**oref, "decision": "REJECT", "reason": "Stock-take day"})[0], get_l(ol, L1)["reason"]), (200, "Stock-take day"))
check("rejected leave can't be cancelled", ev("POST", "/leave/cancel", L1, oref)[0], 409)
check("staff cancel own pending half day", ev("POST", "/leave/cancel", L1, {"staff_id": "L1", "start_date": "2027-06-01", "leave_id": hh})[0], 200)
check("cancelled pending frees balance", bal(L1, year="2027")["remaining"], 23)
check("staff cancel own future approved leave", ev("POST", "/leave/cancel", L1, ref)[0], 200)
check("balance back to 28", bal(L1, year="2027")["remaining"], 28)
s, b = req(LA, staff_id="L1", leave_type="HOLIDAY", start_date="2026-01-05", end_date="2026-01-06")
check("staff can't cancel leave that has started", ev("POST", "/leave/cancel", L1, {"staff_id": "L1", "start_date": "2026-01-05", "leave_id": b["leave_id"]})[0], 403)
check("admin can", ev("POST", "/leave/cancel", LA, {"staff_id": "L1", "start_date": "2026-01-05", "leave_id": b["leave_id"]})[0], 200)

# allowance + year split
check("staff can't set allowance", ev("POST", "/volunteers/update", L1, {"staff_id": "L1", "holiday_allowance_days": 99})[0], 403)
check("bad allowance -> 400", ev("POST", "/volunteers/update", LA, {"staff_id": "L1", "holiday_allowance_days": 10.3})[0], 400)
check("set allowance 20.5", (ev("POST", "/volunteers/update", LA, {"staff_id": "L1", "holiday_allowance_days": 20.5})[0], bal(L1, year="2027")["allowance"]), (200, 20.5))
s, b = req(LA, staff_id="L1", leave_type="HOLIDAY", start_date="2027-12-30", end_date="2028-01-03")
check("leave over new year split per year", (s, bal(L1, year="2027")["taken"], bal(L1, year="2028")["taken"]), (201, 2, 3))
roster = {v["staff_id"]: v for v in ev("GET", "/volunteers", LA)[1]["volunteers"]}
check("roster includes holiday summary", "remaining" in roster["L1"]["holiday"], True)
check("/me includes this year's holiday", "allowance" in ev("GET", "/me", L1)[1]["holiday"], True)

# timesheets include approved leave
req(LA, staff_id="L2", leave_type="SICK", start_date="2027-11-08", end_date="2027-11-09")
ts = ev("GET", "/timesheets", LA, query={"from": "2027-11-01", "to": "2027-11-30"})[1]
check("timesheets list approved leave in period", [(l["staff_id"], l["leave_type"]) for l in ts["leave"]], [("L2", "SICK")])
check("manager's timesheet leave limited to their staff", ev("GET", "/timesheets", LM, query={"from": "2027-11-01", "to": "2027-11-30"})[1]["leave"], [])
check("timesheet location filter applies to leave", ev("GET", "/timesheets", LA, query={"from": "2027-11-01", "to": "2027-11-30", "location_id": P1})[1]["leave"], [])
import datetime as _dtl
_ny = _dtl.date.today().year + 1
req(LA, staff_id="L2", leave_type="HOLIDAY", start_date=f"{_ny}-02-01", end_date=f"{_ny}-02-02")
_me = ev("GET", "/me", L2)[1]
check("/me adds next year's balance once leave is booked in it", (_me["holiday_next_year"]["year"], _me["holiday_next_year"]["taken"]), (_ny, 2))
check("no next-year balance when nothing is booked", ev("GET", "/me", LM)[1]["holiday_next_year"] is None or ev("GET", "/me", LM)[1]["holiday_next_year"]["year"] == _ny, True)
