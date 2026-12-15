print("\n--- open shifts (org: op) ---")
T.put_item({"PK": "ORG#op", "SK": "STAFF#OADMIN", "StaffId": "OADMIN", "OrgId": "op", "FullName": "Op Admin", "Role": "ADMIN", "IsActive": True})
OA = {"cognito:username": "OADMIN", "custom:org_id": "op"}
def opc(sid): return {"cognito:username": sid, "custom:org_id": "op"}
OX = ev("POST", "/locations", OA, {"name": "Site X"})[1]["location_id"]
OY = ev("POST", "/locations", OA, {"name": "Site Y"})[1]["location_id"]
for sid, role, locs in [("OM", "MANAGER", [OX]), ("O1", "STAFF", [OX]), ("O2", "STAFF", [OX]), ("O3", "STAFF", [OX]), ("O4", "STAFF", [OY])]:
    ev("POST", "/volunteers", OA, {"staff_id": sid, "full_name": sid + " Name", "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": locs})
OM, O1, O2, O3, O4 = (opc(x) for x in ("OM", "O1", "O2", "O3", "O4"))
def post(c, **b): return ev("POST", "/open-shifts", c, {"location_id": OX, "date": "2027-06-07", "start_time": "09:00", "end_time": "17:00", **b})
def lst(c): return ev("GET", "/open-shifts", c, query={"from": "2027-06-01", "to": "2027-06-30"})[1]["open_shifts"]
def notice_count(sid): return len([k for k in T.items if k[0] == f"ORG#op#STAFF#{sid}" and k[1].startswith("NOTICE#")])
def real_shifts(sid): return [x for x in ev("GET", "/shifts", OA, query={"staff_id": sid})[1]["shifts"] if x["status"] == "APPROVED"]

# posting
check("staff can't post", post(O1)[0], 403)
check("manager can't post at another site", post(OM, location_id=OY)[0], 403)
check("past date -> 400", post(OM, date="2020-01-01")[0], 400)
check("bad slots -> 400", post(OM, slots=0)[0], 400)
s, b = post(OM, slots=2, note="Busy Saturday"); manual = b["open_id"]
check("manager posts 'I'll choose' shift, 3 staff told", (s, "3 staff member(s) notified" in b["message"], notice_count("O1"), notice_count("O4")), (201, True, 1, 0))
ref = {"date": "2027-06-07", "open_id": manual}
check("staff at the site see it", [o["open_id"] for o in lst(O1)], [manual])
check("staff at another site don't", lst(O4), [])
check("staff don't see the claims list", "claims" in lst(O1)[0], False)

# manual claims
check("manager can't claim", ev("POST", "/open-shifts/claim", OM, ref)[0], 403)
check("other site's staff can't claim", ev("POST", "/open-shifts/claim", O4, ref)[0], 404)
s, b = ev("POST", "/open-shifts/claim", O1, ref)
check("claim -> pending; manager + admin told", (s, b["status"], notice_count("OM"), notice_count("OADMIN")), (200, "PENDING", 1, 1))
check("can't claim twice", ev("POST", "/open-shifts/claim", O1, ref)[0], 409)
check("my_claim shows pending", lst(O1)[0]["my_claim"], "PENDING")
ev("POST", "/open-shifts/claim", O2, ref); ev("POST", "/open-shifts/claim", O3, ref)
check("manager sees 3 claims in order", [c["staff_id"] for c in lst(OM)[0]["claims"]], ["O1", "O2", "O3"])
check("staff can't decide", ev("POST", "/open-shifts/decide", O1, {**ref, "staff_id": "O1", "decision": "APPROVE"})[0], 403)
s, b = ev("POST", "/open-shifts/decide", OM, {**ref, "staff_id": "O2", "decision": "REJECT", "reason": "Need a key-holder"})
check("reject a claim; person told", (s, notice_count("O2")), (200, 2))
check("withdraw own pending claim", ev("POST", "/open-shifts/withdraw", O3, ref)[0], 200)
check("can't withdraw twice", ev("POST", "/open-shifts/withdraw", O3, ref)[0], 409)
s, b = ev("POST", "/open-shifts/decide", OM, {**ref, "staff_id": "O1", "decision": "APPROVE"})
check("approve -> real approved shift created (1 of 2 filled)", (s, len(real_shifts("O1")), lst(OM)[0]["filled"], lst(OM)[0]["status"]), (200, 1, 1, "OPEN"))
check("real shift has the open shift's times and location", (real_shifts("O1")[0]["start_time"], real_shifts("O1")[0]["location_id"] == OX), ("09:00", True))
ev("POST", "/open-shifts/claim", O3, ref)
s, b = ev("POST", "/open-shifts/decide", OM, {**ref, "staff_id": "O3", "decision": "APPROVE"})
check("second approval fills it", (s, "All places are now filled" in b["message"], lst(OM)[0]["status"]), (200, True, "FILLED"))
check("filled shift no longer offered to others", [o["open_id"] for o in lst(O2) if o["status"] == "OPEN"], [])
check("but claimants still see theirs", lst(O1)[0]["my_claim"], "APPROVED")
check("can't claim a filled shift", ev("POST", "/open-shifts/claim", O2, ref)[0], 409)

