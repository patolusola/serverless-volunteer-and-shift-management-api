"""Runs every test suite and exits non-zero if anything fails.

    python3 tests/run_tests.py          # backend tests + frontend syntax check
    python3 tests/run_tests.py --ui     # ...plus the browser tests (needs: pip install playwright
                                        #    and: python3 -m playwright install chromium)

No AWS account is needed: the tests use in-memory stand-ins for DynamoDB,
Cognito and SES (tests/fake_aws).
"""
import glob
import os
import shutil
import subprocess
import sys
import time

TESTS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(TESTS)


def run(name, cmd):
    start = time.time()
    result = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True)
    output = result.stdout + result.stderr
    passed = output.count("\nPASS ") + output.startswith("PASS ")
    status = "ok  " if result.returncode == 0 else "FAIL"
    print(f"[{status}] {name}  ({passed} checks, {time.time() - start:.1f}s)")
    if result.returncode != 0:
        # Show the failing checks (or the whole output if it crashed)
        failing = [l for l in output.splitlines() if l.startswith("FAIL ")]
        print("\n".join(failing) if failing else output)
    return result.returncode == 0


def main():
    with_ui = "--ui" in sys.argv[1:]
    results = [
        run("API tests", [sys.executable, os.path.join(TESTS, "api", "test_api.py")]),
        run("Email notifier tests", [sys.executable, os.path.join(TESTS, "notifier", "test_notifier.py")]),
        run("API routes match API Gateway", [sys.executable, os.path.join(TESTS, "test_routes.py")]),
    ]

    node = shutil.which("node")
    for js in sorted(glob.glob(os.path.join(REPO, "frontend", "*.js"))):
        if node:
            results.append(run(f"JavaScript syntax: frontend/{os.path.basename(js)}", [node, "--check", js]))

    if with_ui:
        for test in sorted(glob.glob(os.path.join(TESTS, "ui", "test_ui_*.py"))):
            results.append(run(f"Browser: {os.path.basename(test)}", [sys.executable, test]))

    failed = results.count(False)
    print(f"\n{len(results) - failed} of {len(results)} suites passed.")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
