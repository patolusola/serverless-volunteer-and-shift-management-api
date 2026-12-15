"""Browser test - run with:  python3 tests/ui/test_ui_leave.py

Leave: request, balance, approval that cancels a clashing shift, blocking,
allowance, timesheet + CSV, cancelling."""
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

L = call("ADMIN", "POST", "/locations", {"name": "Ikeja"})[1]["location_id"]
for sid, name, role in [("MGR1", "Bola Manager", "MANAGER"), ("S001", "Ada Obi", "STAFF")]:
    call("ADMIN", "POST", "/volunteers", {"staff_id": sid, "full_name": name, "email": f"x+{sid}@gmail.com", "password": "Password123", "role": role, "location_ids": [L]})
D = dt.date.today() + dt.timedelta(days=30)
if (D - dt.timedelta(days=1)).year != (D + dt.timedelta(days=1)).year:
    D += dt.timedelta(days=3)          # keep the 3 days inside one year
D0, D2 = D - dt.timedelta(days=1), D + dt.timedelta(days=1)
THIS_YEAR = D.year == dt.date.today().year   # the roster shows this year's balance
_, b = call("ADMIN", "POST", "/shifts/log", {"staff_id": "S001", "date": D.isoformat(), "start_time": "09:00", "end_time": "17:00", "location_id": L})
SHIFT = b["shift_id"]

