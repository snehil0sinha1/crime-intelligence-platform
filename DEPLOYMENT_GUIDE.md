# Deployment Guide — KSP Crime Intelligence Platform on Zoho Catalyst

Companion to the README. The README explains what each component is for; this is the operator's manual — every console screen, every CLI prompt, and which option to pick at each choice point. Both GUI and CLI paths are given where they exist; use whichever your team prefers, but note the steps marked GUI-only or CLI-only, since those aren't optional.

Read §0.3 before anything else if your Catalyst account is on the India data center — it changes how the pipeline gets orchestrated.

---

## 0. Prerequisites and environment decisions

### 0.1 Accounts and tooling

You'll need a Zoho account with Catalyst access at console.catalyst.zoho.com. One team member creates the project and invites the rest under Settings → Project Members.

Locally you need Node.js 14 or later (the CLI ships as an npm package even though our functions are Python) and Python 3.9+ for running tests. Install and authenticate the CLI:

```bash
npm install -g zcatalyst-cli
catalyst --version
catalyst login          # opens a browser; authenticates the CLI to your account
```

### 0.2 Development vs Production

Every Catalyst project starts with a Development environment; Production is a separate deployment you promote to later. Stay in Development for the entire datathon — it's free within reasonable quotas (function invocations, Data Store rows, storage), and everything including the deployed web client URL works there. Promoting to Production requires payment setup and buys nothing for judging, so don't bother. All the steps below happen in Development.

### 0.3 Data-center caveat (India DC) — read this first

Catalyst's Circuits component isn't available on the EU, AU, IN, and CA data centers, and Job Scheduling on those DCs can't target a Circuit either. If your account is on the India DC, which is likely for a Karnataka datathon, the nightly pipeline needs to be orchestrated differently.

The fix is a single orchestrator Job Function instead of a Circuit. Create one extra Job Function — `pipeline_orchestrator` — whose body calls the five step modules in order: `ingest_validate → build_gold → build_graph → intelligence → scorecard`, stopping on the first failure and logging each step to `PipelineRun`. This function already ships in the repo at `functions/pipeline_orchestrator/main.py`. It imports each step's `run(app, payload)` and calls them in sequence, supports a `skip` list (useful when Signals has already ingested everything in real time and the nightly run shouldn't repeat that step), and is covered by the local test harness for both the success path and the stop-on-failure path. The `circuit/pipeline_circuit.json` file then just documents the flow — and doubles as the real Circuit definition if you ever deploy on a DC where Circuits exist. Everything else in this guide is DC-independent.

The one trade-off: a single function's execution-time budget now has to cover the whole pipeline instead of getting a budget per step. At our benchmark of roughly 2 minutes for 100k cases locally, that's comfortable. If the dataset grows by 10x, split it into two scheduled jobs — ingest+gold, then graph+intel+scorecard, 30 minutes apart — which is exactly the staggered 01:00/01:30/02:15 cron design already in the architecture PDF.

---

## 1. Create the project

**Console:** Create Project → name it `ksp-crime-intel` → the project opens with every service visible in the left menu (Cloud Scale, Serverless, Signals, Job Scheduling, QuickML, and so on).

**CLI:**
```bash
mkdir ksp-crime-intel && cd ksp-crime-intel
catalyst init
```

Here's what to pick at each prompt:

| Prompt | Pick |
|---|---|
| Associate with project | Create new project → `ksp-crime-intel` (or select the one already made in the console) |
| Component(s) to initialize | Functions and Client (spacebar to multi-select). Functions covers all six backend pieces, Client is the dashboard for Web Client Hosting. Skip AppSail — the API here is an Advanced I/O function, not a container. |
| First function's stack | Python, latest runtime offered |
| First function's type | Advanced I/O — make this the `api` function, covered in §4 |
| Client template | Plain/basic web app — we ship our own `index.html`, no framework scaffold needed |

