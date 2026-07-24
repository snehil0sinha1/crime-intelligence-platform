# Deployment Guide — KSP Crime Intelligence Platform on Zoho Catalyst

Companion to the project README. The README explains *what* each component is
for; this document is the *operator's manual*: every console screen, every CLI
prompt, and — most importantly — **which option to pick at each choice point
and why**. GUI and CLI paths are given for every step; use whichever your team
prefers, but note the cases marked **CLI-only** and **GUI-only**.

> **Read §0.3 before anything else if your Catalyst account is on the India
> data center** — it changes how you orchestrate the pipeline.

---

## 0. Prerequisites and environment decisions

### 0.1 Accounts and tooling
- A Zoho account with Catalyst access (console.catalyst.zoho.com). One member
  creates the project and invites the rest (Settings → Project Members).
- Node.js ≥ 14 locally (the CLI is an npm package even though our functions
  are Python), plus Python 3.9+ locally for testing.
- Install and authenticate the CLI:
  ```bash
  npm install -g zcatalyst-cli
  catalyst --version
  catalyst login          # opens a browser; authenticates the CLI to your account
  ```

### 0.2 Development vs Production environment
Every Catalyst project has a **Development** environment by default;
**Production** is a separate deployment you promote to later.

**Choice: stay in Development for the entire datathon.** Development is free
within quotas (function invocations, Data Store rows, storage) and everything
— including the deployed web client URL — works there. Do not promote to
Production for the demo; it requires payment setup and buys you nothing for
judging. All steps below happen in the Development environment.

### 0.3 Data-center caveat (India DC) — read this first
Catalyst documents that the **Circuits component is not available on the EU,
AU, IN, and CA data centers**, and Job Scheduling on those DCs cannot use
Circuit-type targets. If your account is on the India DC (likely, given a
Karnataka datathon):

**Choice: orchestrate the nightly pipeline with a single orchestrator Job
Function instead of a Circuit.** Create one extra Job Function (call it
`pipeline_orchestrator`) whose body calls the five step modules in order —
`ingest_validate → build_gold → build_graph → intelligence → scorecard` —
stopping on the first failure and logging each step to `PipelineRun`. This
function ships in the repo at `functions/pipeline_orchestrator/main.py` — it
imports each step's `run(app, payload)` and calls them in sequence, supports a
`skip` list (e.g. skip ingest when Signals already ingested in real time), and
is covered by the local test harness in both success and stop-on-failure
paths. The `circuit/pipeline_circuit.json` file in the repo then serves as
*documentation of the flow* (and as the real Circuit definition if you deploy
on the US DC). Everything else in this guide is DC-independent.

The trade-off you accept: one function's execution-time budget must cover the
whole pipeline instead of per-step budgets. Our benchmark (~2 min at 100k
cases locally) fits comfortably; if the dataset grows 10x, split into two
scheduled jobs (ingest+gold, then graph+intel+scorecard, 30 min apart) — which
is exactly the 01:00/01:30/02:15 staggered-cron design in the architecture PDF.

---

## 1. Create the project

### GUI
Console → **Create Project** → name `ksp-crime-intel` → the project opens
with all services visible in the left menu (Cloud Scale, Serverless, Signals,
Job Scheduling, QuickML, …).

### CLI
```bash
mkdir ksp-crime-intel && cd ksp-crime-intel
catalyst init
```
Prompts and **what to choose**:

| Prompt | Choose | Why |
|---|---|---|
| Associate with project | *Create new project* → `ksp-crime-intel` (or select the one made in the console) | One project holds every component; cross-project wiring is not possible for Signals publishers. |
| Component(s) to initialize | **Functions** and **Client** (spacebar to multi-select) | Functions = all six backend pieces; Client = the dashboard for Web Client Hosting. Skip AppSail — our API is an Advanced I/O function, not a container. |
| First function's stack | **Python** (latest runtime offered) | Whole codebase is Python; see README §1. |
| First function's type | **Advanced I/O** | Make the first one the `api` function (details in §4). |
| Client template | Plain/basic web app | We ship our own `index.html`; no framework scaffold needed. |

This creates `functions/` and `client/` directories plus `catalyst.json`
(project config — commit it) and `.catalystrc` (org binding).

---

## 2. Data Store — create the tables

**GUI-only in practice.** There is no table-DDL-from-file deploy in the CLI
workflow; tables are created in the console. Budget ~45 minutes once.

Console → **Cloud Scale → Data Store → Create Table**. Create every table in
`datastore_schema.md`, **dimensions first** (State, District, Unit, …), then
transactional tables, then derived tables.

