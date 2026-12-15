"""Browser test - run with:  python3 tests/ui/test_ui_approvals.py"""
# End-to-end UI check: the real frontend runs in Chrome, and its API calls are
# answered by the real Lambda code (with in-memory fake AWS).
import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _setup import FRONT, launch_browser, expect, finish, shift_now, slow_network
import boto3, app
from playwright.sync_api import sync_playwright

T = boto3._res.t; C = boto3._cog
C.users["ADMIN"] = {"enabled": True, "groups": ["ADMIN"]}
T.put_item({"PK": "ORG#demo", "SK": "STAFF#ADMIN", "StaffId": "ADMIN", "OrgId": "demo", "FullName": "Pat Olusola", "Role": "ADMIN", "IsActive": True})
USERS = {"admin-token": {"cognito:username": "ADMIN", "custom:org_id": "demo", "cognito:groups": "[ADMIN]"},
         "ada-token": {"cognito:username": "S001", "custom:org_id": "demo", "cognito:groups": "[STAFF]"}}
def call(method, path, token, body=None, query=None):
    e = {"requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": USERS[token]}}},
         "rawPath": path, "body": json.dumps(body) if body else None, "queryStringParameters": query}
    return app.lambda_handler(e, None)
call("POST", "/volunteers", "admin-token", {"email": "test@example.com", "staff_id": "S001", "full_name": "Ada Obi", "job_title": "Nurse", "password": "Password123"})
call("POST", "/volunteers", "admin-token", {"email": "test@example.com", "staff_id": "S002", "full_name": "<img src=x onerror=alert(1)>", "job_title": "Porter", "password": "Password123"})

def handler(route, request):
    from urllib.parse import urlparse, parse_qs
    u = urlparse(request.url)
    token = request.headers.get("authorization", "").replace("Bearer ", "")
    q = {k: v[0] for k, v in parse_qs(u.query).items()} or None
    r = call(request.method, u.path, token, json.loads(request.post_data) if request.post_data else None, q)
    route.fulfill(status=r["statusCode"], body=r["body"], headers={"Content-Type": "application/json", "Access-Control-Allow-Origin": "*"})

def static(route, request):
    from urllib.parse import urlparse
    path = urlparse(request.url).path.lstrip("/") or "index.html"
    if path == "config.js":
        return route.fulfill(body="window.APP_CONFIG={API_URL:'https://api.test',COGNITO_DOMAIN:'https://auth.test',COGNITO_CLIENT_ID:'x',REDIRECT_URI:'https://app.test/'};", content_type="application/javascript")
    ctype = {"html": "text/html", "js": "application/javascript", "css": "text/css"}[path.rsplit(".", 1)[1]]
    route.fulfill(body=open(os.path.join(FRONT, path)).read(), content_type=ctype)

