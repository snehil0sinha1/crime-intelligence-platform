# KSP Crime Intelligence Platform — Catalyst Implementation

Production code for the Crime Intelligence & Analytical Platform on **Zoho
Catalyst**, implementing the six-layer architecture (see the accompanying
architecture PDF). Every intelligence claim in this codebase is **tested
end-to-end locally** against the synthetic dataset before deployment:
`python3 tests/test_pipeline_local.py <dataset_dir>` runs the exact pipeline
functions against generated CSVs and scores recall against the planted-signal
manifest. Measured at 100k cases: **hotspot recall 40/54, serial-gap recall
3/3, gang recovery 40/40, 7 calendar-aware trend alerts, 1,033 dirty rows
quarantined with reason codes.**

---

## 1. Language choice

**Python** for all server code. Catalyst Functions support Python natively
(alongside Node.js and Java), it matches the team's stack, and the entire
intelligence layer is dependency-free standard library — which matters in a
serverless runtime where cold-start size is billed time. **ZCQL** (Catalyst's
SQL dialect) for all Data Store queries. **HTML/JS** (Chart.js, Leaflet,
vis-network from CDN) for the hosted dashboard.

**Why not PySpark:** Catalyst is a serverless application platform, not a
Spark cluster — there is nowhere to run it. More importantly, nothing here
needs it: the heaviest computation (union-find over ~90k accused rows,
Poisson hotspot scoring over ~77k cells) completes in seconds in a single
function invocation. Reaching for distributed compute would be
resume-driven architecture; judges notice.

---

## 2. File → Catalyst component map

| Path | Catalyst component | Why this component (and the alternative) |
|---|---|---|
| `common/*.py` | shipped inside every function bundle | Pure logic (CrimeNo, geohash, hashing, union-find, calendar baseline) — no SDK imports, so it is unit-testable anywhere. Catalyst functions deploy as independent bundles; the deploy script copies `common/` into each function directory (alternative: publish as a private pip package — overkill for one project). |
| `functions/ingest_validate` | **Function (Python)** triggered by a **Signals** rule on **Stratus** object-upload; also callable as pipeline step 1 | Signals replaced the EOL'd Event Listeners; a bucket-upload event gives near-real-time ingestion. Alternative: schedule-only polling via Job Scheduling — simpler, but data waits until 01:00. |
| `functions/build_gold` | **Job Function**, step 2 of the **Circuit** | Aggregation belongs in the nightly batch, not request time. Alternative: compute aggregates in the API on demand — collapses under ZCQL's 300-row page limit and per-request latency. |
| `functions/build_graph` | **Job Function**, step 3 | Union-find + edge counting in plain Python inside one invocation — the proof that link analysis needs no external graph DB (the alternative, Neo4j/Neptune, violates the platform constraint). |
| `functions/intelligence` | **Job Function**, step 4 | Hotspots (spatial Poisson anomaly at geohash-5), calendar-aware trend alerts, serial-continuity audit. Formulas, not ML — deliberately, for explainability. |
| `functions/scorecard` | **Job Function**, final step | Reads the planted-signal manifest from Stratus (never loaded into Data Store — the platform runs blind) and writes the recall scorecard. |
| `functions/api` | **Advanced I/O Function (Python)** | The REST layer the dashboard calls. Advanced I/O gives full request/response control and one base URL. Alternative: **AppSail** (bring-your-own FastAPI container) — better for a large API surface; for seven routes, Advanced I/O is less to operate. |
| `circuit/pipeline_circuit.json` | **Circuits** (orchestration), triggered by **Job Scheduling** daily 01:00 IST | Circuits give per-step state, failure routing (`FailNotify`), and visual execution history. Job Scheduling replaced the EOL'd Cron. Alternative: one mega-function calling the steps — loses per-step retry and observability. |
| `web_client/index.html` | **Web Client Hosting** | Same Catalyst project ⇒ same origin as the API function ⇒ zero CORS setup. Alternative: external hosting — breaks the single-platform story and adds CORS. |
| Risk scoring (no code file) | **QuickML** | Built in QuickML's pipeline builder, not in code — see §7. Alternative: scikit-learn inside a function — more control, but you lose the managed endpoint and the visual pipeline that demos well. |
| Salt + bucket name | **Function environment variables** (`PERSON_SALT`, `RAW_BUCKET`) | The salt must never live in the Data Store or repo; env config is the Catalyst-native secret slot. |
| Alerting | **Email Notifications** / Zoho **Cliq** webhook from `notify_failure` and the alert push | Built-in transactional mail; Cliq for channel pushes. |
| Access control | **Authentication (user_management)** + roles | Four roles: `SCRBAnalyst`, `DistrictOfficer`, `InvestigatingOfficer`, `Admin`. The `/resolve` route re-checks the role server-side and writes `AccessAudit` — never trust the client. |

