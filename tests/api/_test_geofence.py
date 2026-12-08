print("\n--- geofencing (org: geo) ---")
import datetime as _dt
T.put_item({"PK": "ORG#geo", "SK": "STAFF#GADMIN", "StaffId": "GADMIN", "OrgId": "geo", "FullName": "Geo Admin", "Role": "ADMIN", "IsActive": True})
GA = {"cognito:username": "GADMIN", "custom:org_id": "geo"}
def g(sid): return {"cognito:username": sid, "custom:org_id": "geo"}
IKEJA = (6.601800, 3.351500)
GL = ev("POST", "/locations", GA, {"name": "Ikeja"})[1]["location_id"]
GN = ev("POST", "/locations", GA, {"name": "No Fence"})[1]["location_id"]
for sid, role in [("GM", "MANAGER"), ("G1", "STAFF")]:
    ev("POST", "/volunteers", GA, {"staff_id": sid, "full_name": sid, "email": f"{sid}@x.com", "password": "Password123", "role": role, "location_ids": [GL, GN]})
GM, G1 = g("GM"), g("G1")

check("haversine Ikeja->VI ~20km", round(app.distance_m(*IKEJA, 6.4281, 3.4219) / 1000), 21)
def fence(**f): return ev("POST", "/locations/update", GA, {"location_id": GL, "geofence": f})
check("manager can't set geofence", ev("POST", "/locations/update", GM, {"location_id": GL, "geofence": {"latitude": 1, "longitude": 1}})[0], 403)
check("lat out of range -> 400", fence(latitude=95, longitude=3)[0], 400)
check("radius too small -> 400", fence(latitude=6.6, longitude=3.35, radius_m=10)[0], 400)
check("radius too big -> 400", fence(latitude=6.6, longitude=3.35, radius_m=99999)[0], 400)
check("non-number -> 400", fence(latitude="abc", longitude=3.35)[0], 400)
check("bool not a number -> 400", fence(latitude=True, longitude=3.35)[0], 400)
check("geofence must be object -> 400", ev("POST", "/locations/update", GA, {"location_id": GL, "geofence": "on"})[0], 400)
s, b = fence(latitude=IKEJA[0], longitude=IKEJA[1])
check("set geofence (default 200 m)", (s, b["message"]), (200, "Geofence saved: within 200 m of the chosen point."))
loc = next(l for l in ev("GET", "/me", G1)[1]["locations"] if l["location_id"] == GL)
check("staff /me shows geofence", loc["geofence"], {"latitude": 6.6018, "longitude": 3.3515, "radius_m": 200})
check("unfenced location shows null", next(l for l in ev("GET", "/me", G1)[1]["locations"] if l["location_id"] == GN)["geofence"], None)

# Controllable clock, on a winter day (UK time = UTC)
class GeoClock(_dt.datetime):
    current = _dt.datetime(2027, 1, 15, 7, 5, tzinfo=_dt.timezone.utc)
    @classmethod
    def now(cls, tz=None): return cls.current
real_dt = app.datetime
app.datetime = GeoClock
def at(h, m=0): GeoClock.current = _dt.datetime(2027, 1, 15, h, m, tzinfo=_dt.timezone.utc)
today = "2027-01-15"
def sched(typ, loc):
    return ev("POST", "/shifts/log", GA, {"staff_id": "G1", "date": today, "shift_type": typ, "hours": 8, "location_id": loc})[1]["shift_id"]
sa, sb, sc = sched("MORNING_SHIFT", GL), sched("AFTERNOON_SHIFT", GL), sched("NIGHT_SHIFT", GN)
ra, rb, rc = ({"date": today, "shift_id": x} for x in (sa, sb, sc))
def pos(dlat=0.0, acc=15): return {"latitude": IKEJA[0] + dlat, "longitude": IKEJA[1], "accuracy": acc}
def cin(ref, p=None): return ev("POST", "/shifts/clock", G1, {**ref, "action": "IN", **({"position": p} if p is not None else {})})

s, b = cin(ra); check("fenced site needs position", (s, "Allow location access" in b["error"]), (400, True))
s, b = cin(ra, pos(dlat=0.18)); check("20 km away -> 403 with distance", (s, b["error"]), (403, "You're about 20.0 km from Ikeja. You need to be within 200 m to clock in."))
s, b = cin(ra, pos(dlat=0.0027)); check("300 m away -> 403", (s, "about 300 m from Ikeja" in b["error"]), (403, True))
s, b = cin(ra, pos(acc=1500)); check("imprecise GPS -> 400", (s, "too imprecise" in b["error"]), (400, True))
check("garbage position -> 400", cin(ra, {"latitude": "x", "longitude": 3})[0], 400)
check("failed attempts didn't clock in or lock profile", (T.get_item(Key=app.shift_key("geo", "G1", today, sa))["Item"].get("ClockInAt"), "ActiveShift" in T.items[("ORG#geo", "STAFF#G1")]), (None, False))
s, b = cin(ra, pos(dlat=0.0024, acc=80))   # ~267 m away but ±80 m accuracy -> allowed (267-80 < 200)
check("edge: 267 m with ±80 m accuracy allowed", s, 200)
it = T.get_item(Key=app.shift_key("geo", "G1", today, sa))["Item"]
check("stores distance + accuracy only (no coordinates)", (it["ClockInDistanceM"], it["ClockInAccuracyM"], any("Lat" in k or "Lng" in k for k in it)), (267, 80, False))
s, b = ev("POST", "/shifts/clock", G1, {**ra, "action": "OUT", "position": {"latitude": "junk"}})
check("bad GPS at clock-out doesn't block it", s, 200)
check("no clock-out distance recorded for junk", T.get_item(Key=app.shift_key("geo", "G1", today, sa))["Item"].get("ClockOutDistanceM"), None)
at(14, 50); check("inside fence clock-in", cin(rb, pos(dlat=0.0005))[0], 200)
at(15, 30)
s, b = ev("POST", "/shifts/clock", G1, {**rb, "action": "OUT", "position": pos(dlat=0.05)})
check("clock-out far away allowed, distance recorded", (s, int(T.get_item(Key=app.shift_key("geo", "G1", today, sb))["Item"]["ClockOutDistanceM"])), (200, 5560))
at(22, 50); check("unfenced site needs no position", cin(rc)[0], 200)
ev("POST", "/shifts/clock", G1, {**rc, "action": "OUT"})
row_b = next(r for r in ev("GET", "/timesheets", GM, query={"from": today, "to": today})[1]["timesheets"] if r["shift_id"] == sb)
check("timesheet shows distances", (row_b["clock_in_distance_m"], row_b["clock_out_distance_m"]), (56, 5560))
s, b = ev("POST", "/locations/update", GA, {"location_id": GL, "geofence": None})
check("turn geofence off", (s, b["message"], next(l for l in ev("GET", "/locations", GA)[1]["locations"] if l["location_id"] == GL)["geofence"]), (200, "Geofence turned off.", None))
check("rename still works alongside", ev("POST", "/locations/update", GA, {"location_id": GL, "name": "Ikeja HQ"})[0], 200)

app.datetime = real_dt
