# Serverless Shift Management API

A multi-tenant shift management app for organisations, built serverless on AWS and deployed with Terraform and GitHub Actions.

## Architecture

```
Browser ──► CloudFront ──► S3 (static frontend: HTML/CSS/JS)
   │
   ├──► Cognito hosted sign-in (PKCE) ──► ID token (staff ID, org, role)
   │
   └──► API Gateway (HTTP API + JWT authorizer) ──► Lambda (Python 3.12) ──► DynamoDB
                                                         │                        │ stream
                                                         │                        ▼
                                                         │               Notifier Lambda ──► SES ──► email
                                                         │                        │
                                                         │                        └─ failures ──► SQS DLQ
                                                         └──► Cognito admin APIs (create/disable users)
```

| Layer | Service |
|---|---|
| Frontend hosting | S3 (private) + CloudFront with Origin Access Control |
| Sign-in | Amazon Cognito user pool, hosted sign-in page, authorization code + PKCE |
| API | API Gateway HTTP API, Cognito JWT authorizer on every route |
| Compute | AWS Lambda (Python 3.12) |
| Data | DynamoDB single-table design with one GSI, point-in-time recovery, streams |
| Notifications | DynamoDB Streams → Lambda → Amazon SES, with an SQS dead-letter queue |
| IaC / CI/CD | Terraform (S3 remote state), GitHub Actions with AWS OIDC (no stored keys); tests gate every deploy |

## Security model

- **No token, no access.** API Gateway rejects requests without a valid Cognito token before they reach Lambda.
- **Identity comes from the token.** The caller's staff ID and organisation are read from verified token claims, never from the request body.
- **Role and locations come from the profile, read on every request.** Deactivation, promotion and demotion take effect immediately, without waiting for tokens to expire.
- **Tenant isolation.** Every DynamoDB key starts with `ORG#<org_id>`, so queries can only ever reach the caller's organisation.
- **Not-found, not forbidden.** Staff and shifts outside the caller's scope are reported as "not found", so their existence isn't revealed.
- **Passwords** are handled by Cognito. The app never stores or sees them after sign-in.

### Roles

| | Admin | Manager | Staff |
|---|---|---|---|
| Scope | Whole organisation | Their assigned locations | Themselves |
| Locations | Create, rename, deactivate | - | - |
| Staff | Add any role; edit name, role, locations | Add staff to own locations; deactivate, reset password, set email for staff there | - |
| Shifts | Everything | Review, edit, cancel, schedule at own locations | Request at own locations; edit/cancel own pending |

- A manager can't approve their own shift; it goes to an admin or another manager at that site.
- Shifts added by an admin, or by a manager for someone else, are approved immediately.
- One person can't have two active shifts whose times overlap, at any location.

## API

All routes require `Authorization: Bearer <id_token>`.

| Method | Path | Who | Description |
|---|---|---|---|
| GET | `/me` | anyone signed in | Current user's profile, role and locations |
| GET | `/locations` | anyone signed in | Admin: all; others: their assigned locations |
| POST | `/locations` | admin | Create a location (`name`, optional `timezone`, default `Europe/London`) |
| POST | `/locations/update` | admin | Rename / activate / deactivate / geofence (`location_id`, `name`, `is_active`, `timezone`, `geofence`: `{latitude, longitude, radius_m}` or `null`) |
| GET | `/volunteers` | admin, manager | Admin: everyone; manager: staff at their locations |
| POST | `/volunteers` | admin, manager | Create a staff member (`staff_id`, `full_name`, `job_title`, `email`, `role`, `location_ids`, `password` = temporary) |
| POST | `/volunteers/update` | admin | Change `full_name`, `job_title`, `role`, `location_ids`, `holiday_allowance_days` |
| POST | `/volunteers/email` | admin, manager | Set a staff member's email (`staff_id`, `email`) |
| POST | `/volunteers/status` | admin, manager | Activate/deactivate (`staff_id`, `is_active`) |
| POST | `/volunteers/password` | admin, manager | Set a temporary password (`staff_id`, `password`) |
| GET | `/shifts` | staff: own / manager: their locations / admin: all | Filters: `?staff_id=`, `?location_id=`, `?status=PENDING` |
| POST | `/shifts/log` | staff: self / manager, admin: others too | `date` (YYYY-MM-DD), `start_time`, `end_time` (HH:MM, site-local), `location_id` |
| POST | `/shifts/review` | admin, location manager | `staff_id`, `date`, `shift_id`, `decision` (`APPROVE`/`REJECT`), `reason` |
| POST | `/shifts/update` | staff: own pending / admin, manager: any active | `staff_id`, `date`, `shift_id` + any of `new_date`, `start_time`, `end_time`, `location_id`, `new_staff_id` (reassign an approved shift; managers/admins) |
| POST | `/shifts/cancel` | staff: own pending / admin: any active | `staff_id`, `date`, `shift_id`, optional `reason` |

