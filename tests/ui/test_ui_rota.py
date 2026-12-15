"""Browser test - run with:  python3 tests/ui/test_ui_rota.py

Weekly rota: grid contents, click-to-add, drag to move (real drag and drop),
Ctrl-drop to copy, leave blocking, approving from the grid, staff view."""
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
L2 = call("ADMIN", "POST", "/locations", {"name": "Lekki"})[1]["location_id"]
for sid, name, role, locs in [("MGR1", "Bola Manager", "MANAGER", [L]), ("S001", "Ada Obi", "STAFF", [L]),
                              ("S002", "Chidi Eze", "STAFF", [L]), ("S003", "Dayo Lekki", "STAFF", [L2])]:
    call("ADMIN", "POST", "/volunteers", {"staff_id": sid, "full_name": name, "email": f"x+{sid}@gmail.com", "password": "Password123", "role": role, "location_ids": locs})
today = dt.datetime.now(dt.timezone.utc).date()      # browser runs in UTC
MON = today - dt.timedelta(days=today.weekday())
day = lambda n: (MON + dt.timedelta(days=n)).isoformat()
call("ADMIN", "POST", "/shifts/log", {"staff_id": "S001", "date": day(0), "start_time": "09:00", "end_time": "17:00", "location_id": L})
call("S002", "POST", "/shifts/log", {"date": day(1), "start_time": "12:00", "end_time": "18:00", "location_id": L})        # pending request
call("ADMIN", "POST", "/leave", {"staff_id": "S001", "leave_type": "HOLIDAY", "start_date": day(3), "end_date": day(3)})
call("ADMIN", "POST", "/shifts/log", {"staff_id": "S003", "date": day(2), "start_time": "08:00", "end_time": "12:00", "location_id": L2})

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
    mgr.wait_for_selector(cell(mgr, "S001", 0) + " .chip")
    names = [n.inner_text().split("\n")[0] for n in mgr.query_selector_all("#rotaGrid .rota-name")]
    expect(names == ["Ada Obi", "Bola Manager", "Chidi Eze"], "manager's rota shows the Ikeja staff only")
    expect(chips(mgr, "S001", 0) == ["09:00–17:00"], "Monday shift shown in Ada's row")
    expect(chips(mgr, "S001", 3) == ["Holiday"], "approved leave shown on the rota")
    expect("pending" in chips(mgr, "S002", 1)[0] and mgr.query_selector(cell(mgr, "S002", 1) + " .chip-pending"), "pending request shown in gold")
    expect("8h" in mgr.inner_text("#rotaGrid .rota-name:has-text('Ada Obi')"), "weekly hours per person")

    # Click an empty cell to add a shift
    mgr.click(cell(mgr, "S001", 2))
    expect("Add shift: Ada Obi" in mgr.inner_text("#rotaPanel"), "clicking an empty cell opens the add panel")
    mgr.fill("#rotaStart", "10:00"); mgr.fill("#rotaEnd", "14:00"); mgr.click("#rotaPanel button:has-text('Add shift')")
    ok(mgr, "#rotaStatus", "approved")
    mgr.wait_for_selector(cell(mgr, "S001", 2) + " .chip:has-text('10:00–14:00')")
    expect(True, "added shift appears in the grid")

    # Real drag and drop: Ada's Monday shift -> Chidi's Monday
    mgr.drag_and_drop(cell(mgr, "S001", 0) + " .chip", cell(mgr, "S002", 0))
    ok(mgr, "#rotaStatus", "Moved")
    mgr.wait_for_selector(cell(mgr, "S002", 0) + " .chip:has-text('09:00–17:00')")
    expect(chips(mgr, "S001", 0) == [], "dragging moves the shift to another person")

    # Ctrl-drop copies (dispatched with the Ctrl key held)
    mgr.evaluate("""([from, to]) => {
        const dt = new DataTransfer();
        document.querySelector(from).dispatchEvent(new DragEvent('dragstart', { dataTransfer: dt, bubbles: true }));
        document.querySelector(to).dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, ctrlKey: true }));
    }""", [cell(mgr, "S002", 0) + " .chip", cell(mgr, "S002", 4)])
    ok(mgr, "#rotaStatus", "Copied")
    mgr.wait_for_selector(cell(mgr, "S002", 4) + " .chip:has-text('09:00–17:00')")
    expect(chips(mgr, "S002", 0) == ["09:00–17:00"], "Ctrl-drop copies (original stays)")

    # Dropping onto a leave day is refused
    mgr.drag_and_drop(cell(mgr, "S001", 2) + " .chip", cell(mgr, "S001", 3))
    mgr.wait_for_selector("#rotaStatus.error")
    expect("approved holiday" in mgr.inner_text("#rotaStatus") and chips(mgr, "S001", 2) == ["10:00–14:00"], "can't drop a shift onto someone's leave")

    # Approve a pending request from the grid
    mgr.click(cell(mgr, "S002", 1) + " .chip")
    expect("pending" in mgr.inner_text("#rotaPanel"), "clicking a shift opens its panel")
    mgr.click("#rotaPanel button:has-text('Approve')"); ok(mgr, "#rotaStatus", "approved")
    mgr.wait_for_selector(cell(mgr, "S002", 1) + " .chip-approved")
    expect(True, "pending request approved from the rota")
    expect(mgr.inner_text("#rotaGrid .rota-foot >> nth=1") == "8h", "daily total hours in the footer")

    # Week navigation
    mgr.click("#rotaCard button[title='Next week']")
    mgr.wait_for_function(f"!document.querySelector(\"#rotaGrid .rota-cell[data-date='{day(0)}']\")")
    expect(mgr.query_selector("#rotaGrid .chip-approved") is None, "next week starts empty")
    mgr.click("#rotaCard button:has-text('This week')")
    mgr.wait_for_selector(cell(mgr, "S002", 0) + " .chip")

    # Repeat weekly: Ada, Sat + Sun, for 2 weeks
    mgr.click(cell(mgr, "S001", 5))
    mgr.check("#rotaRepeat")
    mgr.check("#rotaPanel .rota-weekday[value='6']")
    mgr.fill("#rotaWeeks", "2")
    if os.environ.get("SCREENSHOTS"):
        mgr.query_selector("#rotaPanel").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "rota_repeat_panel.png"))
    mgr.click("#rotaPanel button:has-text('Add shift')")
    msg = ok(mgr, "#rotaStatus", "created")
    expect("created 4 shift(s)" in msg, "repeat weekly: Sat+Sun x 2 weeks = 4 shifts")
    mgr.wait_for_selector(cell(mgr, "S001", 6) + " .chip")
    expect(chips(mgr, "S001", 5) == ["09:00–17:00"] and chips(mgr, "S001", 6) == ["09:00–17:00"], "repeated shifts appear this week")

    # Copy previous week into next week (Ada's Sat/Sun there already exist -> skipped)
    mgr.click("#rotaCard button[title='Next week']")
    mgr.wait_for_selector(f"#rotaGrid .rota-cell[data-date='{day(12)}'] .chip")
    mgr.click("#rotaCopyBtn")
    msg = ok(mgr, "#rotaStatus", "Copied")
    expect(any("Copy the approved shifts" in d for d in dialogs), "copy asks for confirmation first")
    expect("created 4 shift(s)" in msg and "Skipped 2" in msg, "copy week: 4 created, 2 clashing ones skipped and listed")
    mgr.wait_for_selector(f"#rotaGrid .rota-cell[data-staff-id='S002'][data-date='{day(7)}'] .chip")
    expect(True, "copied shifts appear in next week")
    mgr.click("#rotaCard button:has-text('This week')")
    mgr.wait_for_selector(cell(mgr, "S002", 0) + " .chip")

    # Admin: All locations shows Lekki staff too
    adm = page_for("ADMIN")
    adm.wait_for_selector(cell(adm, "S003", 2) + " .chip")   # names arrive before shifts
    expect("Lekki" in adm.inner_text(cell(adm, "S003", 2)), "admin's All-locations view labels each shift's location")

    # Staff: read-only, own row only
    ada = page_for("S001")
    ada.wait_for_selector("#rotaGrid .rota-name")
    expect(ada.inner_text("#rotaTitle") == "My Week" and len(ada.query_selector_all("#rotaGrid .rota-name")) == 1, "staff see only their own week")
    expect(ada.query_selector("#rotaGrid .chip[draggable='true']") is None, "staff can't drag shifts")
    ada.click(cell(ada, "S001", 4))   # an empty day
    expect(ada.is_hidden("#rotaPanel"), "staff can't add shifts from the rota")
    ada.click(cell(ada, "S001", 5) + " .chip")
    expect(ada.is_visible("#rotaPanel") and ada.query_selector("#rotaPanel button:has-text('Save times')") is None,
           "staff can open their shift's details, read-only")
    if os.environ.get("SCREENSHOTS"):
        mgr.query_selector("#rotaCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "rota_manager.png"))
        ada.query_selector("#rotaCard").screenshot(path=os.path.join(os.environ["SCREENSHOTS"], "rota_staff.png"))
    b.close()
finish(errors)