errors, dialogs = [], []
with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(user):
        ctx = b.new_context(viewport={"width": 1250, "height": 1400}, timezone_id="UTC", accept_downloads=True)
        ctx.route("https://app.test/**", static); ctx.route("https://api.test/**", handler)
        pg = ctx.new_page()
        slow_network(pg)
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept("") if d.type == "prompt" else d.accept()))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(f"sessionStorage.setItem('id_token', '{user}')")
        pg.goto("https://app.test/"); pg.wait_for_selector("#welcomeTitle:has-text('Welcome')")
        return pg
    def ok(pg, sel, text=None):
        pg.wait_for_selector(f"{sel}.success" + (f":has-text('{text}')" if text else ""), timeout=10000)
        return pg.inner_text(sel)

    # Staff: balance, half-day rules, request holiday over a day with a shift
    ada = page_for("S001")
    expect("28 days left" in ada.inner_text("#holidayBalance"), "staff see their holiday balance (28 days)")
    ada.fill("#leaveStart", D0.isoformat()); ada.fill("#leaveEnd", D2.isoformat())
    expect(ada.is_disabled("#leaveHalf") and ada.inner_text("#leaveLength") == "3 days", "range: 3 days, half day not allowed")
    ada.fill("#leaveEnd", D0.isoformat())
    expect(ada.is_enabled("#leaveHalf"), "single date: half day allowed")
    ada.check("#leaveHalf"); expect(ada.inner_text("#leaveLength") == "½ day", "half day shows ½ day")
    ada.uncheck("#leaveHalf"); ada.fill("#leaveEnd", D2.isoformat())
    ada.fill("#leaveNote", "Family wedding"); ada.click("button:has-text('Request leave')")
    msg = ok(ada, "#leaveStatus", "sent for approval")
    expect("1 shift(s)" in msg, "staff warned they have a shift in that period")
    ada.wait_for_selector("#holidayBalance:has-text('waiting for approval')")
    year_line = next(l for l in ada.inner_text("#holidayBalance").splitlines() if f"in {D.year}" in l)
    expect("25 days left" in year_line and "3 days waiting" in year_line, f"{D.year} balance counts the pending request")
    ada.wait_for_selector("#leaveTableBody tr:has-text('Pending'):has-text('Family wedding')")   # the list loads separately from the balance
    expect(True, "request listed as Pending")
    expect(ada.is_hidden("#pendingCard") and ada.is_hidden("#leaveStaffIdWrap"), "staff can't approve or add leave for others")

    # Manager approves; the clashing shift is cancelled after confirming
    mgr = page_for("MGR1")
    mgr.wait_for_selector("#leavePendingBody tr:has-text('Ada Obi')")
    expect(mgr.inner_text("#leavePendingCount") == "1" and mgr.inner_text("#pendingTotal") == "1", "manager sees 1 leave request waiting")
    mgr.click("#leavePendingBody tr:has-text('Ada Obi') button:has-text('Approve')")
    msg = ok(mgr, "#pendingStatus", "approved")
    expect(any("1 shift(s) during this leave" in d and "Approve and cancel" in d for d in dialogs), "manager asked before shifts are cancelled")
    expect("1 shift(s) in that period were cancelled" in msg, "approval reports the cancelled shift")
    mgr.wait_for_selector("#shiftsTableBody tr:has-text('Ada Obi'):has-text('Cancelled')")
    expect("approved holiday" in mgr.inner_text("#shiftsTableBody tr:has-text('Ada Obi')"), "cancelled shift says why")

    # Approved leave blocks scheduling
    mgr.fill("#shiftStaffId", "S001"); mgr.fill("#shiftDate", D.isoformat()); mgr.click("#saveShiftBtn")
    mgr.wait_for_selector("#shiftStatus.error")
    expect("on approved holiday" in mgr.inner_text("#shiftStatus"), "can't schedule someone on approved leave")

    # Admin: roster balance, change allowance
    adm = page_for("ADMIN")
    adm.wait_for_selector(f"#staffTableBody tr:has-text('Ada Obi'):has-text('{25 if THIS_YEAR else 28} days left')")
    adm.click("#staffTableBody tr:has-text('Ada Obi') button:has-text('Edit')")
    expect(adm.is_visible("#staffAllowance") and adm.input_value("#staffAllowance") == "28", "edit form shows the holiday allowance")
    adm.fill("#staffAllowance", "30"); adm.click("#saveStaffBtn"); ok(adm, "#staffStatus", "Updated")
    adm.wait_for_selector(f"#staffTableBody tr:has-text('Ada Obi'):has-text('{27 if THIS_YEAR else 30} days left')")
    expect("of 30 days" in adm.inner_text("#staffTableBody tr:has-text('Ada Obi')"), "allowance change updates the balance")

    # Admin: timesheet shows leave; CSV has a row per leave day
    adm.fill("#tsFrom", D0.isoformat()); adm.fill("#tsTo", D2.isoformat()); adm.click("#timesheetsCard button:has-text('Show')")
    adm.wait_for_selector("#tsLeaveBody tr:has-text('Ada Obi')")
    expect("Holiday" in adm.inner_text("#tsLeaveBody") and "3 days" in adm.inner_text("#tsLeaveBody"), "timesheet lists approved leave")
    with adm.expect_download() as d: adm.click("button:has-text('Export CSV')")
    rows = [l for l in open(d.value.path(), encoding="utf-8-sig").read().splitlines() if "Leave: Holiday" in l]
    expect(len(rows) == 3 and all("LEAVE APPROVED" in r for r in rows), "CSV has one row per leave day")

    # Staff cancels their future leave; balance goes back
    ada.reload(); ada.wait_for_selector("#leaveTableBody tr:has-text('Approved') button:has-text('Cancel')")
    ada.click("#leaveTableBody tr:has-text('Approved') button:has-text('Cancel')"); ok(ada, "#leaveStatus", "cancelled")
    # wait until the balance has really refreshed: exactly one year line, showing 30 days
    ada.wait_for_function("(document.getElementById('holidayBalance').textContent.match(/days left/g) || []).length === 1 && document.getElementById('holidayBalance').textContent.includes('30 days left')")
    expect(ada.inner_text("#holidayBalance").count("days left") == 1, "cancelling leave restores the balance (30 days, next-year line gone)")
    if os.environ.get("SCREENSHOTS"):
        mgr.reload(); mgr.wait_for_selector("#leaveTableBody tr")
        mgr.query_selector("#leaveCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "leave_card_manager.png"))
        ada.query_selector("#leaveCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "leave_card_staff.png"))
    b.close()
finish(errors)