| POST | `/shifts/clock` | own shifts only | `date`, `shift_id`, `action` (`IN`, `BREAK_START`, `BREAK_END`, `OUT`), `position` (`{latitude, longitude, accuracy}`, needed at geofenced sites) |
| GET | `/timesheets` | staff: own / manager: their locations / admin: all | `?from=YYYY-MM-DD&to=YYYY-MM-DD` (max 62 days), optional `location_id`, `staff_id` |
| POST | `/timesheets/adjust` | admin, location manager | Correct times: `staff_id`, `date`, `shift_id`, `clock_in`, `clock_out`, `break_minutes`, `note` (required) |
| POST | `/timesheets/approve` | admin, location manager | Approve worked hours: `staff_id`, `date`, `shift_id` |

| GET | `/leave` | staff: own / manager: their staff / admin: all | Leave overlapping `?from=&to=` (default this year), optional `status`, `staff_id` |
| POST | `/leave` | staff: self / manager, admin: others too | `leave_type` (`HOLIDAY`, `SICK`, `UNPAID`, `OTHER`), `start_date`, `end_date`, `half_day`, `note` |
| POST | `/leave/review` | admin, location manager | `staff_id`, `start_date`, `leave_id`, `decision`, `reason`, `cancel_conflicting_shifts` |
| POST | `/leave/cancel` | owner (pending / not started) / admin, manager | `staff_id`, `start_date`, `leave_id`, `reason` |
| GET | `/leave/balance` | own / reviewers for their staff | `?year=`, `?staff_id=` → allowance, taken, pending, remaining |

| POST | `/shifts/repeat` | admin, manager (for others) | `staff_id`, `start_date`, `weekdays` (0 = Mon … 6 = Sun), `weeks` (1–12), `start_time`, `end_time`, `location_id` → created + skipped |
| POST | `/shifts/copy-week` | admin, manager | `from_week`, `to_week` (any date in each week), optional `location_id` → created + skipped |

| POST | `/shifts/publish` | admin, manager | `week` (any date in it), optional `location_id` → publishes the week's drafts, one email per person |

| GET | `/availability` | own / reviewers for their staff | Weekly pattern + upcoming one-off dates (`?staff_id=`, `?from=`, `?to=`) |
| GET | `/availability/team` | admin, manager | `?from=&to=` (≤ 31 days) → availability of everyone they manage |
| POST | `/availability/weekly` | self | `days`: `{"0": {"status": "AVAILABLE"/"UNAVAILABLE"/"PARTIAL", "from", "to", "note"}, … "6": …}` |
| POST | `/availability/date` | self | `date`, `status`, `from`, `to`, `note` (overrides the weekly pattern) |
| POST | `/availability/date/delete` | self | `date` |

| GET | `/open-shifts` | staff: open ones at their locations (+ ones they claimed) / managers, admins: all at their locations, with claims | `?from=&to=` (default: yesterday to +90 days) |
| POST | `/open-shifts` | admin, manager | `location_id`, `date`, `start_time`, `end_time`, `slots` (1–20), `auto_approve`, `note` → staff at the location are emailed |
| POST | `/open-shifts/claim` | staff at the location | `date`, `open_id` → instant shift (first come, first served) or a pending claim |
| POST | `/open-shifts/withdraw` | claimant | `date`, `open_id` |
| POST | `/open-shifts/decide` | admin, location manager | `date`, `open_id`, `staff_id`, `decision` (`APPROVE`/`REJECT`), `reason` |
| POST | `/open-shifts/cancel` | admin, location manager | `date`, `open_id` |
| GET | `/swaps` | everyone: requests they're in / managers, admins: also ones at their locations (`can_approve`) | |
| GET | `/swaps/colleagues` | shift owner | `?date=&shift_id=` → colleagues at the location, with their upcoming shifts that could be swapped |
| POST | `/swaps` | shift owner | `kind` (`GIVE`/`SWAP`), `date`, `shift_id`, `to_staff_id`, `their_date` + `their_shift_id` (for `SWAP`), `note` |
| POST | `/swaps/respond` | the colleague | `swap_id`, `decision` (`ACCEPT`/`DECLINE`), `reason` |
| POST | `/swaps/decide` | admin, location manager | `swap_id`, `decision` (`APPROVE`/`REJECT`), `reason` |
| POST | `/swaps/cancel` | requester | `swap_id` |

