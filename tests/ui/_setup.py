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
