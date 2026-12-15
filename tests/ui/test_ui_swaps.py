"""Browser test - run with:  python3 tests/ui/test_ui_swaps.py

Shift swaps: offer a swap from the shifts table, colleague accepts, manager
approves, shifts move; a give-away is declined; requester cancels."""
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
for sid, name, role in [("MGR1", "Bola Manager", "MANAGER"), ("S001", "Ada Obi", "STAFF"), ("S002", "Chidi Eze", "STAFF"), ("S003", "Dayo Ade", "STAFF")]:
    call("ADMIN", "POST", "/volunteers", {"staff_id": sid, "full_name": name, "email": f"x+{sid}@gmail.com", "password": "Password123", "role": role, "location_ids": [L]})
today = dt.datetime.now(dt.timezone.utc).date()
D1, D2, D3 = (today + dt.timedelta(days=n) for n in (3, 4, 5))
call("ADMIN", "POST", "/shifts/log", {"staff_id": "S001", "date": D1.isoformat(), "start_time": "09:00", "end_time": "17:00", "location_id": L})
call("ADMIN", "POST", "/shifts/log", {"staff_id": "S002", "date": D2.isoformat(), "start_time": "10:00", "end_time": "18:00", "location_id": L})
call("ADMIN", "POST", "/shifts/log", {"staff_id": "S001", "date": D3.isoformat(), "start_time": "07:00", "end_time": "11:00", "location_id": L})
def owner(d):
    return [i["StaffId"] for i in T.items.values() if i.get("Type") == "SHIFT" and i.get("Date") == d.isoformat()]

errors, dialogs = [], []
with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(user):
        ctx = b.new_context(viewport={"width": 1300, "height": 1400}, timezone_id="UTC")
        ctx.route("https://app.test/**", static); ctx.route("https://api.test/**", handler)
        pg = ctx.new_page()
        slow_network(pg)
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept("Short staffed") if d.type == "prompt" else d.accept()))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(f"sessionStorage.setItem('id_token', '{user}')")
        pg.goto("https://app.test/"); pg.wait_for_selector("#welcomeTitle:has-text('Welcome')")
        return pg
    def ok(pg, sel, text=None):
        pg.wait_for_selector(f"{sel}.success" + (f":has-text('{text}')" if text else ""), timeout=10000)
        return pg.inner_text(sel)
    def shift_row(d): return f"#shiftsTableBody tr:has-text('{d.isoformat()}')"

    ada = page_for("S001")
    ada.wait_for_selector(shift_row(D1) + " button:has-text('Swap')")
    expect(True, "Swap button on my own upcoming shift")
    ada.click(shift_row(D1) + " button:has-text('Swap')")
    ada.wait_for_selector("#swapPanel:not(.hidden) #swapColleague option", state="attached")
    expect("Ada Obi" not in ada.inner_text("#swapColleague") and "Chidi Eze" in ada.inner_text("#swapColleague"), "colleague list shows others at my location, not me")
    ada.select_option("#swapKind", "SWAP"); ada.select_option("#swapColleague", "S002")
    ada.wait_for_selector("#swapTheirWrap:not(.hidden)")
    expect("10:00" in ada.inner_text("#swapTheirShift"), "their upcoming shift is offered")
    ada.fill("#swapNote", "Dentist that day")
    ada.click("button:has-text('Send request')")
    ok(ada, "#swapStatus")
    ada.wait_for_selector("#swapBody tr:has-text('Waiting for Chidi Eze') button:has-text('Cancel')")
    expect(ada.is_hidden("#swapPanel"), "request sent; shows waiting for colleague, with Cancel")
    ada.wait_for_selector(shift_row(D3) + " button:has-text('Swap')")
    expect(ada.query_selector(shift_row(D1) + " button:has-text('Swap')") is None, "no second Swap button on a shift already in a request")

    chidi = page_for("S002")
    chidi.wait_for_selector("#swapBody tr:has-text('Dentist that day') button:has-text('Accept')")
    chidi.click("#swapBody button:has-text('Accept')"); ok(chidi, "#swapStatus")
    chidi.wait_for_selector("#swapBody tr:has-text('Waiting for a manager')")
    expect(True, "colleague accepts; now waiting for a manager")

    mgr = page_for("MGR1")
    mgr.wait_for_selector("#swapPendingBody tr:has-text('Ada Obi') button:has-text('Approve')")
    expect(mgr.inner_text("#swapPendingCount") == "1" and mgr.inner_text("#pendingTotal") == "1", "swap counted in Pending Approvals")
    mgr.click("#swapPendingBody button:has-text('Approve')"); ok(mgr, "#pendingStatus")
    mgr.wait_for_selector("#swapPendingBody:has-text('No swaps waiting')")
    expect(owner(D1) == ["S002"] and owner(D2) == ["S001"], "manager approves; the shifts change hands")
    ada.reload(); ada.wait_for_selector("#swapBody tr:has-text('Approved')")
    ada.wait_for_selector(shift_row(D2))
    expect(ada.query_selector(shift_row(D1)) is None, "requester sees Approved and their new shift")

    # Give-away, declined
    ada.click(shift_row(D3) + " button:has-text('Swap')")
    ada.wait_for_selector("#swapPanel:not(.hidden) #swapColleague option[value='S003']", state="attached")
    ada.select_option("#swapKind", "GIVE"); ada.select_option("#swapColleague", "S003")
    expect(ada.is_hidden("#swapTheirWrap"), "give-away doesn't ask for their shift")
    ada.click("button:has-text('Send request')"); ok(ada, "#swapStatus")
    dayo = page_for("S003")
    dayo.wait_for_selector("#swapBody tr:has-text('give away') button:has-text('Decline')")
    dayo.click("#swapBody button:has-text('Decline')"); ok(dayo, "#swapStatus")
    ada.reload(); ada.wait_for_selector("#swapBody tr:has-text('Declined')")
    expect(owner(D3) == ["S001"], "colleague declines a give-away; shift stays put")

    # Cancel
    ada.wait_for_selector(shift_row(D3) + " button:has-text('Swap')")
    ada.click(shift_row(D3) + " button:has-text('Swap')")
    ada.wait_for_selector("#swapPanel:not(.hidden) #swapColleague option[value='S002']", state="attached")
    ada.select_option("#swapColleague", "S002"); ada.select_option("#swapKind", "GIVE")
    ada.click("button:has-text('Send request')"); ok(ada, "#swapStatus")
    ada.wait_for_selector("#swapBody tr:has-text('Waiting for Chidi Eze') button:has-text('Cancel')")
    ada.click("#swapBody tr:has-text('Waiting for Chidi Eze') button:has-text('Cancel')"); ok(ada, "#swapStatus")
    ada.wait_for_selector("#swapBody tr:has-text('Cancelled')")
    expect(True, "requester cancels a request")
    if os.environ.get("SCREENSHOTS"):
        ada.query_selector("#swapCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "swaps.png"))
    b.close()
finish(errors)