### Shift lifecycle

```
staff logs ──► PENDING ──► admin approves ──► APPROVED
                  │                              │
                  ├──► admin rejects ──► REJECTED │
                  │                              │
                  └──────► cancelled ◄───────────┘ (admin only, once approved)
                              CANCELLED
```

- A person can't have two active (pending/approved) shifts of the same type on the same day.
- Every change is written with a condition on the status that was read, so two admins acting at once can't overwrite each other.
- Approvals, rejections, edits and cancellations record who did it and when.

## Weekly rota

- A grid of staff × days (Monday–Sunday) per location, with week navigation, hours per person and daily totals. Admins can also view all locations at once.
- Shifts show as coloured blocks (approved green, pending gold); approved and requested leave show in grey.
- Managers and admins: click an empty cell to add a shift; click a shift to change its times, approve/reject it, or cancel it; **drag** a shift to another day or person to move it, or hold Ctrl/⌥ while dropping to copy it. All the usual rules apply (location assignment, overlaps, leave, started shifts are locked).
- Reassigning to another person moves the shift in one DynamoDB transaction; both people are emailed.
- Staff see a read-only "My Week" with just their own shifts and leave.
- **Repeat weekly:** when adding a shift, pick weekdays and a number of weeks (up to 12).
- **Copy previous week:** copies last week's approved shifts (same people, weekdays, times and locations) into the week shown.
- **Draft mode:** with the switch on, shifts added from the rota (single, repeated, copied, Ctrl-dropped) are drafts: hidden from the person (shifts list, week, clock card, timesheets), never emailed, but they still block double-booking. **Publish week** makes them visible and sends each person one email listing their shifts. `log_shift`, `/shifts/repeat` and `/shifts/copy-week` take `draft: true` (managers/admins scheduling others only).
- Bulk actions check every date with the normal rules; clashing dates are **skipped and listed**, not fatal. Each person gets **one summary email** (a short-lived `NOTICE` record, removed by DynamoDB TTL, that the notifier sends) instead of one per shift.

## Open shifts

- Managers post a shift with nobody assigned (location, date, times, how many people), choosing **first come, first served** or **"I'll choose"**. Staff at that location are emailed and see it with a **Claim** button.
- Claiming checks the usual rules (location, overlaps, leave). First come, first served creates the real shift straight away; otherwise the claim waits in Pending Approvals.
- Approving a claim creates a normal approved shift (so the usual "You've been scheduled" email goes out). When all places are filled the open shift is **FILLED** and remaining claims are turned down (and told).
- Claims live in a map on the open-shift item with a `Version` number, so two people taking the last place at once can't both win; the loser's half-made shift is removed.
- The rota shows unfilled places in an "Open shifts" row.
- Stored as `PK = ORG#<org>#OPEN`, `SK = OPEN#<date>#<open_id>`.

## Shift swaps

- On an upcoming approved shift, staff press **Swap** to **give it away** to a colleague or **swap** it for one of the colleague's shifts. Only colleagues at the same location are offered.
- The colleague accepts or declines, then a manager for the location (or an admin) approves. Everyone involved is emailed at each step.
- Rules are checked when asking and again on approval: location, overlapping shifts (ignoring the one being given up) and approved leave. Shifts that have started, been clocked into, changed or cancelled can't be swapped; one open request per shift.
- Approval moves the shifts in one DynamoDB transaction that fails if either shift changed meanwhile; the swap goes back to waiting with a message. Moved shifts carry `SwapId`, so the normal "You've been scheduled" emails are skipped in favour of the swap email.
- Stored as `PK = ORG#<org>#SWAPS`, `SK = SWAP#<swap_id>`.

## Availability

- Everyone sets a **weekly pattern** (per weekday: available, unavailable, or available between two times, with an optional note) and **one-off dates** that override it.
- The rota shades unavailable days and labels partial availability; staff see their own on "My Week".
- It's a preference, not a rule: scheduling someone else outside it returns `409` with `unavailable: true`, and the UI asks "Schedule anyway?" before resending with `ignore_availability: true`. Repeating shifts and copy week skip those dates and list them. People's own requests are never checked.
- Stored as `AVAIL#WEEKLY` and `AVAIL#DATE#<date>` items under the person's partition.

