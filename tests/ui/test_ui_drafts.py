"""Browser test - run with:  python3 tests/ui/test_ui_drafts.py

Draft mode: drafts are invisible to staff, can be moved freely, and the
Publish week button makes them visible."""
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
for sid, name, role in [("MGR1", "Bola Manager", "MANAGER"), ("S001", "Ada Obi", "STAFF"), ("S002", "Chidi Eze", "STAFF")]:
    call("ADMIN", "POST", "/volunteers", {"staff_id": sid, "full_name": name, "email": f"x+{sid}@gmail.com", "password": "Password123", "role": role, "location_ids": [L]})
today = dt.datetime.now(dt.timezone.utc).date()
MON = today - dt.timedelta(days=today.weekday())
day = lambda n: (MON + dt.timedelta(days=n)).isoformat()

errors, dialogs = [], []
with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(user):
        ctx = b.new_context(viewport={"width": 1300, "height": 1400}, timezone_id="UTC")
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
    def cell(pg, sid, n): return f"#rotaGrid .rota-cell[data-staff-id='{sid}'][data-date='{day(n)}']"
    def chips(pg, sid, n): return [c.inner_text().replace("\n", " ") for c in pg.query_selector_all(cell(pg, sid, n) + " .chip")]

    mgr = page_for("MGR1")
    mgr.wait_for_selector("#rotaGrid .rota-name:has-text('Ada Obi')")
    expect(mgr.is_visible("#rotaDraftMode") and mgr.is_hidden("#rotaPublishBtn"), "Draft mode switch shown; no Publish button without drafts")
    mgr.check("#rotaDraftMode")

    # Add a draft for Ada (Mon) and a repeated draft for Chidi (Tue + Wed)
    mgr.click(cell(mgr, "S001", 0))
    expect("Add draft shift: Ada Obi" in mgr.inner_text("#rotaPanel"), "add panel says it's a draft")
    mgr.click("#rotaPanel button:has-text('Add shift')"); ok(mgr, "#rotaStatus", "Draft shift added")
    mgr.wait_for_selector(cell(mgr, "S001", 0) + " .chip-draft")
    mgr.click(cell(mgr, "S002", 1))
    mgr.check("#rotaRepeat"); mgr.check("#rotaPanel .rota-weekday[value='2']"); mgr.fill("#rotaWeeks", "1")
    mgr.click("#rotaPanel button:has-text('Add shift')"); ok(mgr, "#rotaStatus", "created 2")
    mgr.wait_for_selector(cell(mgr, "S002", 2) + " .chip-draft")
    expect(mgr.inner_text("#rotaPublishBtn") == "Publish week (3 drafts)", "Publish button counts the drafts")
    expect("draft" in mgr.inner_text(cell(mgr, "S001", 0)), "draft blocks are labelled")
    mgr.wait_for_selector("#shiftsTableBody .badge-draft")
    expect(len(mgr.query_selector_all("#shiftsTableBody .badge-draft")) == 3, "shifts table marks drafts")

    # Staff can't see drafts
    ada = page_for("S001")
    ada.wait_for_selector("#rotaGrid .rota-name")
    expect(ada.query_selector("#rotaGrid .chip") is None and "No shifts found" in ada.inner_text("#shiftsTableBody"), "staff see nothing while it's a draft")

    # Move the draft freely (no emails), still a draft
    mgr.drag_and_drop(cell(mgr, "S001", 0) + " .chip", cell(mgr, "S001", 3)); ok(mgr, "#rotaStatus", "Moved")
    mgr.wait_for_selector(cell(mgr, "S001", 3) + " .chip-draft")
    expect(True, "a moved draft stays a draft")

    # Publish
    mgr.click("#rotaPublishBtn")
    msg = ok(mgr, "#rotaStatus", "Published")
    expect(any("Publish the draft shifts" in d for d in dialogs), "publishing asks for confirmation")
    expect("Published 3 shift(s); 2 person(s) notified" in msg, "publish reports shifts and people")
    mgr.wait_for_function("document.getElementById('rotaPublishBtn').classList.contains('hidden')")
    expect(mgr.query_selector("#rotaGrid .chip-draft") is None, "no drafts left after publishing")

    ada.reload(); ada.wait_for_selector(cell(ada, "S001", 3) + " .chip")
    expect("09:00–17:00" in ada.inner_text(cell(ada, "S001", 3)), "staff see the shift once it's published")
    if os.environ.get("SCREENSHOTS"):
        mgr.uncheck("#rotaDraftMode")
        mgr.check("#rotaDraftMode"); mgr.click(cell(mgr, "S002", 4)); mgr.click("#rotaPanel button:has-text('Add shift')"); ok(mgr, "#rotaStatus", "Draft")
        mgr.wait_for_selector(cell(mgr, "S002", 4) + " .chip-draft")
        mgr.query_selector("#rotaCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "rota_drafts.png"))
    b.close()
finish(errors)
