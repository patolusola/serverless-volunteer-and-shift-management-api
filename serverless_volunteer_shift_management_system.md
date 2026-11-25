# Serverless Volunteer & Shift Management System

A production-ready, serverless, role-based Volunteer & Shift Management platform built on AWS, provisioned via Terraform (Infrastructure as Code), and deployed automatically through a GitHub Actions GitOps pipeline.

---

## Architecture & Technology Stack

* **Compute**: AWS Lambda (Python 3.9) handling backend routing and business logic.
* **API Layer**: Amazon API Gateway v2 (HTTP API) with CORS configuration and route integration.
* **Database**: Amazon DynamoDB using a Single-Table Design pattern (`PK` / `SK`).
* **Infrastructure as Code (IaC)**: Terraform for declarative cloud resource provisioning.
* **CI/CD Pipeline**: GitHub Actions for automated linting, testing, and deployment.
* **Frontend**: Vanilla JavaScript, HTML5, and CSS hosted via Amazon S3 and distributed globally through Amazon CloudFront.

---

## DynamoDB Single-Table Schema Design

To optimize cost and read/write performance, the application uses a single DynamoDB table (`VolunteerManagement`) where entities are partitioned by staff ID and distinguished by sort keys (`SK`):

| Partition Key (`PK`) | Sort Key (`SK`) | Attributes Stored | Description |
| :--- | :--- | :--- | :--- |
| `VOL#<STAFF_ID>` | `PROFILE` | `StaffId`, `FullName`, `Role`, `Password`, `IsActive`, `Skills` | Staff profile, authentication hash, and active/deactive status. |
| `VOL#<STAFF_ID>` | `SHIFT#<DATE>#<TYPE>` | `StaffId`, `FullName`, `Role`, `Date`, `ShiftType`, `Hours`, `Status` | Individual shift records logged against the staff member. |

---

## Key Engineering Challenges & Solutions

### 1. Frontend Scope & Global Binding (`ReferenceError: login is not defined`)
* **Challenge**: Inline event handlers (`onclick="..."`) in dynamically rendered HTML failed because functions defined inside modular or block-scoped JavaScript files were inaccessible to the global DOM window.
* **Solution**: Explicitly attached handler functions (such as `window.toggleStaffStatus` and authentication handlers) to the global `window` object to ensure seamless event delegation from dynamically generated UI elements.

### 2. IAM Least-Privilege & Status Toggling (`500 Internal Server Error` / `AccessDeniedException`)
* **Challenge**: When administrators attempted to activate or deactivate staff accounts, the application threw an `AccessDeniedException` and HTTP 500 error.
* **Solution**: Updated the Lambda execution IAM role (`volunteer_api_lambda_role`) policy in Terraform to explicitly grant `dynamodb:UpdateItem` permissions alongside existing `GetItem`, `PutItem`, `Query`, and `Scan` actions.

### 3. Legacy Data Recovery (`001` & `002` Missing Profiles)
* **Challenge**: Early historical shift records for legacy staff IDs `001` and `002` existed as shift items (`SK = SHIFT#...`), but lacked corresponding profile items (`SK = "PROFILE"`). This caused the dashboard to render blank names ("N/A") while successfully displaying shifts.
* **Solution**: 
  1. Validated single-table data isolation.
  2. Executed a controlled profile-restoration workflow by temporarily adjusting registration constraints to perform upserts on existing partitions, attaching valid `PROFILE` records (`IsActive: true`, hashed default passwords) without disturbing historical shift logs.
  3. Re-secured the registration route with strict `ConditionalCheckFailedException` guards to prevent accidental overwrites on active IDs.

---

## Core API Endpoints

* `POST /login` — Authenticates staff/admin credentials against stored password hashes and checks active status.
* `POST /volunteers` — Registers new staff profiles with conditional duplicate checks.
* `POST /volunteers/status` — Toggles staff activation status (`IsActive: true/false`).
* `POST /shifts` — Logs new shifts tied to a specific staff partition.
* `GET /volunteers` — Scans and returns all registered staff profiles.
* `GET /shifts` — Retrieves all shifts globally (for admins) or filtered by `staff_id` (for staff members).

---

## Infrastructure Provisioning (Terraform Highlights)

The entire infrastructure is defined as code. Key resources managed include:
* **DynamoDB Table**: On-demand capacity billing mode with primary key definitions.
* **Lambda Function**: Python runtime packaging `app.py` with environment variables pointing to the DynamoDB table name.
* **API Gateway v2**: HTTP API routes integrated with the Lambda function payload format v2.
* **IAM Roles & Policies**: Secure execution policies adhering to least-privilege access across Lambda and DynamoDB.