# KSP Crime Intelligence Platform — Catalyst Implementation

This is the production code for the Crime Intelligence & Analytical Platform, built on Zoho Catalyst, implementing the six-layer architecture described in the accompanying architecture PDF.

Every intelligence claim here is tested end-to-end against a synthetic dataset before anything gets deployed. Run `python3 tests/test_pipeline_local.py <dataset_dir>` and it walks the exact pipeline functions over generated CSVs, then scores recall against the planted-signal manifest. At 100k cases the numbers hold at: hotspot recall 40/54, serial-gap recall 3/3, gang recovery 40/40, 7 calendar-aware trend alerts, and 1,033 dirty rows quarantined with reason codes attached.

---

## 1. Language and stack

Server code is Python throughout. Catalyst Functions support it natively, it's the team's stack already, and the whole intelligence layer runs on the standard library with no external dependencies — worth caring about in a serverless runtime where cold-start size is billed time. Data Store queries go through ZCQL, Catalyst's SQL dialect. The dashboard is plain HTML/JS with Chart.js, Leaflet, and vis-network pulled from CDN.

There's no Spark anywhere in this stack, and there doesn't need to be. Catalyst is a serverless application platform, not a cluster you can point Spark at, and the heaviest thing we compute — union-find over roughly 90k accused rows, Poisson hotspot scoring across ~77k cells — finishes in a few seconds inside a single function invocation. A single Python process handles this fine.

---

## 2. What runs where

| Path | Runs as |
|---|---|
| `common/*.py` | Shipped inside every function bundle. Pure logic — CrimeNo parsing, geohash, hashing, union-find, calendar baseline — with no SDK imports, so it's unit-testable on its own. Catalyst functions deploy as independent bundles, so the deploy script copies `common/` into each function directory rather than us maintaining a shared package. |
| `functions/ingest_validate` | A Function triggered by a Signals rule on Stratus object-upload, and also callable directly as pipeline step 1. Signals gives us near-real-time ingestion the moment a file lands. |
| `functions/build_gold` | Job Function, step 2 of the nightly run. Aggregation happens in batch, not at request time — computing it live in the API would blow past ZCQL's 300-row page limit under any real load. |
| `functions/build_graph` | Job Function, step 3. Union-find and edge counting, done in plain Python inside one invocation — no external graph database involved. |
| `functions/intelligence` | Job Function, step 4. Hotspot detection (spatial Poisson anomaly at geohash-5), calendar-aware trend alerts, and the serial-continuity audit. All formula-driven rather than ML here, deliberately, so every flag is explainable. |
| `functions/scorecard` | Job Function, final step. Reads the planted-signal manifest straight from Stratus — it's never loaded into Data Store, so the pipeline scores itself blind — and writes the recall scorecard. |
| `functions/api` | Advanced I/O Function. This is the REST layer the dashboard calls; Advanced I/O gives full request/response control under one base URL, which suits seven routes better than standing up a container for them. |
| `circuit/pipeline_circuit.json` | The Circuit definition, triggered daily at 01:00 IST by Job Scheduling, where Circuits are available. It gives per-step state, failure routing, and visual execution history instead of one opaque function call. |
| `web_client/index.html` | Web Client Hosting, same Catalyst project as the API — same origin, so there's no CORS configuration to write. |
| Risk scoring | Built in QuickML's pipeline builder rather than as a code file — see §7. |
| `PERSON_SALT`, `RAW_BUCKET` | Function environment variables. The salt never touches Data Store or the repo; env config is Catalyst's native secret slot. |
| Alerting | Catalyst's built-in Email Notifications, plus a Cliq webhook from `notify_failure` for channel pushes. |
| Access control | Authentication (`user_management`) with four roles — `SCRBAnalyst`, `DistrictOfficer`, `InvestigatingOfficer`, `Admin`. The `/resolve` route re-checks the role server-side and writes to `AccessAudit` on every call; nothing about that check is trusted from the client. |

---

## 3. How it's wired together

```
Stratus bucket ──(Signals: object-upload rule)──▶ ingest_validate ─▶ Data Store (silver)
                                                                        │
Job Scheduling (01:00 IST) ─▶ Circuit: ingest ▶ gold ▶ graph ▶ intel ▶ scorecard
                                                                        │
Web Client Hosting (dashboard) ──▶ Advanced I/O `api` ──▶ ZCQL over gold marts
                                        │                        ▲
                              Authentication roles          Cache (hot aggregates)
```

The step-by-step console and CLI walkthrough for setting this up lives in `DEPLOYMENT_GUIDE.md`.

---

## 4. Catalyst limits this code was built around

A few platform constraints shaped the code directly, and it's worth knowing them going in:

ZCQL caps any single SELECT at 300 rows, so `common/db.py:zcql_all()` paginates every query for you — nothing should ever call `execute_query` raw for a scan. Bulk inserts are batched at 200 rows per call inside `insert_rows()`. Every pipeline step is written to be independently idempotent (marts are truncated and rebuilt rather than upserted) and logs to `PipelineRun`, so if a step ever times out on a much larger dataset, you can shard `ingest_validate` by file and re-run without anything duplicating. Development-environment quotas on job/cron executions and storage are generous enough for a datathon; Production lifts them further. And because ZCQL can't join across paginated results, the aggregation strategy throughout is to stream rows once and aggregate in Python dicts rather than write multi-table joins — that's the whole reason the gold marts exist as a separate layer.

---

## 5. Data model

Source tables follow the KSP FIR schema, loaded verbatim from the generator's CSVs. `CaseMaster` picks up pipeline-added columns at ingest: `ParsedDistrict`, `ParsedYear`, `ParsedSerial`, `Geohash6`, `HourBand`, `IngestBatchID`. `Accused` gains `PersonHash`. The derived tables — `Quarantine`, `PipelineRun`, `AggCrimeStats`, `AggOfficerStats`, `PersonEdge`, `PersonStats`, `HotspotCell`, `TrendAlert`, `SerialGap`, `ValidationScore`, `AccessAudit` — are documented column-by-column in `datastore_schema.md`.

---

## 6. The intelligence methods

This is the part worth being able to explain clearly if anyone asks how the detection actually works.

**Hotspots** use a spatial Poisson anomaly test: for each geohash-5 cell × hour-band, the observed count is compared against the mean an average active cell carries for that crime type, and flagged at z ≥ 3 with at least 5 observations. Detection happens at gh5 (roughly 5 km) rather than gh6, because real incident scatter around a hotspot tends to run about 1 km wide, and a gh6 cell would split a single cluster into pieces. Cases still keep their gh6 value for drill-down. This deliberately isn't top-N by count — top-N just rediscovers wherever population density is highest.

**Trend alerts** score a weekly z-score per district × sub-head against a trailing mean, multiplied by a calendar factor learned from that series' own history (festival, election, and monsoon ratios, clamped to [0.5, 3]) so a predictable seasonal spike doesn't fire a false alarm. The unit test `test_calendar_baseline_suppresses_festival_false_alarm` checks exactly this — a Dasara-week doubling shouldn't alert, while a genuine spike still should. Only complete weeks get scored, since a partial week always reads as anomalously low.

**Person resolution** hashes a salted SHA-256 over the phonetic consonant-skeleton of the name, a 5-year age band, and gender. That's enough to merge spelling variants like Shivakumar/Shivkumaar/Shivakumaar, and the age-banding absorbs the ±1-year drift that shows up in real records. The salt lives only in function environment variables, never in the data itself.

**Communities** come from union-find with path halving over the co-accused edge list, then scored against the planted gang rosters in the manifest.

**Serial audit** checks, per station/category/year, for any serial number below the observed max that never appears. Quarantined rows correctly show up as gaps here — they genuinely are missing from the clean data, which is worth explaining before anyone assumes it's a bug.

## 7. QuickML risk model

This one's built in QuickML's pipeline builder rather than in this repo. The dataset is `AggCrimeStats`, imported straight from Data Store. The target is next-month case-count tier (low/medium/high) per station × crime head, with features drawn from trailing 3/6/12-month counts and slopes, month-of-year, hotspot-cell count in the station's cells, an active-alert flag, and district typology. The pipeline encodes the categorical columns, trains a gradient-boosted classifier, and evaluates on a time-ordered split rather than a random one — a random split leaks future data into training and produces an accuracy number that won't survive scrutiny. Once deployed, a small Job Function calls the endpoint monthly and writes scores into `RiskScore` as an extra pipeline step. If time runs short before this gets built, the design here still stands on its own — a well-specified model that isn't trained yet is a stronger thing to present than a badly validated one.

## 8. Testing

```
python3 tests/test_logic.py                       # pure-logic unit tests
python3 tests/test_pipeline_local.py <dataset>    # full pipeline vs manifest
```

The mock SDK in `test_pipeline_local.py` implements the exact subset of ZCQL the pipeline actually uses, so what runs locally is the same code that deploys — not a simulation of it.

## 9. Honest caveats

The SDK call names used throughout (`app.datastore().table().insert_rows`, `app.zcql().execute_query`, `app.stratus().bucket().get_object`) match the Catalyst Python SDK docs at the time of writing — worth double-checking against whatever version `pip install zcatalyst-sdk` pulls in, since Zoho has renamed components before (authentication became `user_management`, for instance). Function entry-point signatures differ by function type; use whatever template `catalyst functions:add` generates and wire it to `main.run(app, payload)`. And the ZCQL string interpolation in `api/main.py` sanitizes by type where it can, but before this goes anywhere near production, that should move to parameterized queries or a strict allow-list per parameter.