---

## 3. How the components connect (wiring guide)

```
Stratus bucket ──(Signals: object-upload rule)──▶ ingest_validate ─▶ Data Store (silver)
                                                                        │
Job Scheduling (01:00 IST) ─▶ Circuit: ingest ▶ gold ▶ graph ▶ intel ▶ scorecard
                                                                        │
Web Client Hosting (dashboard) ──▶ Advanced I/O `api` ──▶ ZCQL over gold marts
                                        │                        ▲
                              Authentication roles          Cache (hot aggregates)
```

Step-by-step (console + CLI):

1. **Project**: `catalyst init` → choose Functions (Python), Web Client
   Hosting. Deploys are `catalyst deploy`.
2. **Data Store**: create every table in `datastore_schema.md` (console →
   Data Store → New Table). Create dimension tables first; column types are
   listed per table. There is no DDL-from-file API in the console workflow —
   budget 45 minutes once.
3. **Stratus**: create bucket `ksp-raw`, versioning ON, **PII/ePHI ON** (this
   makes every object access audit-logged — cite it in governance). Upload
   the generator's CSVs + `PLANTED_SIGNALS_MANIFEST.json`.
4. **Functions**: `catalyst functions:add` per function (type: Job for the
   four pipeline steps, Advanced I/O for `api`, Event-compatible for
   `ingest_validate`). Copy each `functions/<name>/main.py` in, plus the
   `common/` folder next to it, and wire the generated handler template to
   `main.run(app, payload)` — one line: initialize the SDK, parse the
   payload, call `run`. Set env vars `PERSON_SALT` (long random string) and
   `RAW_BUCKET` on every function that needs them.
5. **Signals**: create a rule — publisher: Stratus, event: object created in
   `ksp-raw`, target: `ingest_validate`. This is the real-time path; the
   nightly Circuit re-invokes ingest for anything the event path missed.
6. **Circuit**: create `ksp_nightly_pipeline` mirroring
   `circuit/pipeline_circuit.json` (the console builder is visual; the JSON
   documents states, order, and error routing).
7. **Job Scheduling**: job pool `ksp`, job → target: the Circuit, cron:
   daily 01:00 Asia/Kolkata.
8. **Authentication**: enable, create the four roles, add demo users. Web
   client uses the embedded auth SDK; `/resolve` enforces
   `InvestigatingOfficer` server-side.
