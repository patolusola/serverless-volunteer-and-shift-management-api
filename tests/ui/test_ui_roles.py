"""Browser test - run with:  python3 tests/ui/test_ui_roles.py"""
import json, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _setup import FRONT, launch_browser, expect, finish, shift_now, slow_network
import boto3, app
from playwright.sync_api import sync_playwright
from urllib.parse import urlparse, parse_qs

T = boto3._res.t; C = boto3._cog
C.users["ADMIN"] = {"enabled": True, "groups": ["ADMIN"], "attrs": {}}
T.put_item({"PK": "ORG#demo", "SK": "STAFF#ADMIN", "Type": "STAFF", "StaffId": "ADMIN", "OrgId": "demo", "FullName": "Pat Olusola", "Role": "ADMIN", "IsActive": True, "Email": "stev76@gmail.com"})

def handler(route, request):
    u = urlparse(request.url)
    user = request.headers.get("authorization", "").replace("Bearer ", "")
    claims = {"cognito:username": user, "custom:org_id": "demo"}
    e = {"requestContext": {"http": {"method": request.method}, "authorizer": {"jwt": {"claims": claims}}},
         "rawPath": u.path, "body": request.post_data, "queryStringParameters": {k: v[0] for k, v in parse_qs(u.query).items()} or None}
    r = app.lambda_handler(e, None)
    route.fulfill(status=r["statusCode"], body=r["body"], headers={"Content-Type": "application/json"})

def static(route, request):
    path = urlparse(request.url).path.lstrip("/") or "index.html"
    if path == "config.js":
        return route.fulfill(body="window.APP_CONFIG={API_URL:'https://api.test',COGNITO_DOMAIN:'https://auth.test',COGNITO_CLIENT_ID:'x',REDIRECT_URI:'https://app.test/'};", content_type="application/javascript")
    route.fulfill(body=open(os.path.join(FRONT, path)).read(), content_type={"html": "text/html", "js": "application/javascript", "css": "text/css"}[path.rsplit(".", 1)[1]])

