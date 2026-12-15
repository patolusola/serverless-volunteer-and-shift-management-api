"""Shared setup for the browser tests.

The real frontend (frontend/*.html, *.js, *.css) runs in headless Chromium.
Its API calls are answered by the real Lambda code (api/app.py) running
against in-memory fake AWS services, so no AWS account is needed.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
FRONT = os.path.join(REPO, "frontend")
sys.path.insert(0, os.path.join(REPO, "tests", "fake_aws"))
sys.path.insert(0, os.path.join(REPO, "api"))


def launch_browser(playwright):
    """Uses CHROME_PATH if set (e.g. a system Chrome), otherwise Playwright's own Chromium."""
    path = os.environ.get("CHROME_PATH")
    return playwright.chromium.launch(executable_path=path or None, args=["--no-sandbox"])


def expect(condition, message):
    if not condition:
        raise AssertionError(message)
    print("PASS", message)


def finish(errors):
    """Fail the test if the page threw any JavaScript errors."""
    if errors:
        print("JavaScript errors on the page:", errors)
        sys.exit(1)
    print("PASS no JavaScript errors on the page")


def shift_now(hours=8, tz="Europe/London"):
    """Date/start/end for a shift that started 10 minutes ago (site-local time),
    so clock-in tests work whatever time of day they run."""
    import datetime as _dt
    from zoneinfo import ZoneInfo
    start = _dt.datetime.now(ZoneInfo(tz)) - _dt.timedelta(minutes=10)
    end = start + _dt.timedelta(hours=hours)
    return {"date": start.date().isoformat(), "start_time": start.strftime("%H:%M"), "end_time": end.strftime("%H:%M")}


# "Slow network" mode: SLOW_API=1 delays every API response in the browser by
# 400 ms. Tests that read the page before its data has arrived then fail every
# time instead of only on a fast machine.
SLOW_FETCH = """
(() => {
    const realFetch = window.fetch;
    window.fetch = async (...args) => {
        const res = await realFetch(...args);
        if (String(args[0]).startsWith('https://api.test')) await new Promise(r => setTimeout(r, 400));
        return res;
    };
})();
"""


def slow_network(page):
    if os.environ.get("SLOW_API"):
        page.add_init_script(SLOW_FETCH)
