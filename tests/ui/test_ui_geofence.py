"""Browser test - run with:  python3 tests/ui/test_ui_geofence.py"""
import json, re, sys, os, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _setup import FRONT, launch_browser, expect, finish, shift_now, slow_network
import boto3, app
from playwright.sync_api import sync_playwright
from urllib.parse import urlparse, parse_qs
T = boto3._res.t; C = boto3._cog
C.users["ADMIN"] = {"enabled": True, "groups": ["ADMIN"], "attrs": {}}
T.put_item({"PK": "ORG#demo", "SK": "STAFF#ADMIN", "Type": "STAFF", "StaffId": "ADMIN", "OrgId": "demo", "FullName": "Pat Olusola", "Role": "ADMIN", "IsActive": True})
def call(user, method, path, body=None, query=None):
    e = {"requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": {"cognito:username": user, "custom:org_id": "demo"}}}},
         "rawPath": path, "body": json.dumps(body) if body else None, "queryStringParameters": query}
    r = app.lambda_handler(e, None); return r["statusCode"], json.loads(r["body"])
L = call("ADMIN", "POST", "/locations", {"name": "Ikeja"})[1]["location_id"]
for sid, name, role in [("MGR1", "Bola Manager", "MANAGER"), ("S001", "Ada Obi", "STAFF"), ("S002", "Chidi Eze", "STAFF")]:
    call("ADMIN", "POST", "/volunteers", {"staff_id": sid, "full_name": name, "email": f"x+{sid}@gmail.com", "password": "Password123", "role": role, "location_ids": [L]})
today = dt.date.today().isoformat()
for sid in ["S001", "S002"]:
    call("ADMIN", "POST", "/shifts/log", {"staff_id": sid, **shift_now(), "location_id": L})

def handler(route, request):
    u = urlparse(request.url)
    user = request.headers.get("authorization", "").replace("Bearer ", "")
    q = {k: v[0] for k, v in parse_qs(u.query).items()} or None
    s, body = call(user, request.method, u.path, json.loads(request.post_data) if request.post_data else None, q)
    route.fulfill(status=s, body=json.dumps(body), headers={"Content-Type": "application/json"})
def static(route, request):
    path = urlparse(request.url).path.lstrip("/") or "index.html"
    if path == "config.js":
        return route.fulfill(body="window.APP_CONFIG={API_URL:'https://api.test',COGNITO_DOMAIN:'https://auth.test',COGNITO_CLIENT_ID:'x',REDIRECT_URI:'https://app.test/'};", content_type="application/javascript")
    route.fulfill(body=open(os.path.join(FRONT, path)).read(), content_type={"html": "text/html", "js": "application/javascript", "css": "text/css"}[path.rsplit(".", 1)[1]])

IKEJA = {"latitude": 6.6018, "longitude": 3.3515, "accuracy": 20}
errors, dialogs = [], []
with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(user, geo=None, allow=True):
        ctx = b.new_context(viewport={"width": 1250, "height": 1400}, geolocation=geo, permissions=["geolocation"] if allow else [], timezone_id="UTC")
        ctx.route("https://app.test/**", static); ctx.route("https://api.test/**", handler)
        pg = ctx.new_page()
        slow_network(pg)
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(f"sessionStorage.setItem('id_token', '{user}')")
        pg.goto("https://app.test/"); pg.wait_for_selector("#welcomeTitle:has-text('Welcome')")
        return pg, ctx

    # Admin standing at the site sets the geofence from their current location
    adm, _ = page_for("ADMIN", IKEJA)
    adm.wait_for_selector("#locationsTableBody button:has-text('Set geofence')")
    adm.click("#locationsTableBody button:has-text('Set geofence')")
    adm.click("button:has-text('Use my current location')")
    adm.wait_for_selector("#locationsStatus.success")
    expect((adm.input_value("#geoLat"), adm.input_value("#geoLng"), adm.get_attribute("#geoMapLink", "href")) == ("6.601800", "3.351500", "https://www.google.com/maps?q=6.601800,3.351500"), "'Use my current location' fills the point and map link")
    adm.click("button:has-text('Save geofence')"); adm.wait_for_selector("#locationsTableBody tr:has-text('Within 200 m')")
    expect(adm.is_hidden("#geofencePanel"), "geofence saved and panel closed")

    # Staff 2 km away tries to clock in, then walks to the site
    ada, actx = page_for("S001", {"latitude": 6.6198, "longitude": 3.3515, "accuracy": 15})
    ada.wait_for_selector("#clockList button:has-text('Clock in')")
    expect("within 200 m" in ada.inner_text("#clockList .state"), "staff are told about the 200 m limit")
    ada.click("#clockList button:has-text('Clock in')"); ada.wait_for_selector("#clockStatus.error"); expect(ada.inner_text("#clockStatus") == "You're about 2.0 km from Ikeja. You need to be within 200 m to clock in.", "clock-in 2 km away is refused")
    actx.set_geolocation({"latitude": 6.6021, "longitude": 3.3518, "accuracy": 12})
    ada.click("#clockList button:has-text('Clock in')"); ada.wait_for_selector("#clockStatus.success"); expect(ada.inner_text("#clockStatus").startswith("Clocked in at"), "clock-in at the site works")
    ada.wait_for_selector("#clockList button:has-text('Clock out')")
    actx.set_geolocation({"latitude": 6.6040, "longitude": 3.3515, "accuracy": 12})
    ada.click("#clockList button:has-text('Clock out')"); ada.wait_for_selector("#clockList:has-text('awaiting approval')")

    # Staff with location blocked
    chidi, _ = page_for("S002", None, allow=False)
    chidi.wait_for_selector("#clockList button:has-text('Clock in')")
    chidi.click("#clockList button:has-text('Clock in')"); chidi.wait_for_selector("#clockStatus.error"); expect("Location access is blocked" in chidi.inner_text("#clockStatus"), "blocked location gives a clear message")

    # Manager sees distances in the timesheet + CSV
    mgr, _ = page_for("MGR1")
    mgr.wait_for_selector("#timesheetsTableBody tr:has-text('m from site')")
    expect(re.search(r"\d+ m from site", mgr.inner_text("#timesheetsTableBody tr:has-text('Ada Obi')")) is not None, "manager sees distance from site")
    with mgr.expect_download() as d: mgr.click("button:has-text('Export CSV')")
    csv_lines = open(d.value.path(), encoding="utf-8-sig").read().splitlines()
    expect(csv_lines[0].endswith("Clock-in distance from site (m),Clock-out distance from site (m)"), "CSV includes distance columns")
    expect(mgr.is_hidden("#locationsCard"), "managers can't change geofences")
    b.close()
finish(errors)