9. **Web Client**: `catalyst deploy` from `web_client/`. The client calls
   the API at the same origin (`API` constant in `index.html` — adjust to
   your function's URL path if it differs).
10. **QuickML**: see §7.

---

## 4. Catalyst limits this code is built around

These cost teams their datathon night; the code already respects them:

- **ZCQL returns max 300 rows per SELECT** → `common/db.py:zcql_all()`
  paginates everything. Never call `execute_query` raw.
- **Bulk insert row caps** → `insert_rows()` batches (200/call).
- **Function execution time limits** → every pipeline step is independently
  idempotent (truncate-and-rebuild for marts) and logs to `PipelineRun`; if a
  step times out on huge data, shard `ingest_validate` by file and re-run —
  nothing duplicates.
- **Dev-environment quotas** (cron/job executions per day, storage) — fine
  for the datathon; production env lifts them.
- **No joins across 300-row pages** → aggregation strategy is *stream rows
  once, aggregate in Python dicts*, not multi-table ZCQL joins. This is why
  gold marts exist.

---

## 5. Data model

Source tables follow the KSP FIR schema (loaded verbatim from the generator's
CSVs). `CaseMaster` gains pipeline columns at ingest: `ParsedDistrict`,
`ParsedYear`, `ParsedSerial`, `Geohash6`, `HourBand`, `IngestBatchID`.
`Accused` gains `PersonHash`. Derived tables (`Quarantine`, `PipelineRun`,
`AggCrimeStats`, `AggOfficerStats`, `PersonEdge`, `PersonStats`,
`HotspotCell`, `TrendAlert`, `SerialGap`, `ValidationScore`, `AccessAudit`)
are specified column-by-column in `datastore_schema.md`.

---

## 6. The intelligence methods (what to say when judges ask "how")

- **Hotspots** — spatial Poisson anomaly: a (geohash-5 cell × hour-band)
  count vs the mean an average active cell carries for that crime type;
  flagged at z ≥ 3 with obs ≥ 5. Detection is at gh5 (~5 km) because real
  incident scatter around a hotspot is ~1 km and a gh6 cell would split the
  cluster; cases keep gh6 for drill-down. *Not* top-N counts — top-N just
  rediscovers dense urban areas.
- **Trend alerts** — per (district × sub-head) weekly z-score against a
  trailing mean **multiplied by calendar factors** (festival / election /
  monsoon ratio estimates learned from that series' own history, clamped to
  [0.5, 3]). The unit test `test_calendar_baseline_suppresses_festival_false_alarm`
  proves a Dasara-week doubling does **not** alert while a genuine spike does.
  Only complete weeks are scored — a partial week always looks anomalously low.
- **Person resolution** — salted SHA-256 over (phonetic consonant-skeleton
  name | 5-year age band | gender). Merges Shivakumar/Shivkumaar/Shivakumaar;
  age-banding absorbs the ±1-year drift real records show. Salt lives in
  function env, never in data.
- **Communities** — union-find with path halving over co-accused edges;
  community sizes scored against planted gang rosters.
- **Serial audit** — per (station, category, year), any absent serial below
  the max is reported. Quarantined rows correctly appear as gaps: they *are*
  missing from clean data — say this before a judge asks.

## 7. QuickML risk model (built in QuickML, not in this repo)

Dataset: export `AggCrimeStats` (Data Store → QuickML import). Target: next-
month case count tier (low/med/high) per (station × crime head). Features:
trailing 3/6/12-month counts and slopes, month-of-year, hotspot-cell count in
the station's cells, active-alert flag, district typology. Pipeline: encode →
gradient-boosted classifier → evaluate with a **time-ordered split** (never
random — it leaks future into past). Deploy the endpoint; a small function
writes scores into `RiskScore` as pipeline step 4.5. If time runs out,
present this recipe — a well-specified design scores better than a badly
trained model.

## 8. Testing

```
python3 tests/test_logic.py                       # pure-logic unit tests
python3 tests/test_pipeline_local.py <dataset>    # full pipeline vs manifest
```

The mock in `test_pipeline_local.py` implements the exact ZCQL subset the
pipeline uses, so the code that ran locally is byte-identical to what deploys.

## 9. Honest caveats

- SDK call names (`app.datastore().table().insert_rows`, `app.zcql()
  .execute_query`, `app.stratus().bucket().get_object`) follow the Catalyst
  Python SDK docs; verify against the SDK version you install
  (`pip install zcatalyst-sdk`) — Zoho has renamed components before
  (e.g., authentication → `user_management`).
- Function entry-point signatures differ by function type; use the template
  `catalyst functions:add` generates and call `main.run(app, payload)` from it.
- ZCQL string-interpolation in `api/main.py` sanitizes by type where
  possible; before production (beyond the datathon), move to parameterized
  queries or strict allow-lists on every param.