## Shift times & timezones

- Shifts have a start and end time in the **location's local time** (e.g. 07:00–15:00, or 22:00–06:00 overnight). Hours are calculated from the times, and the Morning/Afternoon/Night label from the start time.
- Each location has an IANA timezone (default `Europe/London`). Shifts are also stored as exact UTC instants (`StartAt`/`EndAt`), so overnight shifts and clock changes are handled correctly (a 22:00–06:00 shift is 7 hours on the spring-forward night and 9 on the fall-back night).
- **Overlap check:** a person can't have two pending/approved shifts whose times overlap, at any location or timezone.
- **Clock-in window:** from 30 minutes before the start until the scheduled end.
- **Lateness:** timesheets and the CSV show minutes late and minutes left early against the schedule.
- Times are always shown in the site's timezone, whatever timezone the viewer's device is in. Timesheet corrections are entered in site-local time.
- Older shifts without times get defaults from their type (Morning 07:00, Afternoon 15:00, Night 23:00).
- The Lambda package bundles the `tzdata` timezone database (`api/requirements.txt`, installed by the pipeline).

## Leave

```
staff request ──► PENDING ──approve──► APPROVED   (admin, or a manager of one of the person's locations)
                     ├──reject──► REJECTED (reason shown to the person)
                     └──cancel──► CANCELLED
```

- Types: holiday, sick, unpaid, other. A request covers a date range (max 92 days) or a single half day.
- Leave added by an admin, or by a manager for someone else, is approved straight away (refused if it clashes with shifts).
- **Approved leave blocks shifts** on those days. Approving a request that clashes with existing shifts asks first, then cancels them (no separate shift-cancelled email). Shifts already worked can't be overridden.
- **Holiday allowance:** per person per calendar year (default 28 days, the UK statutory 5.6 weeks for full-time). Holiday requests can't exceed what's left, counting pending requests; leave spanning New Year counts in each year. Admins set allowances in the staff edit form.
- Staff see this year's balance (and next year's once leave is booked in it); the roster shows everyone's.
- Staff can cancel their own pending leave, or approved leave that hasn't started.
- Approved leave appears on timesheets and in the CSV (one row per day) for payroll.
- Emails: requests go to admins and the person's location managers; approvals, rejections and manager cancellations go to the person.

## Clock in/out & timesheets

```
approved shift ──clock in──► IN_PROGRESS ──(breaks)──► clock out ──► SUBMITTED ──approve──► APPROVED
                                                             ▲
                            manager/admin correction ────────┘ (note required; needs re-approval)
```

- People clock in/out and take breaks on their own **approved** shifts, from 30 minutes before the start until the scheduled end.
- **One shift at a time:** the staff profile holds an `ActiveShift` marker written with a condition, so two clock-ins can't both succeed.
- Once a shift is clocked in, it can no longer be edited or cancelled; times are fixed with a timesheet correction, which records who changed it and why.
- Worked hours = (clock out − clock in) − breaks. Times are stored in UTC and shown in the viewer's local time.
- Managers can't approve or correct their own timesheets.
- The timesheet view shows scheduled vs worked hours per shift and per person, and exports to CSV for payroll (generated in the browser, with spreadsheet-formula protection).
- Clocking in/out, corrections and approvals don't send emails.

## Geofenced clock-in

- Admins can give each location a geofence: a centre point and a radius (50–5000 m, default 200 m), set from their current location or from coordinates copied from Google Maps.
- At a geofenced location, clock-in sends the browser's position. It is refused if the person is outside the radius, with an allowance for GPS inaccuracy (up to 100 m). Positions vaguer than ±1 km are refused.
- Clock-out records the distance but is never blocked by it.
- **Privacy:** only the *distance from the site* and the GPS accuracy are stored, never the person's coordinates (data minimisation under UK/EU GDPR).
- Browser GPS can be spoofed; geofencing deters casual remote clock-ins, and recorded distances plus timesheet corrections provide the audit trail.

## Email notifications

The API never sends email itself. Every change to the table is published on a DynamoDB stream, and a separate notifier Lambda decides who should hear about it:

| Event | Who is emailed |
|---|---|
| New staff account | The new staff member (welcome + sign-in link) |
| Staff requests a shift | Active admins + managers of that location (never the requester) |
| Admin schedules a shift for someone | That staff member |
| Shift approved / rejected (with reason) | The staff member |
| Admin cancels or changes a shift | The staff member |