Choices you'll face per table:

| Option | Choose | Why |
|---|---|---|
| Column type for IDs | `Int` (or `BigInt` for CaseMasterID at scale) | Matches the schema; ZCQL comparisons stay numeric. |
| Column type for CrimeNo / hashes / Geohash | `Text` | CrimeNo must NEVER be numeric — leading semantics and 18-digit length overflow Int; hashes are hex strings. |
| Column type for BriefFacts | `Text` (max length) | Free text. |
| `Mandatory` toggle | ON only for true PKs/FKs of source tables; OFF for everything in derived tables | Derived tables are truncate-and-rebuilt by the pipeline; strict mandatory columns turn a partial insert into a hard failure mid-run. |
| Encryption per column (if offered) | ON for `AccusedName`, `VictimName`, `ComplainantName` | Defense in depth on top of the hash-spine design. |
| Data Store audit/telemetry options | Leave defaults | Row-level audit adds write cost; our AccessAudit table covers the sensitive path explicitly. |

Tip: create `Quarantine` and `PipelineRun` first among derived tables — the
very first ingest run needs them.

Loading reference CSVs manually (optional shortcut): each table's page has an
**Import** option accepting CSV — usable for the small dimension tables if you
want data visible before the ingest function is deployed. Leave `CaseMaster`
and children to the function, which adds the computed columns.

---

## 3. Stratus — the raw-data bucket

### GUI
Console → **Cloud Scale → Storage → Stratus → Create Bucket**.

| Screen / option | Choose | Why |
|---|---|---|
| Bucket name | `ksp-raw-<team>` | Bucket names are **globally unique** across all of Catalyst — plain `ksp-raw` may be taken; whatever you pick, set it as the `RAW_BUCKET` env var on every function (§4.4). |
| Permission template | **Private / authorized access** (the most restrictive template offered) | Raw FIR extracts must never be world-readable; functions access the bucket via the server SDK with admin scope, which does not need public permissions. Templates are editable later, so start closed. |
| **Versioning** | **ON** | Two reasons. (1) Re-uploading a corrected `CaseMaster.csv` preserves the prior version — replayability with history, and the pipeline can pin a version ID if needed. (2) Accidental overwrite of evidence-grade raw data becomes recoverable. Cost: storage for old versions — trivial at CSV sizes. Turn versioning OFF only for scratch buckets. |
| **Data Encryption** | **ON** | Encryption at rest and in flight for police data is non-negotiable; the toggle costs nothing operationally. |
| **PII/ePHI** | **ON** | This is the governance star: with it enabled, *every access to every object is written to Audit Logs*. Say this to judges. Note it exists for HIPAA-style compliance — exactly the posture for FIR data containing names, caste, religion. |
| **Safety Scanning** | **ON** | Background malware scanning; a malicious upload is deleted and admins notified. No downside for our use. |
| **Caching (CDN)** | **OFF** | Caching creates an edge-delivery URL for serving objects to end users (media/static sites). Our bucket is a private data lake read by functions; a CDN URL is attack surface with zero benefit. |

Then upload: bucket page → **Upload Object** → all 27 generator CSVs plus
`PLANTED_SIGNALS_MANIFEST.json`. Keep them at bucket root (the ingest function
addresses objects as `CaseMaster.csv`, no path prefix); Stratus supports
directory-like paths if you later organize by batch — then pass the prefix in
the pipeline payload.

### CLI/SDK
Bucket **creation is GUI**; object upload can be scripted afterwards via the
Stratus SDK/REST from any authenticated context — handy for re-uploading
regenerated datasets:
```python
bucket.put_object("CaseMaster.csv", open("CaseMaster.csv","rb"))  # server SDK, admin scope
```

---

## 4. Functions — the six backend pieces

### 4.1 Function types: what to choose and why
The CLI offers **Basic I/O, Advanced I/O, Event, Cron, Browser Logic,
Integration** at init; **Job Functions** are the type Job Scheduling targets.
Our mapping:

