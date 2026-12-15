"""Browser test - run with:  python3 tests/ui/test_ui_open.py

Open shifts: post, see on the rota, claim, approve/reject, first come first
served, cancel."""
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
D1, D2 = today + dt.timedelta(days=1), today + dt.timedelta(days=2)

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

    def open_row(pg, d): return f"#openBody tr:has-text('{dt.date.fromisoformat(d).strftime('%-d')}')"
    mgr = page_for("MGR1")
    mgr.wait_for_selector("#openPostWrap:not(.hidden)")
    mgr.fill("#openDate", D1.isoformat()); mgr.fill("#openSlots", "2"); mgr.fill("#openNote", "Stock-take")
    mgr.click("button:has-text('Post open shift')")
    expect("2 staff member(s) notified" in ok(mgr, "#openStatus", "posted"), "manager posts an open shift; 2 staff notified")
    mgr.wait_for_selector("#openBody tr:has-text('0/2 filled')")
    if D1 > MON + dt.timedelta(days=6):
        mgr.click("#rotaCard button[title='Next week']")
    mgr.wait_for_selector("#rotaGrid .chip-open")
    expect("0/2 filled" in mgr.inner_text("#rotaGrid .chip-open") and "Open shifts" in mgr.inner_text("#rotaGrid .open-row"), "rota shows the unfilled shift in an Open shifts row")

    ada = page_for("S001"); chidi = page_for("S002")
    for pg in (ada, chidi):
        pg.wait_for_selector("#openBody button:has-text('Claim')")
        expect(pg.is_hidden("#openPostWrap") and "Stock-take" in pg.inner_text("#openBody"), "staff see the open shift (and its note), can't post")
        pg.click("#openBody button:has-text('Claim')"); ok(pg, "#openStatus", "Claim sent")
    ada.wait_for_selector("#openBody tr:has-text('Claim pending') button:has-text('Withdraw')")
    expect(True, "claim shows as pending, with Withdraw")

    mgr.reload(); mgr.wait_for_selector("#claimPendingBody tr:has-text('Ada Obi')")
    expect(mgr.inner_text("#claimPendingCount") == "2" and mgr.inner_text("#pendingTotal") == "2", "2 claims waiting in Pending Approvals")
    mgr.click("#claimPendingBody tr:has-text('Ada Obi') button:has-text('Approve')")
    expect("Ada Obi gets the shift" in ok(mgr, "#pendingStatus", "gets the shift"), "approve a claim")
    mgr.wait_for_selector("#claimPendingBody tr:has-text('Chidi Eze')")
    mgr.click("#claimPendingBody tr:has-text('Chidi Eze') button:has-text('Reject')"); ok(mgr, "#pendingStatus", "rejected")
    mgr.wait_for_selector("#claimPendingBody:has-text('No claims waiting')")
    expect("1/2 filled" in mgr.inner_text("#openBody"), "1 of 2 places filled")

    ada.reload(); ada.wait_for_selector("#openBody tr:has-text(\"It's yours\")")
    expect(ada.query_selector(f"#shiftsTableBody tr:has-text('{D1.isoformat()}')") is not None, "approved claim becomes a real shift for the staff member")
    chidi.reload(); chidi.wait_for_selector("#openBody tr:has-text('Not this time')")
    expect(True, "rejected claimant sees 'Not this time'")

    # First come, first served
    mgr.fill("#openDate", D2.isoformat()); mgr.fill("#openSlots", "1"); mgr.check("#openAuto"); mgr.fill("#openStart", "12:00"); mgr.fill("#openEnd", "16:00")
    mgr.click("button:has-text('Post open shift')"); ok(mgr, "#openStatus", "posted")
    chidi.reload(); chidi.wait_for_selector("#openBody tr:has-text('First come') button:has-text('Claim')")
    chidi.click("#openBody tr:has-text('First come') button:has-text('Claim')")
    expect("It's yours" in ok(chidi, "#openStatus", "yours"), "first come, first served: instantly yours")
    ada.reload(); ada.wait_for_selector("#openBody tr")
    expect(ada.query_selector("#openBody tr:has-text('First come')") is None, "filled shift disappears for others")
    mgr.reload(); mgr.wait_for_selector("#openBody tr:has-text('First come'):has-text('Filled')")
    expect(True, "manager sees it as Filled")

    # Cancel an open shift
    mgr.fill("#openDate", D2.isoformat()); mgr.uncheck("#openAuto"); mgr.fill("#openStart", "18:00"); mgr.fill("#openEnd", "22:00"); mgr.fill("#openSlots", "1")
    mgr.click("button:has-text('Post open shift')"); ok(mgr, "#openStatus", "posted")
    mgr.wait_for_selector("#openBody tr:has-text('18:00') button:has-text('Cancel')")
    mgr.click("#openBody tr:has-text('18:00') button:has-text('Cancel')"); ok(mgr, "#openStatus", "cancelled")
    mgr.wait_for_selector("#openBody tr:has-text('18:00'):has-text('Cancelled')")
    expect(True, "manager cancels an open shift")
    if os.environ.get("SCREENSHOTS"):
        mgr.query_selector("#openCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "open_manager.png"))
        ada.query_selector("#openCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "open_staff.png"))
    b.close()
finish(errors)
