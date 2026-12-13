"""Every route the Lambda handles must also exist in API Gateway (api_gateway.tf),
and vice versa. A route missing from API Gateway is rejected before it reaches
the Lambda, which the browser shows as "Failed to fetch".

Run:  python3 tests/test_routes.py
"""
import os
import re
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app_routes = set(" ".join(m) for m in re.findall(r'\("([A-Z]+)", "(/[a-z/]*)"\)', open(os.path.join(REPO, "api", "app.py")).read()))
tf = open(os.path.join(REPO, "api_gateway.tf")).read()
block = tf[tf.index("api_routes = ["):tf.index("]", tf.index("api_routes = ["))]
gateway_routes = set(re.findall(r'"([A-Z]+ /[a-z/]*)"', block))

fails = 0
for route in sorted(app_routes - gateway_routes):
    print(f"FAIL {route} is handled by api/app.py but missing from api_routes in api_gateway.tf")
    fails += 1
for route in sorted(gateway_routes - app_routes):
    print(f"FAIL {route} is in api_gateway.tf but api/app.py doesn't handle it")
    fails += 1
if not fails:
    print(f"PASS all {len(app_routes)} API routes exist in both api/app.py and api_gateway.tf")
sys.exit(1 if fails else 0)