| Our function | Type to choose | Why this type and not another |
|---|---|---|
| `api` | **Advanced I/O** | It's a REST layer with multiple routes, query params, JSON bodies, and status codes. Advanced I/O gives native HTTP request/response (Python boilerplate is Flask-based) and lets one function host all seven routes. *Basic I/O* would force one function per route with string-only params — unusable for `/network`. *AppSail* would also work but means operating a container for seven routes. |
| `ingest_validate` | **Event** (Signals-invokable), *or* Job if you skip the event path | Event type is what a Signals rule invokes on object-upload. If you choose schedule-only ingestion (§6), make it a **Job Function** instead and drop §5 — one less moving part; for the datathon the event path is a demo-able "near-real-time" claim, so we recommend Event. |
| `build_gold`, `build_graph`, `intelligence`, `scorecard`, `pipeline_orchestrator` | **Job Function** | Job Functions are the target type of Job Scheduling pools; they receive `job_details` (your params) and `context` (execution budget + success/failure signaling). *Cron-type* functions are the legacy EOL'd path — do not create any Cron functions. |

### 4.2 CLI creation (the only way for Python)
Docs are explicit: **Java and Python functions can only be created and coded
via the CLI**, not the console editor. From the project root:

```bash
catalyst functions:add
```
Prompts per function:

| Prompt | Choose |
|---|---|
| Stack | **Python** (latest runtime listed) |
| Type | Per the table in §4.1 |
| Reference name | Exactly: `api`, `ingest_validate`, `build_gold`, `build_graph`, `intelligence`, `scorecard`, `pipeline_orchestrator` (names surface in Job Scheduling and Signals dropdowns) |
| Install Catalyst SDK | **Yes** (adds `zcatalyst-sdk` to the function's requirements) |

Repeat `catalyst functions:add` for each. Then, for every function directory
the CLI generated:

1. Copy in our code: the function's `main.py` **and the whole `common/`
   folder** (each Catalyst function deploys as an independent bundle — it
   cannot import from a sibling directory):
   ```bash
   for f in api ingest_validate build_gold build_graph intelligence scorecard pipeline_orchestrator; do
     cp -r ksp_crime_intel/common functions/$f/
   done
   ```
   **Extra step for `pipeline_orchestrator` only** — its bundle must also
   carry the five step modules it calls, as a `steps/` package (the code
   tries `steps.<name>` first, falling back to the repo layout for local
   tests):
   ```bash
   mkdir -p functions/pipeline_orchestrator/steps
   touch functions/pipeline_orchestrator/steps/__init__.py
   for s in ingest_validate build_gold build_graph intelligence scorecard; do
     cp ksp_crime_intel/functions/$s/main.py functions/pipeline_orchestrator/steps/$s.py
   done
   ```
   Consequence to remember: if you edit a step's logic, redeploy **both** that
   step's function and the orchestrator (re-run the copy), or the nightly run
   executes stale code while manual step invocations run the new code.
2. Wire the generated handler template to our entrypoint — one line of glue.
   Job Function template:
   ```python
   import zcatalyst_sdk
   from main_logic import run          # our module, renamed to avoid clashing with the template's main.py

   def handler(job_details, context):
       app = zcatalyst_sdk.initialize()
       try:
           run(app, job_details.get_all_job_params() or {})
           context.close_with_success()
       except Exception:
           context.close_with_failure()
           raise
   ```
   Advanced I/O (`api`): the template is a Flask app — route everything into
   our dispatcher:
   ```python
   @app.route("/<path:p>", methods=["GET", "POST"])
   def route_all(p):
       capp = zcatalyst_sdk.initialize()
       user = {}  # populate from Authentication SDK once roles are set (§8)
       return jsonify(handle(capp, "/" + p, request.args.to_dict(), user))
   ```
3. Keep each function's `requirements.txt` at just `zcatalyst-sdk` — our code
   is standard-library only (deliberately: small bundle, fast cold start).

### 4.3 Deploy
```bash
catalyst deploy                # deploys all functions + client
catalyst deploy --only functions/build_gold    # or one at a time
```
GUI alternative: console → Serverless → Functions → the function → upload the
zipped bundle — acceptable for updates, but initial creation of Python
functions must be CLI.

### 4.4 Environment variables (secrets)
**GUI:** console → Serverless → Functions → *select function* →
Configuration/Environment Variables. Set on **every** function:

| Variable | Value | Why |
|---|---|---|
| `PERSON_SALT` | A long random string (e.g. `openssl rand -hex 32`) — generate ONCE, use the SAME value on all functions | Different salts across functions would produce different hashes for the same person, silently destroying entity resolution. The salt lives only here — never in Data Store, never in the repo. |
| `RAW_BUCKET` | Your actual bucket name from §3 | The code defaults to `ksp-raw`; your globally-unique name will differ. |
| `ALERT_EMAIL`, `ALERT_FROM`, `CLIQ_WEBHOOK` (on `notify_failure` only) | Recipient, a Catalyst-Mail-configured sender, and a Cliq incoming-webhook URL | All optional — the function degrades to NotificationLog-only if unset, so alerts remain demo-able without mail setup. |

### 4.5 Local testing before deploy
```bash
catalyst serve      # serves Basic/Advanced I/O functions on localhost — test the api routes
```
Job/Event functions can't be served locally (they're invoked internally) —
that's exactly why the repo ships `tests/test_pipeline_local.py`, which runs
the identical `run()` logic against CSVs with a mock SDK. Run it before every
deploy; it's your fast feedback loop.

