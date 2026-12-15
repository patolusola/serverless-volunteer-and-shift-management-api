"""Browser test - run with:  python3 tests/ui/test_ui_availability.py

Availability: staff set a weekly pattern and a one-off date; managers see it
on the rota and must confirm before scheduling outside it."""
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
today = dt.datetime.now(dt.timezone.utc).date()
MON = today - dt.timedelta(days=today.weekday())
day = lambda n: (MON + dt.timedelta(days=n)).isoformat()

errors, dialogs = [], []
confirm_answer = [True]
with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(user):
        ctx = b.new_context(viewport={"width": 1300, "height": 1400}, timezone_id="UTC")
        ctx.route("https://app.test/**", static); ctx.route("https://api.test/**", handler)
        pg = ctx.new_page()
        slow_network(pg)
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept("") if d.type == "prompt" else (d.accept() if confirm_answer[0] else d.dismiss())))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(f"sessionStorage.setItem('id_token', '{user}')")
        pg.goto("https://app.test/"); pg.wait_for_selector("#welcomeTitle:has-text('Welcome')")
        return pg
    def ok(pg, sel, text=None):
        pg.wait_for_selector(f"{sel}.success" + (f":has-text('{text}')" if text else ""), timeout=10000)
        return pg.inner_text(sel)
    def cell(pg, sid, n): return f"#rotaGrid .rota-cell[data-staff-id='{sid}'][data-date='{day(n)}']"
    def chips(pg, sid, n): return [c.inner_text().replace("\n", " ") for c in pg.query_selector_all(cell(pg, sid, n) + " .chip")]

    # Staff set their availability
    ada = page_for("S001")
    ada.wait_for_selector("#availDay6")
    ada.select_option("#availDay6", "UNAVAILABLE"); ada.fill("#availNote6", "Church")
    ada.select_option("#availDay5", "PARTIAL")
    expect(ada.is_visible("#availFrom5"), "choosing 'Available between' shows the times")
    ada.fill("#availFrom5", "09:00"); ada.fill("#availTo5", "14:00")
    ada.click("button:has-text('Save weekly availability')"); ok(ada, "#availStatus", "Weekly availability saved")
    ada.fill("#availDate", day(9)); ada.select_option("#availDateStatus", "UNAVAILABLE"); ada.fill("#availDateNote", "Exam")
    ada.click("button:has-text('Add date')"); ok(ada, "#availStatus", "saved")
    ada.wait_for_selector("#availDatesBody tr:has-text('Exam')")
    expect("Unavailable" in ada.inner_text("#availDatesBody"), "one-off date listed")
    ada.reload(); ada.wait_for_selector("#availDay6")
    expect(ada.input_value("#availDay6") == "UNAVAILABLE" and ada.input_value("#availNote6") == "Church" and ada.input_value("#availTo5") == "14:00", "pattern is saved and reloads")
    ada.wait_for_selector(cell(ada, "S001", 6) + ".unavailable")
    expect(True, "staff see their own unavailability on My Week")

    # Manager sees it on the rota
    mgr = page_for("MGR1")
    mgr.wait_for_selector(cell(mgr, "S001", 6) + ".unavailable")
    expect("Unavailable" in mgr.inner_text(cell(mgr, "S001", 6)), "rota shades unavailable days")
    expect(mgr.get_attribute(cell(mgr, "S001", 6) + " .avail-label", "title") == "Church", "the note shows on hover")
    expect("Avail. 09:00–14:00" in mgr.inner_text(cell(mgr, "S001", 5)), "partial availability labelled")

    # Scheduling on an unavailable day asks first: declining adds nothing
    confirm_answer[0] = False
    mgr.click(cell(mgr, "S001", 6)); mgr.click("#rotaPanel button:has-text('Add shift')")
    mgr.wait_for_function("document.getElementById('rotaStatus').className.trim() === 'status'")
    expect(any("unavailable on Sundays (Church). Schedule anyway?" in d for d in dialogs), "manager asked 'schedule anyway?'")
    expect(mgr.query_selector(cell(mgr, "S001", 6) + " .chip") is None, "declining adds nothing")
    # ...accepting adds it
    confirm_answer[0] = True
    mgr.click("#rotaPanel button:has-text('Add shift')"); ok(mgr, "#rotaStatus", "approved")
    mgr.wait_for_selector(cell(mgr, "S001", 6) + " .chip")
    expect(True, "confirming schedules the shift anyway")
    mgr.click(cell(mgr, "S001", 5)); mgr.fill("#rotaStart", "09:30"); mgr.fill("#rotaEnd", "13:30")
    n = len(dialogs)
    mgr.click("#rotaPanel button:has-text('Add shift')"); ok(mgr, "#rotaStatus", "approved")
    expect(len(dialogs) == n, "inside a partial window: no question asked")

    # Next week shows the one-off date
    mgr.click("#rotaCard button[title='Next week']")
    mgr.wait_for_selector(f"#rotaGrid .rota-cell[data-staff-id='S001'][data-date='{day(9)}'].unavailable")
    expect(True, "one-off date shown on the rota")

    ada.click("#availDatesBody button:has-text('Remove')"); ok(ada, "#availStatus", "Removed")
    ada.wait_for_selector("#availDatesBody:has-text('No specific dates')")
    expect(True, "one-off date removed")
    if os.environ.get("SCREENSHOTS"):
        ada.query_selector("#availabilityCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "availability_card.png"))
        mgr.click("#rotaCard button:has-text('This week')"); mgr.wait_for_selector(cell(mgr, "S001", 6) + " .chip")
        mgr.query_selector("#rotaCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "rota_availability.png"))
    b.close()
finish(errors)