errors, dialogs = [], []
with sync_playwright() as p:
    b = launch_browser(p)
    def page_for(user, answers=None):
        ctx = b.new_context(viewport={"width": 1100, "height": 1400})
        ctx.route("https://app.test/**", static); ctx.route("https://api.test/**", handler)
        pg = ctx.new_page()
        slow_network(pg)
        pg.on("dialog", lambda d: (dialogs.append(d.message), d.accept((answers or {}).get("prompt", "")) if d.type == "prompt" else d.accept()))
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(f"sessionStorage.setItem('id_token', '{user}')")
        pg.goto("https://app.test/"); pg.wait_for_selector("#welcomeTitle:has-text('Welcome')")
        return pg
    def ok(pg, sel, text=None):
        # Wait for a success message - and, if given, for that specific message,
        # so an earlier green message isn't mistaken for this one.
        pg.wait_for_selector(f"{sel}.success" + (f":has-text('{text}')" if text else ""), timeout=10000)
        return pg.inner_text(sel)

    # ---- ADMIN: create two locations, a manager and staff through the UI
    adm = page_for("ADMIN")
    for name in ["Ikeja", "Lekki"]:
        adm.fill("#newLocationName", name); adm.click("button:has-text('Add location')"); ok(adm, "#locationsStatus")
        adm.wait_for_selector(f"#staffLocations label:has-text('{name}')")
    def add_staff(pg, sid, name, role, locs):
        pg.fill("#staffId", sid); pg.fill("#staffName", name); pg.fill("#staffJobTitle", "Nurse")
        pg.fill("#staffEmail", f"stev76+{sid.lower()}@gmail.com"); pg.fill("#staffPassword", "Password123")
        if role: pg.select_option("#staffRole", role)
        for l in locs: pg.check(f"#staffLocations label:has-text('{l}') input")
        pg.click("#saveStaffBtn"); expect("registered as" in ok(pg, "#staffStatus"), f"{sid} registered through the form")
    add_staff(adm, "MGR1", "Bola Manager", "MANAGER", ["Ikeja"])
    add_staff(adm, "S001", "Ada Obi", "STAFF", ["Ikeja"])
    add_staff(adm, "S002", "Chidi Eze", "STAFF", ["Lekki"])
    adm.wait_for_selector("#staffTableBody tr:has-text('Chidi Eze')")
    # admin edits Chidi to also work at Ikeja
    adm.click("#staffTableBody tr:has-text('Chidi Eze') button:has-text('Edit')")
    expect(adm.inner_text("#staffFormTitle").startswith("Edit Chidi Eze") and adm.is_hidden("#staffEmail"), "admin edit form opens (email/password hidden)")
    adm.check("#staffLocations label:has-text('Ikeja') input"); adm.click("#saveStaffBtn"); ok(adm, "#staffStatus")
    adm.wait_for_selector("#staffTableBody tr:has-text('Chidi Eze'):has-text('Ikeja, Lekki'), #staffTableBody tr:has-text('Chidi Eze'):has-text('Lekki, Ikeja')")

    # ---- STAFF: requests shifts
    ada = page_for("S001")
    expect([o.inner_text() for o in ada.query_selector_all("#shiftLocation option")] == ["Ikeja"], "staff can only pick their own location")
    ada.fill("#shiftDate", "2026-12-07"); ada.click("#saveShiftBtn"); ok(ada, "#shiftStatus")
    chidi = page_for("S002")
    chidi.select_option("#shiftLocation", label="Lekki")
    chidi.fill("#shiftDate", "2026-12-07"); chidi.fill("#shiftStart", "22:00"); chidi.fill("#shiftEnd", "08:00"); chidi.click("#saveShiftBtn"); ok(chidi, "#shiftStatus")
    expect(not any(chidi.is_visible(c) for c in ["#pendingCard", "#locationsCard", "#staffFormCard", "#rosterCard"]), "staff see no admin/manager panels")

    # ---- MANAGER: sees only Ikeja; approves Ada; can't see Chidi's Lekki shift; adds a staff member
    mgr = page_for("MGR1", {"prompt": ""})
    expect({c: mgr.is_visible(c) for c in ["#pendingCard", "#locationsCard", "#staffFormCard", "#rosterCard"]} == {"#pendingCard": True, "#locationsCard": False, "#staffFormCard": True, "#rosterCard": True}, "manager sees approvals, staff form and roster, but not locations")
    expect([o.get_attribute("value") for o in mgr.query_selector_all("#staffRole option") if not o.evaluate("o => o.hidden")] == ["STAFF"], "managers can only add Staff")
    mgr.wait_for_selector("#pendingTableBody tr:has-text('Ada Obi')")
    expect(mgr.query_selector("#pendingTableBody tr:has-text('Chidi Eze')") is None, "manager doesn't see the other location's request")
    mgr.click("#pendingTableBody tr:has-text('Ada Obi') button:has-text('Approve')"); expect("approved" in ok(mgr, "#pendingStatus"), "manager approves a request at their location")
    add_staff(mgr, "S003", "Dayo New", None, ["Ikeja"])
    mgr.wait_for_selector("#staffTableBody tr:has-text('Dayo New')")
    expect(sorted(r.inner_text().split("\t")[0] for r in mgr.query_selector_all("#staffTableBody tr")) == ["MGR1", "S001", "S002", "S003"], "manager roster = self + staff at their location")
    # manager schedules Dayo directly
    mgr.fill("#shiftStaffId", "S003"); mgr.fill("#shiftDate", "2026-12-08"); mgr.fill("#shiftStart", "08:00"); mgr.fill("#shiftEnd", "14:00"); mgr.click("#saveShiftBtn"); expect("approved" in ok(mgr, "#shiftStatus"), "manager-scheduled shift is approved straight away")
    mgr.wait_for_timeout(400)

    adm.reload(); adm.wait_for_selector("#shiftsTableBody tr:has-text('Dayo New')"); adm.wait_for_timeout(400)
    adm.select_option("#shiftsLocationFilter", label="Lekki")
    expect([r.inner_text().split("\t")[1] for r in adm.query_selector_all("#shiftsTableBody tr")] == ["Chidi Eze"], "admin location filter works")
    adm.select_option("#shiftsLocationFilter", label="All locations")
    chidi.reload(); chidi.wait_for_timeout(500)
    b.close()
finish(errors)