---

## 5. Signals — event-driven ingestion (optional but demo-worthy)

**GUI-only** (Signals is configured in the console).

1. **Publisher:** Signals → Publishers → **Add Publisher** → type **Catalyst
   Publishers** → service **Stratus** → API name `ksp_raw_events` (no spaces
   or hyphens; ≤50 chars; can't start with a digit) → Organization/Project
   auto-fill to the current ones.
   - **Event Ordering: ON.** Guarantees events arrive in upload order —
     matters because dimension CSVs must ingest before fact CSVs; with
     ordering, uploading in FK order means processing in FK order.
2. **Rule:** Signals → Rules → **Add Rule** → name `ingest_on_upload` →
   **Choose Events** → your Stratus publisher → the **object created /
   uploaded** event.
   - **Filter:** choose *Events matching certain conditions* and condition on
     the payload's bucket name = your bucket and object key ending `.csv` —
     otherwise the manifest JSON upload also triggers ingestion (harmless but
     noisy) and, worse, any future bucket writes would too.
3. **Target:** add target type **Function** → `ingest_validate`.
   - **Delivery mode: Queue** (immediate, per-event), not Batch — ingestion
     should start when a file lands; Batch is for digest-style consumers.
   - **Retries:** 2 retries, a few minutes apart — covers transient failures;
     more retries on a repeatedly-failing CSV just multiplies quarantine noise.
   - (A rule supports up to 5 targets — we need one.)

If you skip Signals entirely, the nightly job's ingest step still picks files
up; you lose only the real-time claim.

---

## 6. Job Scheduling — the nightly pipeline

**GUI** (console → Job Scheduling → Start Exploring):

1. **Job Pool:** JOB EXECUTOR → Job Pools → Create → name `ksp_pool` → **Type:
   Functions** (the pool type must match the target type; on the India DC,
   Circuit pools are unavailable anyway — see §0.3). Capacity/concurrency:
   defaults — our pipeline is one job at a time.
2. **Cron:** Cron → Create → **Pre-defined Cron** (built in the console
   Builder; *Dynamic* crons are for creating schedules from code at runtime —
   not our case).
   - Schedule type: **Recurring / Every day**, execution time **01:00**,
     timezone **Asia/Kolkata**. (The calendar-style builder is sufficient; a
     cron *expression* is only needed for irregular schedules.)
   - Job to submit: target **Function** → `pipeline_orchestrator` → params:
     `{"batch_id": "nightly"}` → retries **0** at the cron level (the
     orchestrator handles per-step failure itself; a blind whole-pipeline
     retry would re-run completed steps — they're idempotent, so it's safe,
     just wasteful).
3. **Manual trigger for the demo:** Jobs → **Create Job** → pool `ksp_pool` →
   target `pipeline_orchestrator` → submit. This runs the pipeline on demand —
   do this live rather than waiting for 01:00.
4. Dashboard shows per-job status/duration — screenshot it for the deck; it
   pairs with the `PipelineRun` table as your observability story.

---

## 7. Cache — hot aggregates (optional, 10 minutes)

Console → Cloud Scale → **Cache** → create a **Segment** named `hot`.
Choice: default TTL — set to ~25 hours so entries always outlive the gap
between nightly refreshes and never serve week-old numbers if a run fails
twice. Populate at the end of `build_gold` via `app.cache().segment(...)
.put(...)`; the `api` function checks cache before ZCQL for `/stats` with no
params. Skip entirely if time is short — dashboards still work, just a little
slower on first load.

---

## 8. Authentication — roles and the de-anonymisation gate

Console → Cloud Scale → **Authentication**:

1. Sign-in method: **Email/password** (built-in). Skip social logins — wrong
   optics for a police tool and more setup.
2. **Roles** (Authentication → Roles → Create): `SCRBAnalyst`,
   `DistrictOfficer`, `InvestigatingOfficer`, `Admin`. Create users
   (Authentication → Users → Add) and assign roles; make 4 demo users, one per
   role, so judges can see the gate work.
3. Web client: enable **Hosted/embedded sign-in** so the dashboard gets a
   login screen with zero custom auth code.
4. In the `api` function, resolve the caller via the SDK's user_management
   (`app.user_management().get_current_user()`), pass
   `{"role_name": ..., "user_id": ...}` into `handle()` — the `/resolve`
   route already enforces `InvestigatingOfficer` and writes `AccessAudit`.
   **The role check must stay server-side**; hiding the button in the UI is
   theater.

---

## 9. Web Client Hosting — the dashboard

Copy `web_client/index.html` into the CLI-generated `client/` directory
(replacing the scaffold's index), keep `client-package.json` as generated,
then:
```bash
catalyst deploy --only client        # or just: catalyst deploy
```
The console (Web Client Hosting) shows the hosted URL — that's your
**Deployed Link** for slide 13.

One adjustment: the `API` constant at the top of `index.html` must match your
Advanced I/O function's URL path. Same-origin (`/server/api/...` pattern)
means no CORS work; confirm the exact base path from the function's URL shown
in the console after deploy, and test each route in the browser first
(`<base>/alerts` should return JSON).

---

## 10. QuickML — the risk model (GUI-only)

Console → **QuickML** → create a workspace → **Import dataset from Data
Store** → table `AggCrimeStats`.

Choices in the pipeline builder:
- Problem type: **Classification** (target = next-month tier low/med/high —
  add the tier label column to the mart export, or derive it with QuickML's
  preprocessing stage).
- Preprocessing: encode categorical (DistrictID, CrimeSubHeadID as
  categorical, not numeric — IDs have no ordinal meaning), impute none
  (mart has no nulls).
- Algorithm: **gradient-boosted trees** family if offered; otherwise Random
  Forest. Skip neural options — tabular, small-feature data.
- **Validation split: time-ordered, never random.** If the builder only
  offers random split, hold out the last 3 months yourself as a second
  dataset and evaluate on it. Random splits leak the future into training and
  produce a fake accuracy number — a judge who knows ML will ask.
- Deploy the model → endpoint; a small Job Function calls it monthly and
  writes `RiskScore`. If time runs out, present the design (README §7) — a
  well-specified model beats a badly validated one.

---

## 11. Verification checklist (run top to bottom before the demo)

1. `python3 tests/test_logic.py` and `python3 tests/test_pipeline_local.py
   <dataset>` pass locally.
2. All functions deployed; env vars set on **every** function (`PERSON_SALT`
   identical everywhere).
3. Upload one CSV to the bucket → Signals rule fires → `ingest_validate`
   appears in **Logs** (console → Serverless → Logs) → `Quarantine` and
   `CaseMaster` gain rows.
4. Submit a manual Job → all five steps log to `PipelineRun` → `HotspotCell`,
   `TrendAlert`, `SerialGap`, `PersonEdge`, `ValidationScore` populated.
5. Dashboard URL loads behind login; each API route returns JSON; `/resolve`
   returns 403 for the Analyst user and data + an `AccessAudit` row for the
   IO user.
6. Stratus Audit Logs show object-access entries (PII/ePHI proof — screenshot
   for governance).

## 12. Troubleshooting quick table

| Symptom | Likely cause | Fix |
|---|---|---|
| ZCQL returns exactly 300 rows | Page cap | Always use `zcql_all()` (already the case in our code); never raw `execute_query` for scans. |
| `insert_rows` fails mid-batch | Batch too large / mandatory-column violation | Batches are 200 in `common/db.py`; check Quarantine-style reasons; loosen `Mandatory` on derived tables (§2). |
| Same person, two hashes | `PERSON_SALT` differs across functions | Set the identical value everywhere; re-run pipeline (silver rebuild re-hashes). |
| Signals rule never fires | Publisher created but rule filter mismatch, or event type wrong | Test with filter = *all events* first, then tighten. |
| Function can't see the bucket | Bucket name mismatch | `RAW_BUCKET` env var vs actual globally-unique name. |
| Job target dropdown empty | Function type isn't Job, or not yet deployed | Only deployed **Job Functions** appear; redeploy and refresh. |
| Circuits missing from console | India/EU/AU/CA DC | Expected — use the orchestrator function (§0.3). |
| CrimeNo shows as `1.04430006e+17` anywhere | Column or pandas read as numeric | Data Store column must be Text; local reads need `dtype={'CrimeNo': str}`. |