This creates `functions/` and `client/` directories, plus `catalyst.json` (project config — commit this) and `.catalystrc` (org binding, don't commit this).

---

## 2. Data Store — create the tables

This part is GUI-only in practice; there's no table-DDL-from-file deploy in the CLI workflow, so budget about 45 minutes for creating tables by hand once.

Console → Cloud Scale → Data Store → Create Table. Work through every table in `datastore_schema.md`, dimensions first (State, District, Unit, and so on), then the transactional tables, then the derived ones.

A few things you'll need to decide per table:

- ID columns are `Int`, or `BigInt` for `CaseMasterID` once you're at real scale.
- `CrimeNo`, hash columns, and `Geohash6` are `Text`, never numeric — `CrimeNo` in particular carries leading-digit semantics and can run to 18 digits, which overflows `Int`.
- `BriefFacts` is `Text` with a generous max length for free-form notes.
- Turn `Mandatory` on only for true primary/foreign keys on source tables, and leave it off everywhere in derived tables — those get truncated and rebuilt by the pipeline, and a strict mandatory column turns one partial insert into a hard failure mid-run.
- If column-level encryption is offered, turn it on for `AccusedName`, `VictimName`, and `ComplainantName` — defense in depth on top of the hash-spine identity design.
- Leave the Data Store audit/telemetry options at their defaults. Row-level audit adds write cost on every table, and the sensitive path is already covered explicitly by `AccessAudit`.

Create `Quarantine` and `PipelineRun` early among the derived tables — the very first ingest run needs both to exist.

If you want data visible before the ingest function is deployed, each table's page has an Import option that accepts CSV directly — handy for the small dimension tables. Leave `CaseMaster` and its children to the function itself, since that's what adds the computed columns.

---

## 3. Stratus — the raw-data bucket

Console → Cloud Scale → Storage → Stratus → Create Bucket.

Name it something like `ksp-raw-<team>` — bucket names are globally unique across all of Catalyst, so plain `ksp-raw` is probably already taken. Whatever you pick, set it as the `RAW_BUCKET` env var on every function later (§4.4).

For the permission template, pick the most restrictive one offered (private/authorized access). Raw FIR extracts shouldn't ever be world-readable, and functions reach the bucket through the server SDK with admin scope regardless, so public access buys nothing. Templates can be loosened later if needed — start closed.

Turn versioning on. Re-uploading a corrected `CaseMaster.csv` then preserves the prior version, and an accidental overwrite of evidence-grade raw data becomes recoverable rather than gone. The storage cost for old CSV versions is trivial. Leave versioning off only for genuinely scratch buckets.

Turn on Data Encryption — at rest and in flight, non-negotiable for police data, and it costs nothing operationally.

Turn on PII/ePHI. This is worth calling out specifically: with it enabled, every access to every object gets written to Audit Logs automatically. It exists for HIPAA-style compliance, which happens to be exactly the right posture for FIR data containing names, caste, and religion fields.

Turn on Safety Scanning — background malware scanning, harmless upload deleted and admins notified if something malicious shows up.

Turn caching (CDN) off. Caching creates an edge-delivery URL meant for serving objects to end users, like media or static sites. This bucket is a private data lake read only by functions; a CDN URL here would just be extra attack surface for no benefit.

Once the bucket exists, upload all 27 generator CSVs plus `PLANTED_SIGNALS_MANIFEST.json` through Upload Object. Keep them at the bucket root — the ingest function addresses objects as `CaseMaster.csv` with no path prefix. Stratus does support directory-like paths if you want to organize by batch later; just pass the prefix through the pipeline payload if you do.

Bucket creation itself has to happen in the console, but object upload can be scripted afterward through the Stratus SDK — useful for re-uploading a regenerated dataset:

```python
bucket.put_object("CaseMaster.csv", open("CaseMaster.csv","rb"))  # server SDK, admin scope
```

---

## 4. Functions — the six backend pieces

### 4.1 Function types

The CLI offers Basic I/O, Advanced I/O, Event, Cron, Browser Logic, and Integration at init time; Job Functions are the type Job Scheduling actually targets. Here's how each of ours maps:

- `api` is Advanced I/O. It's a REST layer with multiple routes, query params, and JSON bodies, and Advanced I/O gives native HTTP request/response handling (the Python template is Flask-based) under one base URL for all seven routes. Basic I/O would force one function per route with string-only params, which doesn't work for something like `/network`.
- `ingest_validate` is Event type, invokable by a Signals rule. If you'd rather skip the event-driven path entirely, make it a Job Function instead and drop §5 — one less moving part, at the cost of losing the near-real-time ingestion story.
- `build_gold`, `build_graph`, `intelligence`, `scorecard`, and `pipeline_orchestrator` are all Job Functions — that's the type Job Scheduling pools can target, and they receive `job_details` (your params) plus `context` (execution budget and success/failure signaling). Don't create any Cron-type functions; that path is deprecated.

### 4.2 CLI creation

Java and Python functions can only be created and coded through the CLI, not the console editor. From the project root:

```bash
catalyst functions:add
```

Run this once per function. At each prompt: stack is Python (latest runtime listed), type comes from the table in §4.1, and the reference name should be exactly `api`, `ingest_validate`, `build_gold`, `build_graph`, `intelligence`, `scorecard`, or `pipeline_orchestrator` — these names surface later in the Job Scheduling and Signals dropdowns, so get them right the first time. Say yes to installing the Catalyst SDK, which adds `zcatalyst-sdk` to that function's requirements.

Once every function directory exists, copy in the actual code. Each function deploys as an independent bundle and can't import from a sibling directory, so `common/` needs to be copied into all seven:

```bash
for f in api ingest_validate build_gold build_graph intelligence scorecard pipeline_orchestrator; do
  cp -r ksp_crime_intel/common functions/$f/
done
```

`pipeline_orchestrator` needs one extra step — its bundle has to carry the five step modules it calls, packaged as a `steps/` module. The orchestrator's loader tries `steps.<name>` first and falls back to the repo layout for local tests:

```bash
mkdir -p functions/pipeline_orchestrator/steps
touch functions/pipeline_orchestrator/steps/__init__.py
for s in ingest_validate build_gold build_graph intelligence scorecard; do
  cp ksp_crime_intel/functions/$s/main.py functions/pipeline_orchestrator/steps/$s.py
done
```

Worth remembering: if you edit a step's logic later, redeploy both that step's function and the orchestrator (re-running the copy above), or the nightly run will keep executing stale code while manual invocations of the step run the new version.

Next, wire the generated handler template to our entry point — it's one line of glue per function. For a Job Function:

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

For the Advanced I/O `api` function, the template is a Flask app — route everything into our dispatcher:

```python
@app.route("/<path:p>", methods=["GET", "POST"])
def route_all(p):
    capp = zcatalyst_sdk.initialize()
    user = {}  # populate from Authentication SDK once roles are set (§8)
    return jsonify(handle(capp, "/" + p, request.args.to_dict(), user))
```

Keep each function's `requirements.txt` down to just `zcatalyst-sdk` — the code is standard-library only on purpose, for a small bundle and a fast cold start.

### 4.3 Deploy

```bash
catalyst deploy                # deploys all functions + client
catalyst deploy --only functions/build_gold    # or one at a time
```

The GUI alternative is console → Serverless → Functions → the function → upload the zipped bundle, which works fine for updates, but initial creation of Python functions has to go through the CLI.

### 4.4 Environment variables

Console → Serverless → Functions → select the function → Configuration/Environment Variables. Set these on every function that needs them:

| Variable | Value | Why it matters |
|---|---|---|
| `PERSON_SALT` | A long random string, e.g. `openssl rand -hex 32` — generate it once, use the identical value everywhere | Different salts across functions would silently produce different hashes for the same person, quietly breaking entity resolution. The salt lives only here, never in Data Store, never in the repo. |
| `RAW_BUCKET` | Your actual bucket name from §3 | The code defaults to `ksp-raw`, but your globally-unique bucket name will almost certainly differ. |
| `ALERT_EMAIL`, `ALERT_FROM`, `CLIQ_WEBHOOK` | Recipient address, a Catalyst-Mail-configured sender, a Cliq incoming-webhook URL — only needed on `notify_failure` | All optional. Without them the function just falls back to logging into `NotificationLog`, so alerting stays demo-able without setting up mail. |

### 4.5 Testing before deploy

```bash
catalyst serve      # serves Basic/Advanced I/O functions on localhost — test the api routes
```

Job and Event functions can't be served locally since they're invoked internally by the platform, not over HTTP. That's exactly why the repo ships `tests/test_pipeline_local.py`, which runs the identical `run()` logic against CSVs through a mock SDK. Run it before every deploy — it's the fast feedback loop.

---

## 5. Signals — event-driven ingestion

This part is GUI-only, configured entirely in the console.

**Publisher:** Signals → Publishers → Add Publisher → type Catalyst Publishers → service Stratus → API name `ksp_raw_events` (no spaces or hyphens, 50 characters max, can't start with a digit). Organization and Project auto-fill to the current ones. Turn Event Ordering on — this guarantees events arrive in upload order, which matters because dimension CSVs need to ingest before fact CSVs, and with ordering enabled, uploading in FK order means processing happens in FK order too.

**Rule:** Signals → Rules → Add Rule → name it `ingest_on_upload` → Choose Events → your Stratus publisher → the object created/uploaded event. Set the filter to "events matching certain conditions" and condition on the bucket name matching yours and the object key ending in `.csv` — without this, the manifest JSON upload also triggers ingestion (harmless, just noisy), and any future bucket writes would too.

**Target:** add a target of type Function pointing at `ingest_validate`. Set delivery mode to Queue (immediate, per-event) rather than Batch — ingestion should start the moment a file lands, and Batch is meant for digest-style consumers. Set retries to 2, spaced a few minutes apart; more than that just multiplies quarantine noise on a file that's repeatedly failing rather than fixing anything. A rule supports up to 5 targets and we only need the one.

If you decide to skip Signals entirely, the nightly job's ingest step still picks files up on its own schedule — you only lose the real-time claim, nothing breaks.

---

## 6. Job Scheduling — the nightly pipeline

Console → Job Scheduling → Start Exploring.

Create a Job Pool named `ksp_pool` with type Functions — the pool type has to match the target type, and on the India DC, Circuit-type pools aren't available anyway (see §0.3). Default capacity and concurrency settings are fine; this pipeline only ever needs one job running at a time.

For the cron, use a Pre-defined Cron built in the console's calendar-style builder rather than writing a cron expression by hand — that's only needed for genuinely irregular schedules. Set it to recurring, every day, execution time 01:00, timezone Asia/Kolkata. The job it submits targets the Function `pipeline_orchestrator` with params `{"batch_id": "nightly"}`, and retries at the cron level should be 0 — the orchestrator already handles per-step failure internally, and a blind whole-pipeline retry would just re-run steps that already succeeded. They're idempotent, so it's safe, just wasteful.

For the demo itself, don't wait for 01:00 — go to Jobs → Create Job, pick pool `ksp_pool`, target `pipeline_orchestrator`, and submit manually. The dashboard shows per-job status and duration, which is worth a screenshot for the deck; it pairs naturally with the `PipelineRun` table as your observability story.

---

## 7. Cache — hot aggregates (optional, about 10 minutes)

Console → Cloud Scale → Cache → create a Segment named `hot`. Set the default TTL to around 25 hours, so entries always outlive the gap between nightly refreshes and never end up serving week-old numbers if a run happens to fail twice in a row. Populate it at the end of `build_gold` via `app.cache().segment(...).put(...)`; the `api` function checks cache before falling back to ZCQL for `/stats` with no params. Skip this whole section if time is short — the dashboard still works without it, just a little slower on first load.

---

## 8. Authentication — roles and the de-anonymisation gate

Console → Cloud Scale → Authentication.

Use email/password as the sign-in method and skip social logins — wrong optics for a police tool, and it's more setup for no benefit here. Create four roles under Authentication → Roles: `SCRBAnalyst`, `DistrictOfficer`, `InvestigatingOfficer`, `Admin`, then add one demo user per role under Authentication → Users, so judges can actually watch the gate work rather than take it on faith. Enable hosted/embedded sign-in for the web client, which gets you a login screen with no custom auth code to write.

In the `api` function, resolve the caller through the SDK's `user_management` (`app.user_management().get_current_user()`) and pass `{"role_name": ..., "user_id": ...}` into `handle()`. The `/resolve` route already enforces `InvestigatingOfficer` there and writes to `AccessAudit`. That check has to stay server-side — hiding the button in the UI isn't a real control, it's theater.

---

## 9. Web Client Hosting — the dashboard

Copy `web_client/index.html` into the CLI-generated `client/` directory, replacing the scaffold's index, keep `client-package.json` as generated, then deploy:

```bash
catalyst deploy --only client        # or just: catalyst deploy
```

The Web Client Hosting console page shows the hosted URL once it's live — that's your deployed link for the slide deck.

One thing to adjust: the `API` constant at the top of `index.html` needs to match your Advanced I/O function's actual URL path. Same-origin (the `/server/api/...` pattern) means no CORS work is needed, but confirm the exact base path from the function's URL shown in the console after deploy, and test a route or two directly in the browser first — `<base>/alerts` should come back as JSON.

---

## 10. QuickML — the risk model

This part is GUI-only. Console → QuickML → create a workspace → Import dataset from Data Store → table `AggCrimeStats`.

In the pipeline builder: set the problem type to Classification, with the target being next-month tier (low/medium/high) — either add that label column to the mart export ahead of time, or derive it in QuickML's preprocessing stage. For preprocessing, encode `DistrictID` and `CrimeSubHeadID` as categorical rather than numeric, since those IDs carry no ordinal meaning; there's nothing to impute since the mart has no nulls. For the algorithm, use the gradient-boosted trees family if it's offered, otherwise Random Forest — skip anything neural, this is small tabular data and doesn't need it.

The validation split matters more than the algorithm choice here: it needs to be time-ordered, never random. If the builder only offers a random split, hold out the last 3 months yourself as a separate dataset and evaluate on that instead — a random split leaks future data into training and produces an accuracy number that won't survive a question from anyone who actually knows ML.

Once trained, deploy the model to an endpoint. A small Job Function then calls it monthly and writes into `RiskScore`. If you run out of time before this gets built, present the design from README §7 instead — a well-specified plan for a model beats a model that was trained and validated badly.

---

## 11. Verification checklist

Run through this top to bottom before the demo:

1. `python3 tests/test_logic.py` and `python3 tests/test_pipeline_local.py <dataset>` both pass locally.
2. All functions are deployed, and env vars are set on every single one — `PERSON_SALT` identical everywhere.
3. Upload one CSV to the bucket, confirm the Signals rule fires — `ingest_validate` shows up in console → Serverless → Logs, and `Quarantine`/`CaseMaster` both gain rows.
4. Submit a manual job and confirm all five steps log to `PipelineRun`, with `HotspotCell`, `TrendAlert`, `SerialGap`, `PersonEdge`, and `ValidationScore` all populated afterward.
5. The dashboard URL loads behind login, every API route returns JSON, and `/resolve` returns 403 for the Analyst user but real data plus an `AccessAudit` row for the Investigating Officer user.
6. Stratus Audit Logs show object-access entries — that's your PII/ePHI proof, worth a screenshot for the governance slide.

## 12. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| ZCQL returns exactly 300 rows | Page cap | Use `zcql_all()` everywhere (already the case in our code) — never call raw `execute_query` for a scan. |
| `insert_rows` fails partway through | Batch too large, or a mandatory-column violation | Batches are already capped at 200 in `common/db.py`; check for Quarantine-style reasons, and loosen `Mandatory` on derived tables per §2. |
| Same person shows up under two hashes | `PERSON_SALT` differs across functions | Set the identical value everywhere and re-run the pipeline — a silver rebuild re-hashes everyone. |
| Signals rule never fires | Publisher exists but the rule's filter is mismatched, or the event type is wrong | Temporarily set the filter to "all events" to confirm the rule fires at all, then tighten it back up. |
| Function can't see the bucket | Bucket name mismatch | Check `RAW_BUCKET` against the bucket's actual globally-unique name. |
| Job target dropdown is empty | The function isn't a Job type, or hasn't been deployed yet | Only deployed Job Functions show up here — redeploy and refresh. |
| Circuits missing from the console | You're on the India/EU/AU/CA data center | Expected — use the orchestrator function from §0.3 instead. |
| `CrimeNo` shows up as `1.04430006e+17` anywhere | Got read or stored as numeric somewhere | The Data Store column must be Text, and local reads need `dtype={'CrimeNo': str}`. |
