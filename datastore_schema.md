# Data Store Schema — full table classification and column definitions

Create tables in the Catalyst console (Cloud Scale → Data Store) in the order
of the sections below: **dimensions first, then transaction tables, then
derived tables** — foreign keys must reference tables that already exist.

Catalyst Data Store column types used: `Int`, `Bigint`, `Double`, `Varchar`
(bounded text; give a sensible max length), `Text` (long text), `Date`,
`Datetime`, `Boolean`. Every table automatically carries `ROWID`,
`CREATORID`, `CREATEDTIME`, `MODIFIEDTIME` — never create these yourself.

Conventions:
- All `*ID` columns are `Int` except `CaseMasterID` (`Bigint` — 100k+ rows and
  it is the most-referenced key).
- `CrimeNo` is **Varchar(18), never numeric** — 18 digits overflow `Int` and
  leading digits carry meaning.
- Flags from the source system (`Active`, `IsAccused`, `VictimPolice`,
  `PhysicallyChallenged`) arrive as 0/1 in the CSVs → use `Int` for lossless
  CSV import (`Boolean` also works if you prefer; be consistent).
- Mark `Mandatory` ON only where noted (PK column of each table). Everything
  else stays optional so a partially-populated row never hard-fails a batch
  (rejects are the Quarantine table's job, not the datastore's).

---

## 1. DIMENSION TABLES (19)

Reference/lookup data: small, slowly changing, loaded once at the start,
referenced by ID everywhere else. `Employee` is included here as a (slowly
changing) dimension even though it's larger — it describes *who exists*, not
*what happened*.

Creation order within this section: geography top-down (State → District →
UnitType → Unit), then org (Rank, Designation, Employee, Court), then crime
classification (Act → Section, CrimeHead → CrimeSubHead → CrimeHeadActSection),
then plain lookups.

### State
| Column | Type | Notes |
|---|---|---|
| StateID | Int | PK (Mandatory) |
| StateName | Varchar(100) | |
| NationalityID | Int | |
| Active | Int | 1=active, 0=inactive |

### District
| Column | Type | Notes |
|---|---|---|
| DistrictID | Int | PK |
| DistrictName | Varchar(100) | |
| StateID | Int | FK → State |
| Active | Int | |

### UnitType
| Column | Type | Notes |
|---|---|---|
| UnitTypeID | Int | PK |
| UnitTypeName | Varchar(100) | e.g. Police Station, Circle Office |
| CityDistState | Varchar(20) | operational level |
| Hierarchy | Int | lower = higher authority |
| Active | Int | |

### Unit  (police stations & offices)
| Column | Type | Notes |
|---|---|---|
| UnitID | Int | PK |
| UnitName | Varchar(150) | |
| TypeID | Int | FK → UnitType |
| ParentUnit | Int | self-reference to UnitID; nullable |
| NationalityID | Int | |
| StateID | Int | FK → State |
| DistrictID | Int | FK → District |
| Active | Int | |

### Rank
| Column | Type | Notes |
|---|---|---|
| RankID | Int | PK |
| RankName | Varchar(80) | |
| Hierarchy | Int | lower = higher rank |
| Active | Int | |

### Designation
| Column | Type | Notes |
|---|---|---|
| DesignationID | Int | PK |
| DesignationName | Varchar(100) | |
| Active | Int | |
| SortOrder | Int | display order |

### Employee  (slowly changing dimension)
| Column | Type | Notes |
|---|---|---|
| EmployeeID | Int | PK |
| DistrictID | Int | FK → District |
| UnitID | Int | FK → Unit |
| RankID | Int | FK → Rank |
| DesignationID | Int | FK → Designation |
| KGID | Varchar(20) | Karnataka Govt ID |
| FirstName | Varchar(100) | consider column encryption |
| EmployeeDOB | Date | |
| GenderID | Int | lookup value |
| BloodGroupID | Int | lookup value |
| PhysicallyChallenged | Int | 0/1 |
| AppointmentDate | Date | |

### Court
| Column | Type | Notes |
|---|---|---|
| CourtID | Int | PK |
| CourtName | Varchar(150) | |
| DistrictID | Int | FK → District |
| StateID | Int | FK → State |
| Active | Int | |

### Act
| Column | Type | Notes |
|---|---|---|
| ActCode | Varchar(10) | PK (e.g. BNS, NDPS) |
| ActDescription | Varchar(200) | |
| ShortName | Varchar(30) | |
| Active | Int | |

### Section
| Column | Type | Notes |
|---|---|---|
| ActCode | Varchar(10) | FK → Act |
| SectionCode | Varchar(15) | e.g. 302, 66D — Varchar, sections have letters |
| SectionDescription | Varchar(300) | |
| Active | Int | |

### CrimeHead
| Column | Type | Notes |
|---|---|---|
| CrimeHeadID | Int | PK |
| CrimeGroupName | Varchar(100) | major head, e.g. Crimes Against Body |
| Active | Int | |

