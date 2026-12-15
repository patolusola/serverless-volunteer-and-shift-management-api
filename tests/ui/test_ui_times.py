"""Browser test - run with:  python3 tests/ui/test_ui_times.py

Shift times and timezones: a site in Amsterdam viewed from a browser in New York
must still show Amsterdam times."""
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

from zoneinfo import ZoneInfo
AMS_TZ = ZoneInfo("Europe/Amsterdam")
call("ADMIN", "POST", "/volunteers", {"staff_id": "S001", "full_name": "Ada Obi", "email": "x+ada@gmail.com", "password": "Password123"})

errors, dialogs = [], []
with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(user):
        ctx = b.new_context(viewport={"width": 1250, "height": 1400}, timezone_id="America/New_York")
        ctx.route("https://app.test/**", static); ctx.route("https://api.test/**", handler)
        pg = ctx.new_page()
        slow_network(pg)
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept()))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(f"sessionStorage.setItem('id_token', '{user}')")
        pg.goto("https://app.test/"); pg.wait_for_selector("#welcomeTitle:has-text('Welcome')")
        return pg
    def ok(pg, sel, text=None):
        pg.wait_for_selector(f"{sel}.success" + (f":has-text('{text}')" if text else ""), timeout=10000)
        return pg.inner_text(sel)

    # Admin adds an Amsterdam location with its timezone through the UI
    adm = page_for("ADMIN")
    adm.fill("#newLocationName", "Amsterdam"); adm.select_option("#newLocationTz", "Europe/Amsterdam")
    adm.click("button:has-text('Add location')"); ok(adm, "#locationsStatus", "created")
    adm.wait_for_selector("#locationsTableBody tr:has-text('Amsterdam')")
    expect(adm.eval_on_selector("#locationsTableBody tr:has-text('Amsterdam') select", "s => s.value") == "Europe/Amsterdam", "new location saved with its timezone")
    AMS = call("ADMIN", "GET", "/locations")[1]["locations"][0]["location_id"]
    call("ADMIN", "POST", "/volunteers/update", {"staff_id": "S001", "location_ids": [AMS]})

    # Two shifts in Amsterdam time: one started 10 minutes ago (2h), one starting in 3 hours
    now_shift = shift_now(hours=2, tz="Europe/Amsterdam")
    call("ADMIN", "POST", "/shifts/log", {"staff_id": "S001", **now_shift, "location_id": AMS})
    later = dt.datetime.now(AMS_TZ).replace(second=0, microsecond=0) + dt.timedelta(hours=3)
    call("ADMIN", "POST", "/shifts/log", {"staff_id": "S001", "date": later.date().isoformat(), "start_time": later.strftime("%H:%M"),
                                          "end_time": (later + dt.timedelta(hours=4)).strftime("%H:%M"), "location_id": AMS})
    opens = (later - dt.timedelta(minutes=30)).strftime("%H:%M")

    ada = page_for("S001")
    ada.wait_for_selector("#clockList .clock-item >> nth=1")
    items = ada.query_selector_all("#clockList .clock-item")
    expect(f"{now_shift['start_time']}–" in items[0].inner_text() and "(Amsterdam time)" in items[0].inner_text(),
           "shift shown in Amsterdam time, labelled, even for a viewer in New York")
    expect(items[0].query_selector("button:has-text('Clock in')") is not None, "Clock in offered for the shift that has started")
    expect(f"Clock-in opens at {opens}" in items[1].inner_text() and items[1].query_selector("button") is None,
           "later shift: no button yet, says when clock-in opens (Amsterdam time)")

    ada.select_option("#shiftLocation", label="Amsterdam")
    expect("Amsterdam time" in ada.inner_text("#shiftTzHint"), "shift form says which timezone times are in")

    items[0].query_selector("button:has-text('Clock in')").click()
    ok(ada, "#clockStatus", "Clocked in at")
    clocked = ada.inner_text("#clockStatus")
    ams_now = dt.datetime.now(AMS_TZ)
    expect(any(f"Clocked in at {(ams_now - dt.timedelta(minutes=m)).strftime('%H:%M')}" in clocked for m in (0, 1, 2)), "clock-in time shown in Amsterdam time")
    ada.wait_for_selector("#clockList .clock-item:has-text('min late')")
    expect(re.search(r"\((9|10|11) min late\)", ada.inner_text("#clockList")) is not None, "clock card shows how late")
    ada.click("#clockList button:has-text('Clock out')"); ok(ada, "#clockStatus", "Clocked out")
    # wait for the clock-out to reach the timesheet (the 'late' note is there from clock-in already)
    ada.wait_for_selector("#timesheetsTableBody tr:has-text('min late'):has-text('min early')")
    row = ada.inner_text("#timesheetsTableBody tr:has-text('min late')")
    expect("left 1" in row and "min early" in row, "timesheet shows late arrival and early leaving")

    # Admin corrects the times; the panel works in Amsterdam time
    adm.reload(); adm.wait_for_selector("#timesheetsTableBody tr:has-text('Ada Obi') button:has-text('Correct')")
    rows = adm.query_selector_all("#timesheetsTableBody tr")
    expect(now_shift["start_time"] in rows[0].inner_text() and later.strftime("%H:%M") in rows[1].inner_text(), "same-day shifts listed in start-time order")
    rows[0].query_selector("button:has-text('Correct')").click()
    expect("Amsterdam time (Europe/Amsterdam)" in adm.inner_text("#adjustTzHint"), "correction panel names the site's timezone")
    expect(adm.input_value("#adjustIn")[11:] in [(ams_now - dt.timedelta(minutes=m)).strftime("%H:%M") for m in (0, 1, 2)],
           "correction pre-filled with the clock-in in Amsterdam time")
    start = dt.datetime.fromisoformat(f"{now_shift['date']}T{now_shift['start_time']}")
    adm.fill("#adjustIn", start.strftime("%Y-%m-%dT%H:%M")); adm.fill("#adjustOut", (start + dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
    adm.fill("#adjustBreak", "0"); adm.fill("#adjustNote", "Arrived on time, tablet was slow")
    adm.click("button:has-text('Save correction')"); ok(adm, "#timesheetStatus", "corrected")
    adm.wait_for_selector("#timesheetsTableBody tr:has-text('Arrived on time')")
    row = adm.inner_text("#timesheetsTableBody tr:has-text('Arrived on time')")
    expect("2h" in row and "min late" not in row and "early" not in row, "corrected to on-time: 2h worked, no lateness")

    # Changing a location's timezone from the table
    adm.select_option("#locationsTableBody tr:has-text('Amsterdam') select", "Europe/London")
    ok(adm, "#locationsStatus", "Location updated")
    expect(call("ADMIN", "GET", "/locations")[1]["locations"][0]["timezone"] == "Europe/London", "location timezone changed from the table")
    if os.environ.get("SCREENSHOTS"):
        ada.query_selector("#clockCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "clock_card.png"))
        ada.query_selector("#shiftFormCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "shift_form.png"))
        adm.query_selector("#timesheetsCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "timesheets.png"))
        adm.query_selector("#locationsCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "locations.png"))
    b.close()
finish(errors)
