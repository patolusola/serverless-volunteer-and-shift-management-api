"""Browser test - run with:  python3 tests/ui/test_ui_timesheets.py"""
import json, sys, os, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _setup import FRONT, launch_browser, expect, finish
import boto3, app
from playwright.sync_api import sync_playwright
from urllib.parse import urlparse, parse_qs
T = boto3._res.t; C = boto3._cog
C.users["ADMIN"] = {"enabled": True, "groups": ["ADMIN"], "attrs": {}}
T.put_item({"PK": "ORG#demo", "SK": "STAFF#ADMIN", "Type": "STAFF", "StaffId": "ADMIN", "OrgId": "demo", "FullName": "Pat Olusola", "Role": "ADMIN", "IsActive": True, "Email": "stev76@gmail.com"})
def call(user, method, path, body=None, query=None):
    e = {"requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": {"cognito:username": user, "custom:org_id": "demo"}}}},
         "rawPath": path, "body": json.dumps(body) if body else None, "queryStringParameters": query}
    r = app.lambda_handler(e, None); return r["statusCode"], json.loads(r["body"])
# setup via API: location, manager, two staff, shifts (today + earlier this week)
L = call("ADMIN", "POST", "/locations", {"name": "Ikeja"})[1]["location_id"]
for sid, name, role in [("MGR1", "Bola Manager", "MANAGER"), ("S001", "Ada Obi", "STAFF"), ("S002", "Chidi Eze", "STAFF")]:
    call("ADMIN", "POST", "/volunteers", {"staff_id": sid, "full_name": name, "email": f"x+{sid}@gmail.com", "password": "Password123", "role": role, "location_ids": [L]})
today = dt.date.today()
call("ADMIN", "POST", "/shifts/log", {"staff_id": "S001", "date": today.isoformat(), "shift_type": "MORNING_SHIFT", "hours": 8, "location_id": L})
_, b = call("ADMIN", "POST", "/shifts/log", {"staff_id": "S002", "date": today.isoformat(), "shift_type": "MORNING_SHIFT", "hours": 8, "location_id": L})
# Chidi worked earlier today (simulate via correction by admin so we have realistic numbers)
call("ADMIN", "POST", "/timesheets/adjust", {"staff_id": "S002", "date": today.isoformat(), "shift_id": b["shift_id"],
     "clock_in": f"{today}T06:58:00Z", "clock_out": f"{today}T15:40:00Z", "break_minutes": 30, "note": "Paper timesheet"})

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

errors, dialogs = [], []
with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(user):
        ctx = b.new_context(viewport={"width": 1250, "height": 1400}, accept_downloads=True, timezone_id="UTC")
        ctx.route("https://app.test/**", static); ctx.route("https://api.test/**", handler)
        pg = ctx.new_page()
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(f"sessionStorage.setItem('id_token', '{user}')")
        pg.goto("https://app.test/"); pg.wait_for_selector("#welcomeTitle:has-text('Welcome')")
        return pg
    def ok(pg, sel, text=None):
        # Wait for a success message - and, if given, for that specific message,
        # so an earlier green message isn't mistaken for this one.
        pg.wait_for_selector(f"{sel}.success" + (f":has-text('{text}')" if text else ""), timeout=10000)
        return pg.inner_text(sel)
    def state(pg): return pg.inner_text("#clockList").replace("\n", " | ")

    ada = page_for("S001")
    ada.wait_for_selector("#clockList button:has-text('Clock in')")
    expect("Not clocked in yet" in state(ada), "staff see today's shift with a Clock in button")
    ada.click("#clockList button:has-text('Clock in')"); expect(ok(ada, "#clockStatus", "Clocked in at").startswith("Clocked in at"), "clock in")
    ada.wait_for_selector("#clockList button:has-text('Start break')"); expect("Clocked in at" in state(ada), "shows clocked-in time")
    ada.click("#clockList button:has-text('Start break')"); ok(ada, "#clockStatus", "Break started")
    ada.wait_for_selector("#clockList button:has-text('End break')"); expect("On break since" in state(ada), "break started")
    ada.click("#clockList button:has-text('End break')"); ok(ada, "#clockStatus", "Break ended")
    ada.wait_for_selector("#clockList button:has-text('Start break')")
    ada.click("#clockList button:has-text('Clock out')"); expect("Clocked out" in ok(ada, "#clockStatus", "Clocked out"), "clock out")
    ada.wait_for_selector("#clockList:has-text('awaiting approval')"); expect("awaiting approval" in state(ada), "finished shift awaits approval")
    expect(all("Ada Obi" in r.inner_text() for r in ada.query_selector_all("#timesheetsTableBody tr")), "staff only see their own timesheet")
    expect(ada.query_selector("#timesheetsTableBody button") is None and ada.is_hidden("#tsTotalsWrap"), "staff can't approve or correct timesheets")

    mgr = page_for("MGR1")
    mgr.wait_for_selector("#timesheetsTableBody tr:has-text('Chidi Eze')")
    
    # correct Ada's times: she actually started 07:00 and left 15:00 local, 45 min break
    mgr.click("#timesheetsTableBody tr:has-text('Ada Obi') button:has-text('Correct')")
    mgr.fill("#adjustIn", f"{today}T07:00"); mgr.fill("#adjustOut", f"{today}T15:00"); mgr.fill("#adjustBreak", "45")
    mgr.click("button:has-text('Save correction')"); mgr.wait_for_selector("#timesheetStatus.error"); expect("note" in mgr.inner_text("#timesheetStatus"), "a correction needs a note")
    mgr.fill("#adjustNote", "Clocked in late on the tablet"); mgr.click("button:has-text('Save correction')"); expect("corrected" in ok(mgr, "#timesheetStatus"), "manager corrects a timesheet")
    mgr.wait_for_selector("#timesheetsTableBody tr:has-text('Ada Obi'):has-text('7.25h')")
    for name in ["Ada Obi", "Chidi Eze"]:
        mgr.click(f"#timesheetsTableBody tr:has-text('{name}') button:has-text('Approve')"); mgr.wait_for_selector(f"#timesheetStatus:has-text('approved for {name}')")
        mgr.wait_for_selector(f"#timesheetsTableBody tr:has-text('{name}'):has-text('Approved')")
    expect(len(mgr.query_selector_all("#tsTotalsBody tr")) == 2, "totals per person shown")
    with mgr.expect_download() as dl:
        mgr.click("button:has-text('Export CSV')")
    path = dl.value.path(); csv = open(path, encoding="utf-8-sig").read()
    lines = csv.strip().splitlines()
    expect(dl.value.suggested_filename.startswith("timesheets_") and len(lines) == 3 and lines[0].startswith("Staff ID,Name"), "CSV export has a header + 2 rows")
    expect(any(",7.25,-0.75,APPROVED," in l for l in lines), "CSV has corrected hours as numbers (7.25, -0.75)")
    mgr.wait_for_timeout(300)
    expect(mgr.query_selector("#shiftsTableBody button") is None, "started shifts can't be edited or cancelled")
    
    b.close()
finish(errors)