### CrimeSubHead
| Column | Type | Notes |
|---|---|---|
| CrimeSubHeadID | Int | PK |
| CrimeHeadID | Int | FK → CrimeHead |
| CrimeHeadName | Varchar(100) | sub-head name (source system's naming) |
| SeqID | Int | display order |

### CrimeHeadActSection  (bridge dimension: head ↔ act-section mapping)
| Column | Type | Notes |
|---|---|---|
| CrimeHeadID | Int | FK → CrimeHead |
| ActCode | Varchar(10) | FK → Act |
| SectionCode | Varchar(15) | |

### CaseCategory
| Column | Type | Notes |
|---|---|---|
| CaseCategoryID | Int | PK — doubles as CrimeNo's first digit (1/3/4/8) |
| LookupValue | Varchar(20) | FIR / UDR / PAR / Zero FIR |

### GravityOffence
| Column | Type | Notes |
|---|---|---|
| GravityOffenceID | Int | PK |
| LookupValue | Varchar(30) | Heinous / Non-Heinous |

### CaseStatusMaster
| Column | Type | Notes |
|---|---|---|
| CaseStatusID | Int | PK |
| CaseStatusName | Varchar(60) | |

### OccupationMaster
| Column | Type | Notes |
|---|---|---|
| OccupationID | Int | PK |
| OccupationName | Varchar(80) | |

### ReligionMaster
| Column | Type | Notes |
|---|---|---|
| ReligionID | Int | PK |
| ReligionName | Varchar(50) | |

### CasteMaster
| Column | Type | Notes |
|---|---|---|
| caste_master_id | Int | PK (source system's snake_case name — keep it; the ingest maps CSV headers verbatim) |
| caste_master_name | Varchar(80) | |

---

## 2. TRANSACTION (FACT) TABLES (7)

Event data: one row per real-world occurrence, growing continuously, carrying
FKs into the dimensions. `CaseMaster` is the central fact; the other six are
its children (grain: one row per person-in-case, section-in-case, or event).

### CaseMaster  (central fact — one row per FIR/UDR/PAR/Zero-FIR)
| Column | Type | Notes |
|---|---|---|
| CaseMasterID | Bigint | PK (Mandatory) |
| CrimeNo | Varchar(18) | **never numeric** |
| CaseNo | Varchar(9) | last 9 of CrimeNo |
| CrimeRegisteredDate | Date | |
| PolicePersonID | Int | FK → Employee |
| PoliceStationID | Int | FK → Unit |
| CaseCategoryID | Int | FK → CaseCategory |
| GravityOffenceID | Int | FK → GravityOffence |
| CrimeMajorHeadID | Int | FK → CrimeHead |
| CrimeMinorHeadID | Int | FK → CrimeSubHead |
| CaseStatusID | Int | FK → CaseStatusMaster |
| CourtID | Int | FK → Court |
| IncidentFromDate | Datetime | |
| IncidentToDate | Datetime | |
| InfoReceivedPSDate | Datetime | |
| latitude | Double | |
| longitude | Double | |
| BriefFacts | Text | free text |
| **ParsedDistrict** | Int | *pipeline-added:* decoded from CrimeNo |
| **ParsedYear** | Int | *pipeline-added* |
| **ParsedSerial** | Int | *pipeline-added* |
| **Geohash6** | Varchar(6) | *pipeline-added:* incident cell |
| **HourBand** | Int | *pipeline-added:* 0–3 |
| **IngestBatchID** | Varchar(40) | *pipeline-added:* lineage |

### ComplainantDetails  (grain: complainant × case)
| Column | Type | Notes |
|---|---|---|
| ComplainantID | Int | PK |
| CaseMasterID | Bigint | FK → CaseMaster |
| ComplainantName | Varchar(120) | consider column encryption |
| AgeYear | Int | |
| OccupationID | Int | FK → OccupationMaster |
| ReligionID | Int | FK → ReligionMaster — **aggregate-only downstream; never in gold at row grain** |
| CasteID | Int | FK → CasteMaster — same restriction |
| GenderID | Int | |

### Victim  (grain: victim × case)
| Column | Type | Notes |
|---|---|---|
| VictimMasterID | Int | PK |
| CaseMasterID | Bigint | FK → CaseMaster |
| VictimName | Varchar(120) | consider column encryption |
| AgeYear | Int | |
| GenderID | Varchar(2) | source sends M/F/T letters here — Varchar, not Int |
| VictimPolice | Int | 0/1 |

### Accused  (grain: accused × case)
| Column | Type | Notes |
|---|---|---|
| AccusedMasterID | Int | PK |
| CaseMasterID | Bigint | FK → CaseMaster |
| AccusedName | Varchar(120) | consider column encryption |
| AgeYear | Int | |
| GenderID | Varchar(2) | M/F/T |
| PersonID | Varchar(6) | ordinal within case: A1, A2… |
| **PersonHash** | Varchar(64) | *pipeline-added:* SHA-256 hex — the identity spine |

### ActSectionAssociation  (grain: act-section × case)
| Column | Type | Notes |
|---|---|---|
| CaseMasterID | Bigint | FK → CaseMaster |
| ActID | Varchar(10) | FK → Act.ActCode (source names it ActID but it holds the code) |
| SectionID | Varchar(15) | FK → Section.SectionCode |
| ActOrderID | Int | print order |
| SectionOrderID | Int | print order |

### ArrestSurrender  (grain: arrest/surrender event)
| Column | Type | Notes |
|---|---|---|
| ArrestSurrenderID | Int | PK |
| CaseMasterID | Bigint | FK → CaseMaster |
| ArrestSurrenderTypeID | Int | 1=arrest, 2=surrender |
| ArrestSurrenderDate | Date | |
| ArrestSurrenderStateId | Int | FK → State |
| ArrestSurrenderDistrictId | Int | FK → District |
| PoliceStationID | Int | FK → Unit |
| IOID | Int | FK → Employee |
| CourtID | Int | FK → Court |
| AccusedMasterID | Int | FK → Accused |
| IsAccused | Int | 0/1 |
| IsComplainantAccused | Int | 0/1 |

### ChargesheetDetails  (grain: final report per case)
| Column | Type | Notes |
|---|---|---|
| CSID | Int | PK |
| CaseMasterID | Bigint | FK → CaseMaster |
| csdate | Datetime | |
| cstype | Varchar(1) | A=chargesheet, B=false case, C=undetected |
| PolicePersonID | Int | FK → Employee |

---

## 3. DERIVED TABLES (13)

Created and owned entirely by the pipeline — never loaded from CSVs, all
rebuildable (the marts are truncate-and-rebuilt nightly; audit/log tables are
append-only). No `Mandatory` flags anywhere here.

Sub-groups: **operational** (Quarantine, PipelineRun, NotificationLog,
AccessAudit — append-only logs), **gold marts** (AggCrimeStats,
AggOfficerStats — rebuilt), **graph** (PersonEdge, PersonStats — rebuilt),
**intelligence outputs** (HotspotCell, TrendAlert, SerialGap,
ValidationScore, RiskScore — rebuilt).

### Quarantine  (operational, append-only)
| Column | Type |
|---|---|
| SourceTable | Varchar(40) |
| SourceKey | Varchar(40) |
| ReasonCodes | Varchar(200) |
| IngestBatchID | Varchar(40) |

### PipelineRun  (operational, append-only)
| Column | Type |
|---|---|
| StepName | Varchar(60) |
| RowsIn | Int |
| RowsOut | Int |
| Status | Varchar(40) |

### NotificationLog  (operational, append-only)
| Column | Type |
|---|---|
| Kind | Varchar(30) |
| Subject | Varchar(200) |
| Body | Text |
| EmailSent | Int |
| CliqSent | Int |

### AccessAudit  (operational, append-only — every de-anonymisation)
| Column | Type |
|---|---|
| UserID | Varchar(60) |
| PersonHash | Varchar(64) |
| Reason | Varchar(200) |

### AggCrimeStats  (gold mart; grain: district × station × sub-head × month)
| Column | Type |
|---|---|
| DistrictID | Int |
| PoliceStationID | Int |
| CrimeSubHeadID | Int |
| Month | Varchar(7) — `YYYY-MM` |
| CaseCount | Int |

### AggOfficerStats  (gold mart; grain: investigating officer)
| Column | Type |
|---|---|
| PolicePersonID | Int |
| TotalFinalReports | Int |
| ChargesheetCount | Int |
| FalseCaseCount | Int |
| UndetectedCount | Int |
| ChargesheetRate | Double |

### PersonEdge  (graph; grain: unordered person pair)
| Column | Type |
|---|---|
| HashA | Varchar(64) |
| HashB | Varchar(64) |
| Weight | Int — co-occurrence count |
| EdgeType | Varchar(20) — CO_ACCUSED |

### PersonStats  (graph; grain: resolved person)
| Column | Type |
|---|---|
| PersonHash | Varchar(64) |
| CaseCount | Int |
| Degree | Int |
| CommunityID | Varchar(12) |

### HotspotCell  (intelligence; grain: geohash-5 cell × hour-band × sub-head)
| Column | Type |
|---|---|
| GeohashCell | Varchar(5) |
| HourBand | Int |
| CrimeSubHeadID | Int |
| RecentCount | Int |
| Expected | Double |
| Zscore | Double |
| PatrolWindow | Varchar(5) |

### TrendAlert  (intelligence; grain: district × sub-head × week)
| Column | Type |
|---|---|
| DistrictID | Int |
| CrimeSubHeadID | Int |
| WeekStart | Date |
| Zscore | Double |
| Expected | Double |
| Observed | Int |
| CalendarFlags | Varchar(40) |
| Status | Varchar(10) — ACTIVE / RECENT |

### SerialGap  (intelligence; grain: missing serial)
| Column | Type |
|---|---|
| PoliceStationID | Int |
| CaseCategoryID | Int |
| Year | Int |
| MissingSerial | Int |

### ValidationScore  (intelligence; grain: signal class)
| Column | Type |
|---|---|
| Signal | Varchar(30) |
| Planted | Int |
| Detected | Int |

### RiskScore  (intelligence; written by the QuickML caller function)
| Column | Type |
|---|---|
| PoliceStationID | Int |
| CrimeHeadID | Int |
| Horizon | Varchar(10) |
| Tier | Varchar(10) |
| Probability | Double |