with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(token):
        ctx = b.new_context(viewport={"width": 900, "height": 1400})
        ctx.route("https://app.test/**", static); ctx.route("https://api.test/**", handler)
        pg = ctx.new_page()
        slow_network(pg)
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept(email_prompt[0] if "Email address" in d.message else "Fully staffed that day") if d.type == "prompt" else d.accept()))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(f"sessionStorage.setItem('id_token', '{token}')")
        pg.goto("https://app.test/"); pg.wait_for_selector("#welcomeTitle:has-text('Welcome')")
        return pg
    dialogs, errors = [], []
    email_prompt = [""]

    # Staff logs two shifts
    ada = page_for("ada-token")
    for d, t in [("2026-12-01", ("07:00", "15:00")), ("2026-12-02", ("22:00", "06:00"))]:
        ada.fill("#shiftDate", d); ada.fill("#shiftStart", t[0]); ada.fill("#shiftEnd", t[1]); ada.click("#saveShiftBtn")
        ada.wait_for_selector("#shiftStatus.success")
    expect("approved once" in ada.inner_text("#shiftStatus"), "staff shift request is sent for approval")
    ada.fill("#shiftDate", "2026-12-01"); ada.fill("#shiftStart", "14:00"); ada.fill("#shiftEnd", "18:00"); ada.click("#saveShiftBtn")
    ada.wait_for_selector("#shiftStatus.error"); expect("already has" in ada.inner_text("#shiftStatus"), "double-booking is refused")
    # staff edits one: change hours to 6
    ada.click("#shiftsTableBody tr:has-text('2026-12-02') button:has-text('Edit')")
    expect(ada.inner_text("#shiftFormTitle").startswith("Edit shift"), "Edit opens the shift form")
    expect(ada.inner_text("#shiftLength") == "8h, ends next day", "form shows length of an overnight shift")
    ada.fill("#shiftEnd", "04:00"); ada.click("#saveShiftBtn"); ada.wait_for_selector("#shiftStatus.success:has-text('updated')")
    ada.wait_for_selector("#shiftsTableBody tr:has-text('22:00–04:00 (overnight)')")
    expect(ada.query_selector("#shiftsTableBody tr:has-text('22:00–04:00 (overnight)'):has-text('6')") is not None, "edited overnight shift shows new times and 6 hours")
    ada.wait_for_timeout(300)

    # Admin approves one, rejects the other, adds one for the XSS-named staff
    adm = page_for("admin-token")
    adm.wait_for_selector("#pendingTableBody tr:has-text('2026-12-01')")
    expect(adm.inner_text("#pendingCount") == "2", "admin sees 2 pending requests")
    adm.click("#pendingTableBody tr:has-text('2026-12-01') button:has-text('Approve')"); adm.wait_for_selector("#pendingStatus.success")
    adm.wait_for_timeout(300)
    adm.click("#pendingTableBody tr:has-text('2026-12-02') button:has-text('Reject')"); adm.wait_for_selector("#pendingStatus.success")
    adm.fill("#shiftStaffId", "S002"); adm.fill("#shiftDate", "2026-12-03"); adm.fill("#shiftStart", "09:00"); adm.fill("#shiftEnd", "16:00"); adm.click("#saveShiftBtn")
    adm.wait_for_selector("#shiftStatus.success"); adm.wait_for_timeout(300)

    ada.reload(); ada.wait_for_selector("#shiftsTableBody tr:has-text('Rejected')"); ada.wait_for_timeout(300)
    expect(ada.query_selector("#shiftsTableBody tr:has-text('Fully staffed that day')") is not None, "staff sees the rejection reason")
    # --- staff emails: add staff through the form, then set the admin's own email
    adm.fill("#staffId", "S003"); adm.fill("#staffName", "Chidi Eze"); adm.fill("#staffJobTitle", "Chef")
    adm.click("#addStaffBtn") if adm.query_selector("#addStaffBtn") else adm.click("button:has-text('Register Staff')")
    adm.wait_for_selector("#staffStatus.error"); expect("email" in adm.inner_text("#staffStatus"), "email is required for new staff")
    adm.fill("#staffEmail", "pat+chidi@gmail.com"); adm.fill("#staffPassword", "Password123")
    adm.click("button:has-text('Register Staff')"); adm.wait_for_selector("#staffStatus.success")
    adm.wait_for_selector("#staffTableBody tr:has-text('pat+chidi@gmail.com')")
    email_prompt[0] = "pat@gmail.com"
    adm.click("#staffTableBody tr:has-text('Pat Olusola') button:has-text('Add email')")
    adm.wait_for_selector("#staffTableBody tr:has-text('pat@gmail.com') button:has-text('Change email')")
    adm.wait_for_timeout(300)
    expect(adm.query_selector("#staffTableBody tr:has-text('<img src=x onerror=alert(1)>')") is not None, "HTML in a name is shown as plain text")
    expect(not any(m == "1" for m in dialogs), "no script injected through a staff name ran (XSS)")
    b.close()
finish(errors)
