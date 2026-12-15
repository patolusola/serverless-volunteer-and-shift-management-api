print("\n--- shift swaps (org: sw) ---")
T.put_item({"PK": "ORG#sw", "SK": "STAFF#WADMIN", "StaffId": "WADMIN", "OrgId": "sw", "FullName": "Sw Admin", "Role": "ADMIN", "IsActive": True})
WA = {"cognito:username": "WADMIN", "custom:org_id": "sw"}
def swc(sid): return {"cognito:username": sid, "custom:org_id": "sw"}
WX = ev("POST", "/locations", WA, {"name": "Site X"})[1]["location_id"]
WY = ev("POST", "/locations", WA, {"name": "Site Y"})[1]["location_id"]
for sid, role, locs in [("WM", "MANAGER", [WX]), ("WM2", "MANAGER", [WY]), ("W1", "STAFF", [WX]), ("W2", "STAFF", [WX]), ("W3", "STAFF", [WX]), ("W4", "STAFF", [WY])]:
    ev("POST", "/volunteers", WA, {"staff_id": sid, "full_name": sid + " Name", "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": locs})
WM, W1, W2, W3 = swc("WM"), swc("W1"), swc("W2"), swc("W3")
def sched(sid, d, st="09:00", en="17:00", loc=WX):
    return ev("POST", "/shifts/log", WA, {"staff_id": sid, "date": d, "start_time": st, "end_time": en, "location_id": loc})[1]["shift_id"]
def owner_of(shift_id): return next(x["staff_id"] for x in ev("GET", "/shifts", WA)[1]["shifts"] if x["shift_id"] == shift_id)
def notices(sid): return [i["Subject"] for k, i in sorted(T.items.items()) if k[0] == f"ORG#sw#STAFF#{sid}" and k[1].startswith("NOTICE#")]
def swaps(c): return ev("GET", "/swaps", c)[1]["swaps"]

a1 = sched("W1", "2027-07-05"); b2 = sched("W2", "2027-07-06", "12:00", "20:00")

# colleagues list
s, b = ev("GET", "/swaps/colleagues", W1, query={"date": "2027-07-05", "shift_id": a1})
col = {c["staff_id"]: c for c in b["colleagues"]}
check("colleagues at the location (not other sites, not self)", sorted(col), ["W2", "W3", "WM"])
check("their swappable shifts listed", [s_["shift_id"] for s_ in col["W2"]["shifts"]], [b2])
check("can't look up someone else's shift", ev("GET", "/swaps/colleagues", W2, query={"date": "2027-07-05", "shift_id": a1})[0], 400)