Design notes:
- Stream records are processed in order; on failure the handler stops and reports that record, so emails already sent aren't sent twice. After 3 retries, the record goes to the SQS dead-letter queue.
- SES errors that retrying can't fix (e.g. an unverified recipient in sandbox mode) are logged and skipped.
- All user-supplied text is HTML-escaped in emails.

## DynamoDB design

| Item | PK | SK | GSI1PK | GSI1SK |
|---|---|---|---|---|
| Location | `ORG#<org>` | `LOC#<location_id>` | | |
| Staff profile | `ORG#<org>` | `STAFF#<staff_id>` | | |
| Shift | `ORG#<org>#STAFF#<staff_id>` | `SHIFT#<date>#<shift_id>` | `ORG#<org>#SHIFTS` | `<date>#<staff_id>#<shift_id>` |
| Leave | `ORG#<org>#STAFF#<staff_id>` | `LEAVE#<start_date>#<leave_id>` | `ORG#<org>#LEAVE` | `<start_date>#<staff_id>#<leave_id>` |

## Testing

About 300 automated checks run on every push and pull request, and **a failed test blocks the deploy**.

| Suite | What it covers |
|---|---|
| `tests/api/` | The real Lambda code against in-memory DynamoDB/Cognito: auth, roles, tenant isolation, approvals, locations, timesheets, geofencing, concurrency |
| `tests/notifier/` | Who gets emailed for each event, HTML escaping, retry behaviour |
| `tests/ui/` | The real frontend in headless Chromium against the real API code: each role's screens, clock in/out, CSV export, XSS, geofence refusals, laptop/phone layouts |
| JavaScript syntax | `node --check` on every frontend script |

The browser tests also run a second time in **slow-network mode** (`SLOW_API=1`, every API response delayed 400 ms), so a test that reads the page before its data has arrived fails reliably instead of only on a fast machine.

No AWS account or credentials are needed: `tests/fake_aws` holds small in-memory stand-ins for the boto3 calls the app makes.

Run locally:

```bash
python3 tests/run_tests.py          # backend tests + JS syntax check (no installs needed)

pip install playwright && python3 -m playwright install chromium
python3 tests/run_tests.py --ui     # ...plus the browser tests
SLOW_API=1 python3 tests/run_tests.py --ui   # browser tests on a simulated slow network
```

## Deploying

0. **One-time setup:** in GitHub, go to *Settings → Secrets and variables → Actions → Variables* and add `SENDER_EMAIL` (the address emails are sent from). After the first deploy, AWS emails that address a verification link, which you must click. While the AWS account is in the SES sandbox, every recipient address must also be verified in the SES console.
1. Push to `main`. GitHub Actions runs the tests, then (only if they pass) `terraform apply`, generates `frontend/config.js` from the Terraform outputs, uploads the frontend to S3 and clears the CloudFront cache.
2. **First time only:** create your first admin:
   ```bash
   terraform init
   ./scripts/create_admin.sh ADMIN "Your Name" demo you@example.com
   ```
   Or in AWS CloudShell, upload `scripts/create_admin.sh` and run:
   ```bash
   USER_POOL_ID=<cognito_user_pool_id output> ./create_admin.sh ADMIN "Your Name" demo you@example.com
   ```
3. Open the CloudFront URL, click **Sign in**, use your staff ID and temporary password, and choose a new password.

## Roadmap

- [x] Cognito auth, JWT authorizer, role checks, tenant-scoped data
- [x] Shift approval workflow (pending → approved / rejected / cancelled)
- [x] Email notifications (DynamoDB Streams → Lambda → SES)
- [ ] Verified sending domain + SES production access
- [x] Locations and a manager role scoped to them
- [x] Automated tests in the pipeline (deploy blocked on failure)
- [x] Shift start/end times, overnight shifts, per-location timezones, lateness
- [ ] Least-privilege deploy role; `terraform plan` on pull requests
- [x] Clock in/out with breaks, timesheets, corrections, approval, CSV export
- [x] Geofenced clock-in (distance-only storage)
- [x] Leave requests, approval, shift blocking, holiday allowance and balances
- [x] Weekly rota grid with drag-and-drop (move, copy, reassign)
- [x] Repeating shifts and copy week (with one summary email per person)
- [x] Draft and publish schedules
- [x] Staff availability (weekly pattern + one-off dates, shown on the rota)
- [x] Open shifts (first come first served, or manager chooses)
- [x] Shift swaps (give away or swap, colleague accepts, manager approves)
- [ ] UK compliance rules engine (Working Time Regulations, Employment Rights Act 2025)