# first come, first served
s, b = post(OM, date="2027-06-08", auto_approve=True); auto = b["open_id"]
aref = {"date": "2027-06-08", "open_id": auto}
s, b = ev("POST", "/open-shifts/claim", O2, aref)
check("auto: first claim gets it at once", (s, b["status"], len(real_shifts("O2"))), (200, "APPROVED", 1))
check("auto: filled after 1 of 1", lst(OM)[[o["open_id"] for o in lst(OM)].index(auto)]["status"], "FILLED")
check("auto: next claim refused", ev("POST", "/open-shifts/claim", O3, aref)[0], 409)

# rules still apply
s, b = post(OM, date="2027-06-09", slots=3); r3 = b["open_id"]
ev("POST", "/shifts/log", OA, {"staff_id": "O1", "date": "2027-06-09", "start_time": "12:00", "end_time": "14:00", "location_id": OX})
check("can't claim over your own shift (overlap)", ev("POST", "/open-shifts/claim", O1, {"date": "2027-06-09", "open_id": r3})[0], 409)
ev("POST", "/leave", OA, {"staff_id": "O2", "leave_type": "HOLIDAY", "start_date": "2027-06-09", "end_date": "2027-06-09"})
check("can't claim on a leave day", ev("POST", "/open-shifts/claim", O2, {"date": "2027-06-09", "open_id": r3})[0], 409)

# race: two people grab the last place at once -> one wins, no orphan shift
s, b = post(OM, date="2027-06-10", auto_approve=True); race = b["open_id"]
rref = {"date": "2027-06-10", "open_id": race}
orig_get = T.get_item
def racing_get(Key):
    r = orig_get(Key)
    if Key["SK"].endswith(race) and "Item" in r and not racing_get.done:
        racing_get.done = True
        T.items[(Key["PK"], Key["SK"])]["Version"] += 1   # someone else saved in between
    return r
racing_get.done = False
T.get_item = racing_get
s, b = ev("POST", "/open-shifts/claim", O3, rref)
T.get_item = orig_get
check("lost race -> 409 and the half-made shift is removed", (s, [x["date"] for x in real_shifts("O3") if x["date"] == "2027-06-10"]), (409, []))

# cancel
s, b = post(OM, date="2027-06-11", slots=2); cx = b["open_id"]
ev("POST", "/open-shifts/claim", O3, {"date": "2027-06-11", "open_id": cx})
s, b = ev("POST", "/open-shifts/cancel", OM, {"date": "2027-06-11", "open_id": cx})
check("cancel: pending claimants told", (s, lst(OM)[[o["open_id"] for o in lst(OM)].index(cx)]["status"]), (200, "CANCELLED"))
check("staff can't cancel", ev("POST", "/open-shifts/cancel", O1, {"date": "2027-06-07", "open_id": manual})[0], 403)
check("other org can't see", ev("POST", "/open-shifts/claim", O, ref)[0], 404)