# GIVE
check("bad kind -> 400", ev("POST", "/swaps", W1, {"kind": "SELL", "date": "2027-07-05", "shift_id": a1, "to_staff_id": "W3"})[0], 400)
check("can't give to someone at another site", ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-07-05", "shift_id": a1, "to_staff_id": "W4"})[0], 409)
s, b = ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-07-05", "shift_id": a1, "to_staff_id": "W3", "note": "Dentist"}); g = b["swap_id"]
check("give-away request sent; colleague told", (s, "Shift swap request from W1 Name" in notices("W3")), (201, True))
check("two different give-aways can be open at once", ev("POST", "/swaps", W2, {"kind": "GIVE", "date": "2027-07-06", "shift_id": b2, "to_staff_id": "W3"})[0], 201)
check("one open request per shift", ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-07-05", "shift_id": a1, "to_staff_id": "W2"})[0], 409)
check("requester can't answer their own request", ev("POST", "/swaps/respond", W1, {"swap_id": g, "decision": "ACCEPT"})[0], 403)
check("manager can't approve before the colleague accepts", ev("POST", "/swaps/decide", WM, {"swap_id": g, "decision": "APPROVE"})[0], 409)
s, b = ev("POST", "/swaps/respond", W3, {"swap_id": g, "decision": "ACCEPT"})
check("colleague accepts -> waits for manager; manager + admin told", (s, next(x for x in swaps(W1) if x["swap_id"] == g)["status"], "Shift swap waiting for approval" in notices("WM"), "Shift swap waiting for approval" in notices("WADMIN")), (200, "PENDING_MANAGER", True, True))
check("other site's manager can't see or approve it", (swaps(swc("WM2")), ev("POST", "/swaps/decide", swc("WM2"), {"swap_id": g, "decision": "APPROVE"})[0]), ([], 404))
check("staff can't approve", ev("POST", "/swaps/decide", W2, {"swap_id": g, "decision": "APPROVE"})[0], 403)
check("manager sees can_approve", next(x for x in swaps(WM) if x["swap_id"] == g)["can_approve"], True)
s, b = ev("POST", "/swaps/decide", WM, {"swap_id": g, "decision": "APPROVE"})
check("approve: the shift now belongs to W3", (s, owner_of(a1)), (200, "W3"))
check("both told", ("Shift swap approved" in notices("W1"), "Shift swap approved" in notices("W3")), (True, True))
check("approve twice -> 409", ev("POST", "/swaps/decide", WM, {"swap_id": g, "decision": "APPROVE"})[0], 409)

# SWAP two shifts
c1 = sched("W1", "2027-07-12", "07:00", "15:00"); d2 = sched("W2", "2027-07-13", "15:00", "23:00")
s, b = ev("POST", "/swaps", W1, {"kind": "SWAP", "date": "2027-07-12", "shift_id": c1, "to_staff_id": "W2", "their_date": "2027-07-13", "their_shift_id": d2}); sw = b["swap_id"]
check("swap request (my shift for theirs)", s, 201)
ev("POST", "/swaps/respond", W2, {"swap_id": sw, "decision": "ACCEPT"})
s, b = ev("POST", "/swaps/decide", WM, {"swap_id": sw, "decision": "APPROVE"})
check("approved swap exchanges both shifts", (s, owner_of(c1), owner_of(d2)), (200, "W2", "W1"))
check("moved shifts keep times + approved status", sorted((x["date"], x["start_time"], x["status"]) for x in ev("GET", "/shifts", W1)[1]["shifts"] if x["date"] in ("2027-07-12", "2027-07-13")), [("2027-07-13", "15:00", "APPROVED")])
check("old copies gone", any(k[1].endswith(c1) for k in T.items if k[0] == "ORG#sw#STAFF#W1"), False)

# swapping into a clash is refused (each person checked without the shift they give up)
e1 = sched("W1", "2027-07-19", "09:00", "17:00"); f2 = sched("W2", "2027-07-19", "12:00", "20:00")
check("same-day overlapping shifts CAN be swapped (each gives one up)", ev("POST", "/swaps", W1, {"kind": "SWAP", "date": "2027-07-19", "shift_id": e1, "to_staff_id": "W2", "their_date": "2027-07-19", "their_shift_id": f2})[0], 201)
h1 = sched("W1", "2027-07-20", "09:00", "17:00"); sched("W3", "2027-07-20", "10:00", "12:00")
check("giving to someone already busy -> 409", ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-07-20", "shift_id": h1, "to_staff_id": "W3"})[0], 409)
ev("POST", "/leave", WA, {"staff_id": "W2", "leave_type": "HOLIDAY", "start_date": "2027-07-21", "end_date": "2027-07-21"})
i1 = sched("W1", "2027-07-21")
check("giving to someone on leave -> 409", ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-07-21", "shift_id": i1, "to_staff_id": "W2"})[0], 409)

# things change before approval -> refused, nothing moves
j1 = sched("W1", "2027-07-26")
s, b = ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-07-26", "shift_id": j1, "to_staff_id": "W2"}); late = b["swap_id"]
ev("POST", "/swaps/respond", W2, {"swap_id": late, "decision": "ACCEPT"})
ev("POST", "/shifts/cancel", WA, {"staff_id": "W1", "date": "2027-07-26", "shift_id": j1, "reason": "closed"})
s, b = ev("POST", "/swaps/decide", WM, {"swap_id": late, "decision": "APPROVE"})
check("shift cancelled meanwhile -> approval refused, stays pending", (s, "can't go ahead" in b["error"], next(x for x in swaps(WM) if x["swap_id"] == late)["status"]), (409, True, "PENDING_MANAGER"))
check("manager rejects it instead; both told", (ev("POST", "/swaps/decide", WM, {"swap_id": late, "decision": "REJECT", "reason": "Shift cancelled"})[0], "Shift swap not approved" in notices("W2")), (200, True))

# race at approval time: shift clocked in between checks and the transaction -> nothing moves
k1 = sched("W1", "2027-08-02")
s, b = ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-08-02", "shift_id": k1, "to_staff_id": "W2"}); rc = b["swap_id"]
ev("POST", "/swaps/respond", W2, {"swap_id": rc, "decision": "ACCEPT"})
orig_tx = T.transact_write_items
def racing_tx(TransactItems):
    T.items[("ORG#sw#STAFF#W1", f"SHIFT#2027-08-02#{k1}")]["ClockInAt"] = "2027-08-02T08:55:00+00:00"
    return orig_tx(TransactItems)
T.transact_write_items = racing_tx
s, b = ev("POST", "/swaps/decide", WM, {"swap_id": rc, "decision": "APPROVE"})
T.transact_write_items = orig_tx
check("race at approval: 409, shift stays put, swap back to pending", (s, owner_of(k1), next(x for x in swaps(WM) if x["swap_id"] == rc)["status"]), (409, "W1", "PENDING_MANAGER"))

# decline / cancel
m1 = sched("W1", "2027-08-09")
s, b = ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-08-09", "shift_id": m1, "to_staff_id": "W3"}); dc = b["swap_id"]
check("colleague declines; requester told", (ev("POST", "/swaps/respond", W3, {"swap_id": dc, "decision": "DECLINE"})[0], "Shift swap declined" in notices("W1")), (200, True))
s, b = ev("POST", "/swaps", W1, {"kind": "GIVE", "date": "2027-08-09", "shift_id": m1, "to_staff_id": "W2"}); cc = b["swap_id"]
check("only the requester can cancel", ev("POST", "/swaps/cancel", W2, {"swap_id": cc})[0], 403)
check("requester cancels; colleague told", (ev("POST", "/swaps/cancel", W1, {"swap_id": cc})[0], "Shift swap request withdrawn" in notices("W2")), (200, True))
check("strangers can't see swaps", ev("POST", "/swaps/respond", O, {"swap_id": cc, "decision": "ACCEPT"})[0], 404)

# a manager in the swap can't approve it
n_m = sched("WM", "2027-08-16"); n_2 = sched("W2", "2027-08-17")
s, b = ev("POST", "/swaps", WM, {"kind": "SWAP", "date": "2027-08-16", "shift_id": n_m, "to_staff_id": "W2", "their_date": "2027-08-17", "their_shift_id": n_2}); ms = b["swap_id"]
ev("POST", "/swaps/respond", W2, {"swap_id": ms, "decision": "ACCEPT"})
check("manager can't approve their own swap", ev("POST", "/swaps/decide", WM, {"swap_id": ms, "decision": "APPROVE"})[0], 403)
check("admin can", ev("POST", "/swaps/decide", WA, {"swap_id": ms, "decision": "APPROVE"})[0], 200)
