print("\n--- repeating shifts & copy week (org: bk) ---")
T.put_item({"PK": "ORG#bk", "SK": "STAFF#BADMIN", "StaffId": "BADMIN", "OrgId": "bk", "FullName": "Bk Admin", "Role": "ADMIN", "IsActive": True})
BA = {"cognito:username": "BADMIN", "custom:org_id": "bk"}
def bk(sid): return {"cognito:username": sid, "custom:org_id": "bk"}
BX = ev("POST", "/locations", BA, {"name": "Site X"})[1]["location_id"]
BY = ev("POST", "/locations", BA, {"name": "Site Y"})[1]["location_id"]
for sid, role, locs in [("BM", "MANAGER", [BX]), ("B1", "STAFF", [BX]), ("B2", "STAFF", [BX]), ("B3", "STAFF", [BY])]:
    ev("POST", "/volunteers", BA, {"staff_id": sid, "full_name": sid + " Name", "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": locs})
BM = bk("BM")
def rep(c, **b): return ev("POST", "/shifts/repeat", c, {"start_time": "09:00", "end_time": "17:00", "location_id": BX, **b})
def shifts_of(sid): return sorted((x["date"], x["start_time"], x["status"]) for x in ev("GET", "/shifts", BA, query={"staff_id": sid})[1]["shifts"] if x["status"] != "CANCELLED")
def notices(sid): return [i for k, i in T.items.items() if k[0] == f"ORG#bk#STAFF#{sid}" and k[1].startswith("NOTICE#")]

# validation
check("staff can't repeat", rep(bk("B1"), staff_id="B1", start_date="2027-01-04", weekdays=[0], weeks=2)[0], 403)
check("manager can't repeat for themselves", rep(BM, staff_id="BM", start_date="2027-01-04", weekdays=[0], weeks=2)[0], 403)
check("bad weekdays -> 400", rep(BM, staff_id="B1", start_date="2027-01-04", weekdays=[7], weeks=2)[0], 400)
check("no weekdays -> 400", rep(BM, staff_id="B1", start_date="2027-01-04", weekdays=[], weeks=2)[0], 400)
check("too many weeks -> 400", rep(BM, staff_id="B1", start_date="2027-01-04", weekdays=[0], weeks=13)[0], 400)
check("bad times -> 400", rep(BM, staff_id="B1", start_date="2027-01-04", weekdays=[0], weeks=1, start_time="9")[0], 400)

# Mon-Fri for 2 weeks, with one leave day and one existing clash
ev("POST", "/leave", BA, {"staff_id": "B1", "leave_type": "HOLIDAY", "start_date": "2027-01-06", "end_date": "2027-01-06"})
ev("POST", "/shifts/log", BA, {"staff_id": "B1", "date": "2027-01-12", "start_time": "13:00", "end_time": "18:00", "location_id": BX})
s, b = rep(BM, staff_id="B1", start_date="2027-01-04", weekdays=[0, 1, 2, 3, 4], weeks=2)
check("Mon-Fri x2 weeks: 8 created, 2 skipped", (s, len(b["created"]), len(b["skipped"])), (201, 8, 2))
check("skips report the reason", sorted((x["date"], "holiday" in x["reason"] or "overlaps" in x["reason"]) for x in b["skipped"]), [("2027-01-06", True), ("2027-01-12", True)])
check("all created shifts approved, on the right days", [d for d, t, st in shifts_of("B1") if t == "09:00" and st == "APPROVED"],
      ["2027-01-04", "2027-01-05", "2027-01-07", "2027-01-08", "2027-01-11", "2027-01-13", "2027-01-14", "2027-01-15"])
n = notices("B1")
check("ONE summary notice for the person, listing 8 shifts", (len(n), n[0]["Subject"], n[0]["Message"].count("•")), (1, "You've been scheduled for 8 shifts", 8))
check("notice expires automatically (TTL)", n[0]["ExpiresAt"] > 0, True)
check("bulk shifts are marked (no per-shift email)", all(i.get("Bulk") for k, i in T.items.items() if k[0] == "ORG#bk#STAFF#B1" and k[1].startswith("SHIFT#2027-01-04")), True)
s, b = rep(BM, staff_id="B3", start_date="2027-01-04", weekdays=[0], weeks=1, location_id=BY)
check("manager can't schedule at another site (all skipped -> 409)", (s, len(b["created"])), (409, 0))
s, b = rep(BA, staff_id="B2", start_date="2027-02-01", weekdays=[5, 6], weeks=1)
check("weekend-only repeat", (s, [c["date"] for c in b["created"]]), (201, ["2027-02-06", "2027-02-07"]))

# copy week
s, b = ev("POST", "/shifts/copy-week", BM, {"from_week": "2027-01-04", "to_week": "2027-01-18", "location_id": BX})
check("copy week (2 weeks ahead): 4 of B1's + 0 others", (s, len(b["created"])), (201, 4))
check("copies keep weekday, times and person", sorted(c["date"] for c in b["created"]), ["2027-01-18", "2027-01-19", "2027-01-21", "2027-01-22"])
s, b = ev("POST", "/shifts/copy-week", BM, {"from_week": "2027-01-06", "to_week": "2027-01-20"})
check("any date in a week works; copying again skips everything (overlaps)", (s, len(b["created"]), len(b["skipped"])), (409, 0, 4))
check("same week -> 400", ev("POST", "/shifts/copy-week", BM, {"from_week": "2027-01-04", "to_week": "2027-01-08"})[0], 400)
check("empty week -> 400", ev("POST", "/shifts/copy-week", BM, {"from_week": "2027-06-07", "to_week": "2027-06-14"})[0], 400)
check("staff can't copy weeks", ev("POST", "/shifts/copy-week", bk("B1"), {"from_week": "2027-01-04", "to_week": "2027-01-25"})[0], 403)
ev("POST", "/shifts/log", BA, {"staff_id": "B3", "date": "2027-01-05", "start_time": "08:00", "end_time": "12:00", "location_id": BY})
s, b = ev("POST", "/shifts/copy-week", BM, {"from_week": "2027-01-04", "to_week": "2027-02-08"})
check("manager's copy ignores other sites' shifts", {c["staff_id"] for c in b["created"]}, {"B1"})
s, b = ev("POST", "/shifts/copy-week", BA, {"from_week": "2027-01-04", "to_week": "2027-03-01", "location_id": BY})
check("admin copies one location", [c["staff_id"] for c in b["created"]], ["B3"])
