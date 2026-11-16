# AI Analytics Chatbot Master Plan

**Date:** 2026-10-30  
**Project:** B2B Manufacturing Supply Chain Analysis Automation  
**Stage:** Extension plan and technical specifications; CHATBOT-M1..M5 implemented; proposed M5H (Runtime Agent Harness) precedes M6; both pending approval (see [PROJECT_ROADMAP.md](PROJECT_ROADMAP.md) for authoritative status)  
**Requirements source (2026-11-15):** `B2B_Manufacturing_Supply_Chain_Automation_PRD.md` is the only PRD. Chatbot runtime requirements are in its §16.2–16.5 and govern over any older text in this plan; §11A summarizes them for implementation.  
**Authorized deliverable:** The ten existing Markdown files approved for documentation alignment on 2026-10-30 only. No P0 implementation, PostgreSQL removal, database changes, ingestion, benchmarks, package installation, provider calls, commit or push is authorized by this plan.

## 1. Objective, authority and boundaries

Transform the existing Streamlit **AI Insights** page into an evidence-backed logistics decision-support conversation for experienced logistics professionals. Users should compare transporters for a customer, investigate all twenty existing KPIs, and identify practical actions using committed historical data. Deterministic code owns metrics, eligibility, ranking and evidence validation. AI interprets questions and selects supported explanations; recommendations remain advisory.

This is an extension plan, not a replacement PRD, architecture document or batch optimization plan. References below identify existing contracts rather than copying their implementation. “Chatbot M1–M6” in this file are new phases, distinct from original project M1–M10 (M10 operational acceptance remains open). “Legacy S6” means the SQLite verification work recorded in `BATCH_OPTIMIZATION_PLAN.md`.

Follow **INSPECT → REVIEW → APPROVAL → IMPLEMENT → VERIFY** separately for P0 and every chatbot milestone. Inspection approval does not authorize implementation; milestone completion does not authorize the next phase or a commit. The original authorization covered creation of this plan. The subsequent 2026-10-30 approval covers documentation alignment and document verification only, without authorizing application work.

**Updated 2026-11-16:** CHATBOT-M5H is delivered as AGENT-M1..AGENT-M8, the former CHATBOT-M6 as AGENT-M9, followed by audit fixes AGENT-FIX-P0, P1, P1B, P2A, P2B, P2C and P2D (all complete; see PROJECT_ROADMAP.md). PRD §16.2–§16.5 govern; text below that conflicts with them is superseded and historical.

**Current execution status (2026-11-07):** P0-CUTOVER, CHATBOT-M1, CHATBOT-M2, CHATBOT-M3, CHATBOT-M4, and CHATBOT-M5 are complete in production. CHATBOT-M5 has 473 passed unified tests (234 chatbot suite tests, 20 Stage 1 period tests, 17 Stage 2 freshness/baseline integration tests) and an independent Code Improvement Advisor re-review PASS verdict (`/home/susil/sca_workspace/evidence/CHATBOT-M5/`) with zero open P0/P1/P2 issues. All 20 KPI date mappings and the `Asia/Kolkata` business timezone are conclusively verified. Historical evidence and pending manual Streamlit UAT records are preserved. **Updated 2026-11-15:** the next milestone is CHATBOT-M5H (Runtime Agent Harness, §11A; requirements approved, implementation not started and needs operator approval). CHATBOT-M6 (Security, Accuracy, Performance, Integration & Acceptance) follows M5H and tests the harnessed system. Normal live Groq dispatch remains disabled by default. Mandatory Code Improvement Advisor review is active (`CODE_IMPROVEMENT_ADVISOR.md`). The 2026-11-04 cutover review status below is historical.

Scope includes customer/transporter/product comparisons, KPI diagnosis, rolling and custom periods, calendar comparisons, location analysis where supported, session conversation, evidence tables, uncertainty and follow-up measurement. Reuse Streamlit, Groq, permanent SQLite, validated repositories, all twenty KPI contracts and existing recovery/security facilities.

Excluded: autonomous carrier procurement or record edits, guaranteed savings, live freight quotes, unsupported revenue/profit calculations, arbitrary SQL, fine-tuning, new database technology, email intake, ERP write-back, multi-user hosting and persistent chat transcripts. Folder intake remains `data/inbox/` only. Protected generator logic/seed, sample CSV and test-only issue manifest remain unchanged.

## 2. Inspection baseline and planning dependencies

Inspection read the requested project documents and relevant configuration, SQLite schema/storage/repositories, KPI contracts/implementations, dashboard, ingestion/orchestration, Groq provider/evidence and regression-test sources. No application database was opened, initialized or queried. No runtime behavior or business-data availability was independently verified during this documentation task.

| Area | Observed implementation and reuse | Gap or planning consequence |
| --- | --- | --- |
| Configuration | `config/settings.py` defaults to SQLite; explicit `SCA_BACKEND=postgresql` retains legacy routing; `DATABASE_URL` alone cannot select it | P0 must remove the legacy route and configuration safely, not merely change the default again |
| Durable storage | `database/sqlite_schema.py`, `database/sqlite_storage.py`: twelve business tables, six operational tables, four views, scaled decimals, version/drift checks, explicit initialization | Preserve frozen migration history, exact values, constraints and fail-closed startup; no automatic schema rewrite |
| Intake and loading | `ingestion/service.py`, `folder_watcher.py`, `sqlite_ops/intake.py`, `processing.py`, `etl.py`, `orchestration.py` | Reuse checksum/archive identity, whole-run DQ, durable checkpoints, immutable facts, atomic load and restart policy; monthly files are not an upsert mechanism for changing facts |
| KPI engine | `kpi/models.py`, `sqlite_ops/kpi.py`, `sqlite_poc_kpi.py`: twenty KPI results, supported filters, breakdowns, trends, previous periods, bounded reads | All-KPI diagnostic trends need a reviewed public adapter; product-ID and route/location filters are absent from `AnalyticsFilters` |
| Dashboard | `dashboard/app.py`, `state.py`, `queries.py`, `sqlite_backend.py`; eight pages, bounded options, ordinary-page render snapshots; AI uses short evidence/history reads | Replace form-driven AI page with chat; keep navigation and other pages working; avoid silently incomplete entity search from the current 1,000-option bound |
| Existing AI page | `dashboard/pages/ai_insights.py`, `ai_adapter.py`: form, manual generation, saved evidence/history | Existing history is advisory generation history, not a chat transcript; preserve read access and historical labels |
| Groq | `ai/provider.py`, `prompts.py`, `models.py`, `service.py`: configured `openai/gpt-oss-20b`, strict code/evidence output, sanitized errors, bounded retry/timeout/usage | Existing `generate(snapshot)` does not interpret arbitrary questions. Add versioned intent and answer contracts through a reviewed adapter; do not feed chat into the old schema or relax its validation |
| SQLite AI integration | `sqlite_ops/ai_service.py`, `ai.py`: cumulative M6 evidence plus associated latest-ready run, short claim/outcome writes, snapshot closed before inference | Reuse lifecycle concepts for legacy generation; session chat should not consume the existing five-filter-variant allowance or persist transcripts implicitly |
| Reliability | `sqlite_ops/reliability.py`, `backup.py`, `store.py`: worker lease, WAL/FULL, mode=ro reads, backup API, restore into new storage | Analytics readers must preserve guardrails and close snapshots before external inference; no raw copying of a live database |
| Tests | `tests/sqlite_storage`, `tests/sqlite_poc`, `tests/kpi`, `tests/dashboard`, offline AI/ETL tests | Reuse hand-calculated formula oracles, split-line tests, real guarded disposable storage and mocked Groq responses |

Source paths above are relative to `src/supply_chain_analytics/` unless prefixed with `tests/`.

### Status reconciliation and unresolved decisions

- Current PRD/architecture headers and engineering rules establish SQLite as default and explicitly supersede historical PostgreSQL-default sections. Retained history is not a competing instruction to restore PostgreSQL.
- The 2026-10-27 `MEMORY.md` described PostgreSQL authority and pending S3/S5 work. The approved documentation alignment reconciles that obsolete summary with permanent SQLite and later batch records; historical PostgreSQL decisions remain history.
- The current batch plan records a later **legacy S6 100K output verification with partial closeout**, open full replay/crash-recovery gates, S6-O1 closeout and an uncommitted desktop launcher. Documentation alignment reconciles older overview statements with those later records. These records authorize no new 100K work here; P0 must preserve the retained evidence and open gates; do not label legacy S6 fully accepted.
- The documented PRD-versus-production quarantine-denominator policy discrepancy remains unresolved. Preserve production behavior and obtain a separate business-policy decision before operational acceptance; chatbot analysis cannot resolve it by changing DQ rules.
- Removing PostgreSQL would supersede the present rollback-retention requirement. The user requested a **plan** for that future change, not removal now. P0 implementation review must explicitly approve the policy/document changes and the exact file disposition.
- The working tree contains existing tracked edits and untracked requirements, launcher and parity/restart files. P0 must inventory ownership and preserve them; do not delete unfinished work because it references PostgreSQL.

These are explicit review gates, not claims of completed reconciliation. Any newly discovered unresolved conflict among authoritative requirements, rules and actual behavior stops that affected stage for review rather than guessing.

## 3. Functional requirements and supported outputs

| ID | User question or workflow | Required output and boundary |
| --- | --- | --- |
| FR1 | “Which transporter is cheapest for Customer ABC?” | Resolved customer ID, period, common shipment cohort, cost/kg and average/total freight, eligible counts, exclusions, historical ranking and uncertainty; no current quote |
| FR2 | “Which is fastest and most reliable?” | Mean transit hours, OTIF/on-time/in-full with attribution labels, delays, damage and sample sizes; clarify whether fastest means transit or turnaround |
| FR3 | “Recommend one when reliability matters most.” | Deterministic priority rule, qualifying carriers, trade-offs, supported recommendation or explicit abstention; no forced winner |
| FR4 | “Why is OTIF declining for Customer ABC?” | Current/baseline values, percentage-point delta, trends, weak segments, late/incomplete lines, available production/stockout/delay evidence, competing explanations and corrective checks |
| FR5 | “Why is [any existing KPI] poor?” | Domain-supported trends/breakdowns, denominator/coverage checks, bounded contributors, ranked advisory actions and measurable follow-up; state unavailable evidence |
| FR6 | “Average transport cost for ABC over the last 12 months?” | Clarify average per shipment versus cost/kg if unclear; exact resolved dates, pickup basis, numerator/denominator, units and missing-data exclusions |
| FR7 | “Which carrier consistently achieved the highest OTIF?” | Monthly results, eligible single-carrier lines, volume and coverage per month, defined consistency rule and ties; mixed-carrier outcomes separated |
| FR8 | “Why did freight cost increase this quarter?” | Explicit quarter/baseline, volume and common-cohort rate/mix evidence, cost/kg, missing cost/weight coverage; association rather than causal savings attribution |
| FR9 | “Now show Carrier X, Product Y, destination Z.” | Inherit only valid context, resolve entities locally, validate capability support, state changed filters; never silently ignore an unsupported product/location constraint |
| FR10 | “Compare with the previous month”; “What changed after the new file?” | Recomputed requests against a fresh snapshot, explicit calendar or equal-day comparison, scope/data freshness changes; retain old answer as historical |

Every successful answer must expose: normalized question/intent; selected IDs and local display names; effective filters; date range and basis per metric; current and comparison values with units/components; eligible, excluded and date-unscoped counts; snapshot capture time and associated ready-run context; evidence references; observations; possible contributors; recommendations/checks; limitations and a measurable follow-up. Tables remain useful when AI is unavailable. A valid zero, no matching rows, null inputs, unavailable history and query failure are different outcomes.

## 4. Business definitions and analytical contracts

### 4.1 Entities, grain and comparability

“Transporter” maps to the existing **carrier** master (`carrier_id`, `carrier_name`). Resolve customer name → customer ID → orders → order lines → shipments → carrier through validated relationships. Names are not unique identifiers. Exact normalized matching may select only a unique master; aliases require curated local mappings. Fuzzy candidates are suggestions requiring selection. Unknown/duplicate names, stale IDs and conflicting mappings cause clarification. Do not infer identity from LLM confidence. Name normalization must not collapse distinct IDs.

Shipment metrics count unique `shipment_id`; service KPIs count unique order lines across their complete shipment set. Avoid production/inventory/shipment join fan-out by aggregating each domain to a declared grain before joining evidence. Distinguish shipment count, order-line count and order count.

Compare the same customer, explicit date window, origin/destination route and compatible product category, vehicle type, distance/weight bands where available. Matching rules and band edges are versioned analytics policy, reviewed in chatbot M1/M3. Match on available fields only; state missing dimensions, unmatched volume and selection bias. Do not broaden to other customers or dates without an explicit scope change.

> **SUPERSEDED 2026-11-15 by PRD §16.3 for recommendations:** default comparison is customer + route + carrier on the latest 10 shipments; the strata standardization below is not the default.

Default comparison displays raw metrics alongside a common-cohort comparison. For standardization, compute each carrier's metric within shared strata, then apply the same declared reference weights (pooled eligible weight for cost/kg; pooled eligible shipments for transit; pooled eligible lines for service). Recompute each ratio inside its stratum; label the standardized score as a derived comparison, distinct from the canonical overall KPI. Never mix different reference populations or averages of row ratios. If common coverage is insufficient, show descriptive results and abstain from a global ranking.

### 4.2 Existing twenty-KPI coverage

This inventory is an integration/diagnosis map, not a second formula implementation. `kpi/service.py::META`, `sqlite_poc_kpi.py::SPECS`, permanent KPI tests and PRD §14 remain the sources for exact eligibility, filters and formulas. All rates use eligible inputs; zero denominator produces null, not invented zero.

| KPI key | Existing aggregation / unit | Business date | Diagnosis evidence and follow-up |
| --- | --- | --- | --- |
| `otif_pct` | Passing complete order lines / eligible lines ×100; percent | Promised delivery | On-time/in-full components, late lines, customer/product; follow OTIF and exclusions |
| `on_time_delivery_pct` | On-time lines / eligible lines ×100; percent | Promised delivery | Final delivery versus consistent promise; follow late-line rate |
| `in_full_pct` | Fully delivered lines / eligible lines ×100; percent | Promised delivery | Delivered versus ordered quantity across splits; follow short-delivery counts |
| `production_attainment_pct` | Sum actual / sum positive planned quantity ×100; percent | Actual completion | Plant/product planned/actual output; follow attainment and schedule adherence |
| `schedule_adherence_pct` | Actual completion ≤ planned completion / eligible records ×100; percent | Planned completion | Late production records and plant trends; follow adherence |
| `defect_rate_pct` | Sum defective / sum eligible actual quantity ×100; percent | Actual completion | Plant/product defects and volume; follow defect rate and good yield |
| `good_yield_pct` | Sum (actual − defective) / sum eligible actual ×100; percent | Actual completion | Defect concentration and output mix; follow yield and defect rate |
| `downtime_total` | Sum valid downtime; minutes | Actual completion | Plant/product downtime and production volume; follow total and average |
| `downtime_average` | Sum valid downtime / valid production records; minutes | Actual completion | Record mix and high-downtime segments; follow average and attainment |
| `stockout_rate_pct` | Flagged / eligible inventory records ×100; percent | `order_date_proxy` | Warehouse/product flags and quantities; follow stockouts and reorder breaches |
| `reorder_breach_count` | Count closing stock < reorder level; count | `order_date_proxy` | Warehouse/product breaches; follow count with eligible exposure |
| `reorder_breach_pct` | Breaches / eligible inventory records ×100; percent | `order_date_proxy` | Coverage and stock/reorder levels; follow breach rate and stockouts |
| `average_transit_time` | Sum valid transit / valid shipments; hours | Actual delivery | Carrier/route/product transit and delays; follow transit and OTIF |
| `average_turnaround_time` | Sum valid turnaround / valid shipments; hours | Actual delivery | Carrier/vehicle/route variation; no unsupported hub-stage attribution |
| `average_delivery_delay` | Sum valid delay days / valid shipments, including zero; days | Actual delivery | Carrier/route and recorded delay reasons; follow delay and on-time rate |
| `damage_pct` | Sum damaged / sum eligible shipped quantity ×100; percent | Actual delivery | Carrier/product/vehicle mix; follow damage and service |
| `total_freight_cost` | Sum valid freight; currency | Pickup | Shipment volume, comparable rate/mix, missing-cost coverage; follow total and cost/kg |
| `average_freight_cost` | Sum valid freight / cost-bearing shipments; currency | Pickup | Load size, route and carrier mix; follow average plus cost/kg |
| `freight_cost_per_kg` | Sum eligible freight / sum eligible shipped kg; currency/kg | Pickup | Weight/route/carrier and cost/weight coverage; follow cost/kg and total |
| `vehicle_utilization_pct` | Sum eligible shipped kg / sum eligible capacity ×100; percent | Pickup | Vehicle type, route and load size; follow utilization with OTIF/damage guardrails |

Production attainment, defect rate, good yield, damage, cost/kg and utilization are ratios of sums. Do not average percentages or monthly averages to obtain combined metrics. Transit/turnaround/delay/average freight use valid record counts, not arbitrary weight weighting. Shipped kg derives from shipped quantity × valid unit weight. Preserve the existing capacity-weighted utilization contract; it is shipment-record exposure, not an inferred unique vehicle-trip utilization measure.

Units stay currency-neutral: no currency code exists in the current contract. Require business confirmation of a common currency before monetary comparison across files; do not invent conversion rates. No confirmed realized revenue or profit model exists; order values cannot justify claims of lost revenue or savings. Inventory dates are order-date proxies, not stock snapshot time series.

### 4.3 Carrier OTIF, split shipments and recommendations

Canonical service views roll up **all** shipments for an order line. Missing actual dates or inconsistent promised dates exclude relevant service outcomes. Existing carrier filters use `EXISTS`: a line touched by multiple carriers can appear in each carrier's filtered cohort. Canonical carrier breakdown is unsupported. Such results cannot be treated as exclusive carrier performance or summed across carriers.

Proposed chatbot M3 attribution policy, requiring review before implementation:

1. Keep canonical all-line customer KPIs unchanged.
2. For exclusive carrier service comparisons, select lines whose complete shipment set has exactly one distinct carrier, then reuse canonical line outcomes/eligibility. Assign each eligible line once. Include multiple shipments by that same carrier without duplicating the line.
3. Report mixed-carrier lines separately, including excluded service outcomes, volume and coverage. Do not allocate a failed line to one carrier or weight its OTIF by shipped quantity. Optional “lines involving Carrier X” uses existing semantics and is explicitly non-exclusive, not the ranking input.
4. Freight and transit remain shipment-grain metrics for the actual carrier. Route-restricted service requires an unambiguous whole-line route; multi-route lines are separate, not partially re-aggregated into a new canonical OTIF.
5. Never substitute shipment `otif_flag` for canonical line OTIF without a separately approved metric definition.

> **SUPERSEDED 2026-11-15 for carrier recommendation by PRD §16.3** (customer + route + carrier, cost per kg primary, latest 10 shipments, 6-month stale warning, top 3 per priority; no minimum-30 or 70% coverage gate; no default strata standardization). The text below is retained as history; PRD §16.3 governs.

Proposed minimum recommendation gates: at least **30 eligible shipments per carrier/cohort** for cost or speed; **30 eligible single-carrier lines** for service; at least **3 comparable months** for a consistency claim. Missing required metric inputs and mixed-carrier share must be displayed. A proposed common-cohort coverage floor is **70% of the selected carrier's candidate records**, with required-input completeness at least **90%** for the ranking metric. Gates apply to each ranked carrier and are configurable, versioned policy approved in M3, not existing business rules or proof of statistical significance. Below a gate, return descriptive evidence and “insufficient evidence to recommend.” Never remove low-volume carriers from the evidence table without labeling them.

Cost priority: rank qualifying common-cohort cost/kg ascending, showing mean/total cost and service trade-offs. Speed priority: rank mean transit ascending, with turnaround separate. Reliability priority: rank exclusive-line OTIF descending, then on-time, exposing denominators. A required service floor is supplied by the user or approved business policy; do not invent a target. Balanced/contradictory priorities show a Pareto comparison or ask for weights; no hidden composite score. Ties remain ties; ID ordering is only for stable display.

“Consistently best” proposes highest OTIF in the most eligible comparable months, with tied wins shared and total monthly coverage reported; tie-break only by a stated aggregate service metric. Do not claim statistical superiority from that descriptive rule. Capacity, contractual commitments, current availability and switching feasibility are unknown, so historical evidence cannot authorize immediate reallocation.

### 4.4 Diagnosis and actions

Diagnosis executes a deterministic investigation recipe for every KPI: verify definition/scope/coverage → compare periods → identify valid weak segments → inspect related evidence at compatible grain → separate volume/mix effects → propose bounded actions and follow-up. “Poor” requires a user target, approved threshold or valid historical decline; direction is not universal (higher utilization/production attainment is not always better). Show both absolute values and exposure.

For OTIF decline, test on-time versus in-full changes, late shipment counts, customer/product mix, single-carrier performance and mixed-carrier coverage, production schedule adherence/downtime and warehouse stockout evidence. Join by order-line relationships, distinguish planned/actual event dates, and deduplicate before counting. A delay reason is a recorded label, not independent causal proof. Unavailable production/stock data is an explicit limitation, never evidence of no problem.

Rank investigative priorities using documented affected eligible volume, observed gap and evidence coverage; show overlapping counts rather than adding them as independent lost units. Exact rate-change contributions require a tested denominator-aware decomposition; otherwise label segment changes as associations. Every action has an evidence ID, rationale, accountable business role, feasibility check, proposed review horizon and follow-up KPI/guardrail. Examples include reviewing carrier service exceptions, piloting a limited volume shift where alternatives have adequate comparable evidence, reviewing production planning, or checking reorder settings. Do not prescribe exact savings, volume transfers or target gains unsupported by evidence. Observations, possible contributors and recommended actions appear as separate answer fields.

## 5. Time, history and incremental data

### Date semantics

- Resolve “today” from an explicit application business timezone (proposed default Asia/Kolkata for this installation), with an injected clock for tests. Operational audit timestamps remain UTC. Shipment timestamps retain source wall-clock semantics; do not infer a source timezone or convert them for KPI dates.
- Default **last 30 days** means `[D−29, D]` inclusive. Default **last 3/6/12 months** means trailing calendar-month offset to D: `[shift_months(D, −N)+1 day, D]`, clamping the shifted day at month-end. For D=2026-10-30: last 30 days is Oct 1–30; trailing 3 months is Jul 31–Oct 30. Show resolved dates before interpretation. “Last N complete calendar months” is distinct and excludes the current partial month.
- Custom ranges are inclusive dates, validated with both endpoints. Keep each KPI's own date basis from §4.2 even when a table contains several metrics. Label unequal cohorts arising from promised, pickup and actual-delivery dates; never imply identical shipment populations.
- “Month-over-month” defaults to the latest completed calendar month versus its preceding complete calendar month; on 2026-10-30 this is September versus August. Explicit month requests override this. A current month-to-date comparison uses equal elapsed days, clipped to the shorter prior month with an unequal-exposure warning. Never present partial and complete months as directly equivalent.
- Existing KPI comparison fields use the **equal-length immediately preceding inclusive range**, not general calendar-month arithmetic. The chatbot adapter must request calendar periods separately for MoM and label them; it must not relabel the existing fields.
- Unqualified “this quarter” means calendar quarter-to-date; ask about fiscal periods when relevant. Proposed default baseline is prior-quarter equal elapsed days, with bounds/exposure shown; “last complete quarter” uses complete calendar quarters.
- Percentage KPI deltas use **percentage points**; relative percentage change is separate. Zero/null baseline means relative change unavailable. Combined periods aggregate original numerators/denominators, never averages of monthly rates.
- Resolve rolling periods using today by default, not the latest data date. If the data is old, state that explicitly and offer a historical anchor; never silently change “last 12 months” to a historical sample window. Report metric-specific available min/max dates, eligible monthly coverage and gaps; do not synthesize missing months as zero. A result for a partial available window is labeled partial rather than claimed as a full-year result.

### Incremental and freshness contract

The existing watcher incrementally processes newly received files, but performs whole-run DQ and one atomic business load per accepted run. New monthly files with new keys append history. Exact repeated content produces a duplicate receipt; identical existing facts are no-ops; conflicting facts/master values fail closed under current rules. Overlapping monthly extracts do not authorize overwriting changed facts. Out-of-order files may add valid historical records. Historical loaded rows survive inbox-file deletion and restart.

Chat is a reader, never an ingestion/recovery trigger. Every submitted analytic turn opens a new validated read snapshot. All tables, periods, DQ summaries and freshness metadata for that answer share the same snapshot; close it before Groq inference. Reuse the borrowed-store pattern in `sqlite_ops/ai_service.py`, not several independent KPI snapshots. A concurrent commit must yield a coherent old answer, then be visible to the next submitted query. Show capture time and associated ready-run metadata; a latest received timestamp/run ID is not a monotonic commit watermark and does not prove complete history.

Do not cache analytics across turns initially. If later caching is justified, require a durable commit-aware identity covering late-arriving data and operational changes; file mtime, maximum business date and last-run status alone are insufficient. Existing responses remain immutable session snapshots. On follow-up, retain resolved filters but recompute evidence and disclose changed freshness, rolling dates or scope. Never reuse an old answer as factual input to new calculations.

Chatbot M1 establishes explicit-date snapshot safety; M2 supports basic valid follow-ups; M5 completes rolling periods, calendar comparisons and incremental-history behavior. Core date/attribution correctness must not be deferred merely because the comprehensive history phase is later.

## 6. Architecture and conversation

> **SUPERSEDED 2026-11-15 by PRD §16.2–16.5 (see §11A):** the diagram and the IntentRequest / separate-interpreter-schema / AdvisorySelection text below describe the earlier M1–M5 design and are retained as history. The M5H runtime is `Planner -> PlanValidator -> Executor -> EvidenceBuilder -> Answer -> FinalVerifier -> Render` on LangGraph; the Planner (with NLU inside) replaces the M2 Groq intent interpreter; all LLM calls go through one `LLMGateway`. The registry allowlist, bound parameters, `mode=ro` reads and no-SQL-tool rules below still apply.

```mermaid
flowchart TD
    U[Natural-language question and session context] --> R[Local entity resolution and bounded redaction]
    R --> I[Groq constrained intent interpretation]
    I --> V[Python schema, capability and scope validation]
    V --> C{Clarification required?}
    C -->|Yes| U
    C -->|No| Q[Approved deterministic read-only operation registry]
    Q --> S[(Validated permanent SQLite snapshot and KPI contracts)]
    S --> E[Verified results, evidence IDs and policy ranking]
    E --> X[Close snapshot]
    X --> G[Groq approved evidence/action selections]
    G --> A[Validate selections and render grounded answer locally]
    E --> T[Deterministic KPI and comparison tables]
    A --> UI[Session-scoped Streamlit chat]
    T --> UI
```

### Contracts and execution boundary

- **IntentRequest:** versioned intent enum (`kpi_value`, `trend`, `compare_periods`, `compare_carriers`, `diagnose_kpi`, `recommend_carrier`, `clarify`, `unsupported`), approved KPI keys, entity candidate tokens, explicit dates/period selector, comparison type, group/filter dimensions and user priority. Reject unknown fields, executable expressions, raw SQL, impossible ranges and unsupported combinations.
- **AnalyticsRequest:** immutable resolved IDs, effective domain filters, exact periods/date bases, approved operation IDs, attribution/comparability policy versions, bounded row/group/operation limits and validated user targets. Session context is input to validation, never authority to bypass it.
- **AnalyticsResult/EvidenceBundle:** typed exact numbers and units, components/counts, cohort definition, coverage, current/baseline metadata, evidence IDs, capture identity, safe warnings and provenance. Validate schema, references, arithmetic reconciliation and result completeness before inference.
- **AdvisorySelection:** approved observation/action/uncertainty codes and evidence IDs only. Python checks compatibility, derives values/ranking and renders factual wording and business labels. No model-generated numeric values, customer history, unvalidated root causes or arbitrary free-form facts reach the answer.
- **SessionContext:** resolved entity IDs, filters, period selectors, business priority, pending clarification and bounded prior turn references. Transcript/evidence stays in Streamlit session state initially, with Clear conversation and no localStorage/file/database transcript write.

Operation registry starts with existing public KPI domain bundles, supported breakdowns and trend adapters. Add reviewed fixed-template operations for entity search, carrier cohorts, route/location/product filtering, period coverage and diagnostic evidence. SQL identifiers come from code allowlists; all values are bound parameters. The model never receives a SQL execution tool or chooses raw tables/columns. Read via secure `mode=ro` storage with existing query-only and extension protections; deny writes, multi-statements, ATTACH, arbitrary PRAGMA, filesystem functions and unapproved views. Read-only SQL alone is insufficient: templates, join cardinality and workload limits must also be reviewed.

Current `AnalyticsFilters` supports dates, customer IDs, categories, plant IDs, warehouse IDs and carrier IDs with domain restrictions. Product breakdown exists, but product-ID and origin/destination filters do not. Extend analytics-owned contracts in approved phases with tests, or return unsupported/clarification until implemented. Never calculate shadow KPI formulas in the chat UI. For added filters, preserve whole-line service semantics and domain restrictions; document effective scope for each diagnostic query.

Reuse Groq's existing SDK boundary, secret handling, model configuration and bounded failure semantics. Add separate versioned interpreter and advisory schemas/prompts; existing M8 saved records must still deserialize and render. Do not write new chatbot payloads into old persistence schemas. Any later persistent chat/audit store requires separate schema/privacy approval. Existing optional automatic M8 generation remains separate and defaults disabled.

### Conversational UX

Use native Streamlit chat input/messages and session state, preserving design tokens/accessibility from `DESIGN.md`. Replace the current filter-form entry experience with a question composer, sample logistics prompts and editable context chips. Keep evidence tables/expanders beside each answer, clear date/unit/coverage labels, truthful loading/error/empty states and an explicit AI advisory label. Preserve access to legacy saved insights in a read-only history expander or subview.

Ask one targeted clarification for ambiguous customer/carrier, period, unit, business priority or unsupported location meaning. A scope change updates visible chips and records which context was inherited. “Same customer” retains a verified ID; “compare both” must identify two candidates. Explicit turn filters override inherited values after validation. Reset context and clear conversation are distinct, predictable controls; session refresh/rerun must not resubmit paid calls. Other Streamlit sessions must not share transcript, mappings or results.

Each user submission has a session turn ID and finite processing state. If advisory selection fails after a validated request has produced evidence, preserve the deterministic tables and offer a safe explicit retry. If intent interpretation fails before a valid request exists, do not guess the question: show a safe error and allow reviewed local KPI/entity/date controls to construct a validated deterministic-only request. Those controls are planned M2 work, not an existing offline natural-language parser. A missing key must not trigger a provider call. Rerender, navigation, refresh and history viewing make zero new calls. Do not replay ambiguous timeout/disconnection outcomes automatically. A restored browser session is not promised to retain transcript; closing/clearing the session removes the initial chat history.

## 7. Accuracy, security, privacy and resource policy

Proposed chatbot limits below require milestone review; they are not claims of current settings or provider pricing.

> **SUPERSEDED 2026-11-15 by PRD §16.5 for M5H:** the "Call/token control", "Retry/budgets" and "Query bounds" rows below are replaced by: max 6 LLM calls per turn (Planner 1 + 2 retries, Answer 1 + 2 retries, transport retries counted); max 5 plan steps and 8 tool steps per turn; question max 500 characters; evidence max 16 KB with top 20 groups per tool; Planner max 512 and Answer max 1024 completion tokens; 20 s timeout with the M8 transport retry rules. Session limits (40 turns, 20,000 tokens) are unchanged. Other rows still apply.

| Concern | Required validation or behavior |
| --- | --- |
| Missing/unsafe inputs | Keep null distinct from zero; disclose exclusions and date-unscoped counts; quarantined rows never enter business metrics; DQ evidence is separate |
| Low volume/incomplete history | Apply §4.3 recommendation gates, show coverage/gaps and abstain; no fabricated period or customer/carrier history |
| Entity/FK mappings | Validate against local masters and actual relationships; no guessed IDs, unchecked fuzzy match or auto-created aliases |
| Duplicates/split lines | Existing ingestion identity, exact/no-op replay, whole-line service aggregation and single-carrier attribution tests; avoid join multiplication |
| Causal accuracy | “Observed,” “possible contributor” and “recommended action” are distinct; no causal assertion from correlation or recorded delay labels |
| SQL/prompt injection | Reject SQL-shaped interpreter fields; template registry and bound values; user/name/delay text is untrusted data, never instructions; no tool escalation or data-driven prompt instructions |
| Provider hallucination | Unknown evidence/code, mismatched KPI/date/filter, unsupported numeric claim, malformed/truncated response or unexpected tool call fails closed; deterministic fallback |
| Privacy | Resolve/redact entity names locally before external interpretation where feasible; use per-session opaque tokens. Minimize context to requested aggregates/codes. Mask remaining business identifiers, paths, secrets and raw shipment/DQ payloads. If identity cannot be safely minimized, clarify locally rather than sending it |
| Free-text disclosure | User questions may contain names, contacts, prices or secrets. Apply bounded input/redaction policy before any Groq call; disclose external processing in UI and allow deterministic-only results. Do not send whole transcript or raw free-text delay reasons by default |
| Rendering/logging | Escape untrusted text, avoid unsafe HTML, sanitize exceptions; log safe codes/latency/token counts only, no transcript, key, provider body or connection string |
| Call/token control | **Superseded 2026-11-15 by PRD §16.2:** the Planner runs a bounded tool loop with two retry budgets (plan 2, answer 2) and a proposed per-turn cap of 6 LLM calls. Earlier text: at most one interpretation plus one advisory logical request per submitted analytic turn; local clarification can use zero. Proposed 2,000-character input, 16-KiB evidence ceiling, 2,048 completion tokens per call and 40 retained turns; bounded context contains at most 4 recent resolved requests, not all evidence |
| Retry/budgets | Existing provider uses 20-second request timeout, at most two attempts for allowed rate-limit/server responses and no automatic retry of ambiguous outcomes. Each of the two logical requests permits at most two physical attempts: a proposed maximum of four physical attempts per analytic turn, including retries. Account for all attempts in the proposed 20,000-total-token/session cap; block before dispatch when remaining worst-case budget is insufficient. No automatic new session to evade caps |
| Query bounds | Proposed maximum 8 operations/turn, 100 displayed comparison rows, existing 1,000-group default / 5,000 hard maximum, 512-row cursor pages. Do not silently truncate ranking populations; paginated detail or clarification must disclose limits. Future query deadline/cancellation must release snapshots and show no partial answer |
| Cost visibility | Record available usage in session, warn/block at budget, reuse same-turn success without resubmission. Missing usage reserves the configured maximum, not zero. Dollar budgets require separately verified pricing; no hard-coded cost claim in this plan |
| Concurrency | One coherent snapshot per answer; no locks during provider wait, no cross-session evidence/cache; bounded reads to avoid prolonged WAL pinning |

The old M8 repository's durable request reuse, leases and five-filter-variant limit remain valid for its existing service. Chat session turn idempotency and budgets are separate policies, tested without changing old records or granting chatbot write access.

## 8. Development phases, dependencies, tests and exit criteria

### P0 — PostgreSQL removal and SQLite-only project verification

**Prerequisite:** documentation alignment and verification completed first, followed by separate read-only P0 inspection approval. Deliver an inventory and exact proposed removals/refactors/document changes for review; only then request implementation approval. Existing data and Git history must survive. No OS-level cluster, database, package or service deletion without separate explicit authorization.

**Inspection/implementation scope to review:**

- Trace direct/transitive PostgreSQL imports, engine factories, routing, SQL dialect types/functions, repository inheritance and shared constants throughout source, scripts, tests and startup. Inspection already found `sqlite_ops/processing.py` and `sqlite_poc_loader.py` importing `loading/repository.py`, which imports psycopg; SQLite KPIs import `META` from PostgreSQL-oriented `kpi/service.py`; SQLite orchestration/AI reuse shared classes that import legacy repositories/tables. Removing a driver first would break these paths.
- Extract only needed backend-neutral contracts/specifications/helpers before removing PostgreSQL implementations. Preserve tested mappings, canonical serialization, exact decimal/date codecs, result contracts and immutable SQLite migration DDL/digests. “POC” module names do not mean code is unused.
- Inventory `pyproject.toml`, `requirements.txt`, package metadata and configuration. Remove PostgreSQL-only psycopg/Alembic dependencies only after import separation. Evaluate SQLAlchemy independently: it is not inherently PostgreSQL-only and rules preserve Core metadata for retained legacy/shared consumers. Its retention/removal needs evidence and explicit policy review, not blanket deletion. Never uninstall system packages as project cleanup.
- Review `database/connection.py`, `metadata.py`, `tables.py`, `smoke_test.py`; legacy `loading`, `ingestion`, `etl`, `kpi`, `ai`, `orchestration` and dashboard query paths; `migrations/`, `alembic.ini`, parity runners and `tests/integration`. Separate shared tests from PostgreSQL-only tests. Archive/remove legacy assets only under an approved manifest; preserve their Git history and unrelated uncommitted work. Keep permanent SQLite migration machinery and useful backend-independent fixtures/tests.
- Remove active PostgreSQL selection and credential requirements from settings, `.env.example`, startup/desktop/dashboard paths and operator instructions. Legacy backend selection must fail safely rather than silently target new empty data. Stale URL values must not leak or create a connection. Do not print or edit a private `.env` without separate scope review.
- Reconcile PRD/rules/architecture rollback policy, setup references, history labeling, stale memory/status summaries and test commands. Preserve historical measured results as history, not SQLite verification claims. Do not silently resolve the DQ denominator policy.
- Before implementation, inventory configured data/archive locations and in-flight checkpoint identities without logging private contents. Take a verified backup via the existing API plus separately protected immutable archives; prove restore into **new** disposable storage. Capture business-key/value/lineage and schema baselines. No initialization over existing data, destructive cleanup, history rewrite or direct PostgreSQL-to-SQLite transfer is part of P0.
- Refactors can change checkpoint transformation source hashes. Classify impacted modules before editing; retain old recoverable code/evidence and fail closed for incompatible checkpoints. Any recovery/replay compatibility transition requires an explicit reviewed policy, not rewritten stored hashes.

**Tests:** offline import/startup/collection in a clean isolated environment without PostgreSQL drivers or services; stale backend/URL configurations; missing/damaged/incompatible storage; explicit new-storage initialization refusal on existing paths; small CSV arrival/startup scan → DQ/checkpoints → atomic twelve-table load → twenty KPI contracts → all eight pages → mocked manual AI/history; duplicates/reopen/restart/worker lease; backup/restore and legacy saved insights. Use project `.venv` and approved Linux/Windows commands, real private-root guards and blocked network/provider/PostgreSQL access. Do not delete tests simply to make collection pass. No 100K or benchmark is implied.

**Exit:** reviewed disposition manifest has no unexplained active PostgreSQL dependency; selected runtime/tests work without PostgreSQL; shared contracts, business data, migration identities and recovery guarantees are preserved or have an approved compatibility transition; backup/restore proof and offline regression evidence are recorded; revised rollback/docs are approved. Report platform and legacy S6 gaps separately. P0 completion authorizes no chatbot implementation.

### Chatbot M1 — Contracts and approved read-only analytics engine

**Depends on:** accepted P0 and approved decisions on periods, scopes and attribution capability boundaries.

**Scope:** typed intent/request/result/evidence/capability contracts; fixed operation registry; secure snapshot ownership; explicit-date KPI values/breakdowns, entity lookup, coverage and comparison adapters. Define domain-safe product/location extensions and service-cohort selection interfaces; unsupported operations remain unavailable until their milestone. Preserve all twenty canonical calculations. Add a reviewed public all-KPI trend interface rather than UI calls into private internals.

**Tests:** all twenty results match hand-calculated fixtures including components/counts; unknown intent/KPI/filter/dimension/ID/range rejected; parameter injection; empty/null/overflow; no writes; coherent multi-query snapshot under an interleaved commit; bounds and cleanup on late cursor failure. Validate product/location filters do not alter split-line grain.

**Exit:** versioned capability matrix and evidence schema approved; twenty KPIs reachable deterministically with correct supported scope and explicit-date metadata; registry cannot execute arbitrary SQL; no hidden unsupported filters; old KPI/dashboard contracts remain valid.

### Chatbot M2 — Conversational UI, Groq interpretation and session context

> **Historical (complete).** In M5H the strict Groq intent interpreter described here is replaced by the LLM Planner (PRD §16.4–16.5); the local interpreter stays as the offline fallback.

**Depends on:** accepted M1; separate approved interpreter/advisory schema and redaction/budget policies.

**Scope:** replace AI form with chat composer; strict Groq intent interpretation; local ID resolution/clarification; basic follow-ups, explicit-date context, Clear/reset, evidence tables and deterministic failure fallback. Add approved advisory code selection/rendering while preserving existing saved M8 history. Do not repurpose old schemas or persist chat history.

**Tests:** mocked Groq valid/ambiguous/unknown/malformed/truncated/injected output, refusal/tool-call, timeout/auth/rate-limit/retry; duplicate names, stale IDs, context override; rerun/navigation makes no extra calls; redaction, budget exhaustion/missing usage; two-session isolation; existing AI history with no key; Streamlit loading/empty/error/mobile/keyboard interactions.

**Exit:** natural-language → validated request → evidence → grounded answer works; a customer follow-up inherits the correct ID and visibly states scope; required ambiguity causes clarification; no raw transcript persistence, invented metrics or hidden paid-call replay; all other pages work.

### Chatbot M3 — Customer-specific transporter comparisons and recommendations

> **SUPERSEDED 2026-11-15 by PRD §16.3 (historical, complete).** The cohort strata, 30-shipment and coverage gates, and Simpson's-paradox/small-sample tests below are not the M5H carrier rule. M5H uses customer + route + carrier, cost per kg primary, each carrier's latest 10 shipments, a 6-month stale warning and top 3 per priority; carriers with zero such shipments are excluded.

**Depends on:** accepted M1/M2; review of comparability bands, exclusive attribution, currency assumptions, sample/coverage gates and ranking policy.

**Scope:** customer-scoped cost/speed/service tables; whole-line single-carrier service cohorts; mixed-carrier disclosure; common-route/product/load/vehicle cohorts and location queries where validated; deterministic priority/Pareto ranking, ties, abstention and historical explanations. No carrier procurement or authoritative changes.

**Tests:** independent shipment/line fixtures for cheapest, fastest, reliable, conflicting priorities/ties; split same-carrier versus mixed-carrier lines; missing promises/delivery/weights/costs; duplicate names/mappings; no common route; Simpson's-paradox/mix reversal; small samples, incomplete coverage and neutral currency. Verify cohort totals reconcile and no overlapping line attribution inflates service counts.

**Exit:** all FR1–FR3 questions produce accurate customer-specific evidence or a justified abstention; rankings reproduce reviewed policy and cannot credit/blame one carrier for an ambiguous mixed-carrier failure. All unsupported capacity/current-price claims are rejected.

### Chatbot M4 — KPI diagnosis and corrective-action recommendation engine

**Depends on:** accepted M1–M3 and reviewed KPI-specific direction/target and action catalog policies.

**Scope:** all twenty KPI investigation recipes; domain-safe trends/breakdowns/contributor evidence; OTIF joint investigations of carrier/delay/production/inventory; denominator/mix checks; separate observation/hypothesis/action fields; evidence-prioritized feasible actions and measurable follow-up. Route evidence and production/warehouse evidence must state their different grains/dates.

**Tests:** one independently expected diagnosis case for each of twenty KPIs plus no-decline/no-target cases; falling OTIF from on-time versus in-full, stockout and production associations; missing contributors, changing coverage, join fan-out, overlapping factors, contradiction and prompt injection; action-code/evidence compatibility and unsupported causation/guaranteed gains rejected.

**Exit:** twenty-of-twenty KPI recipe coverage; factual statements and action rationale resolve to evidence; weak data leads to investigation/abstention; no correlation reported as proven cause; logistics reviewer can verify proposed actions and follow-up metrics.

### Chatbot M5 — History, rolling periods, incremental behavior and follow-ups

**Depends on:** accepted M1–M4; approved clock/calendar semantics and historical coverage contract.

**Scope:** last 30 days, trailing 3/6/12 months, complete-month alternatives, custom dates, explicit calendar MoM/quarter comparisons; customer/carrier/product/location history within capability boundaries; multi-turn period/scope changes; commit freshness and partial-history messages. Reuse existing ingestion rather than writing a second incremental loader.

**Tests:** injected clock, leap day/year boundaries/month-end clamp, source-naive timestamps and UTC audit times; calendar versus equal-day comparisons; partial months, zero baseline, unavailable 12-month history; July/August small disposable files and late-arriving earlier data; duplicate content, overlapping identical facts, changed immutable facts and rejected batches; coherent old answer during commit, new answer next turn and historical transcript labels; weighted recombination of monthly components.

**Exit:** every required period resolves predictably; correct metric-specific dates and coverage are visible; prior history survives new loads/restart; duplicate loads cannot inflate evidence; subsequent turns see newly committed valid records without process restart or stale cross-turn cache. No inference of a correction/upsert feature from overlapping data.

### Chatbot M6 — Security, accuracy, performance, integration and acceptance

**Depends on:** accepted M1–M5 and M5H; reviewed adversarial corpus, operating limits and business acceptance scenarios. Call-count and timeout figures below predate M5H; PRD §16.5 caps (6 LLM calls per turn) govern.

**Scope:** end-to-end acceptance with mocked Groq; injection/privacy/budget abuse; source integrity, concurrency, persistence/recovery and all-page regression; logistics professional review and approved operator setup/rollback exercises. Measure representative query/turn latency and memory using separately authorized disposable workloads. This phase does not automatically authorize legacy S6 100K replay, crash runs or benchmarks.

**Proposed performance review targets:** deterministic standard query p95 ≤5 seconds on a declared 10,000-shipment fixture; complete no-retry two-call turn bounded by two 20-second provider timeouts plus measured local work; the retry case can use up to four 20-second physical attempts plus bounded retry delays and local query work. Review a finite end-to-end deadline/cancellation policy in M2/M6; these timeout sums are not measured response-time guarantees; bounded output/operations per §7. Set representative laptop RSS/WAL/disk limits before measurement based on a reviewed baseline; do not extrapolate historical ingestion timing into chat latency. Group-limit or deadline exceedance gives safe narrowing guidance, not a partial ranking. Approve different limits explicitly if evidence warrants.

**Tests:** complete FR1–FR10 scenarios; frozen gold evidence/request fixtures and mocked invalid outputs; malicious names, user prompts and delay text; query cancellation/cleanup, competing ingestion commit, provider wait without locks, token accounting, cross-session isolation, missing/corrupt storage; legacy saved insight and restart/backup regressions; visual/accessibility review. Network disabled for ordinary verification; a live-provider smoke test requires separate authorization and sanitized aggregate inputs.

**Exit:** all mandatory accuracy/security/integration cases pass with no unexplained failures; all twenty KPIs and required periods validated; measured performance is reported against approved targets; limitations and platform gaps are explicit; professional reviewer accepts recommendation usefulness and attribution/uncertainty; operator exercises written setup/restore/rollback. Project completion cannot be claimed while required policy/operational gates remain open.

## 9. Test strategy and acceptance evidence

Use small synthetic test-only fixtures with independent hand calculations; do not alter the protected generator or samples. Prefer existing private disposable SQLite fixtures and project `.venv`. Temporary `/tmp` ancestry may correctly fail storage security; use an approved private fixture root without weakening guards. Ordinary tests prohibit sockets, real Groq and PostgreSQL. Future approved integration tests may ingest into new isolated test storage only, never production.

Maintain a golden scenario matrix linking FR ID → canonical request → fixture/cohort → exact expected numerator/denominator/value → evidence/caveat → allowed action → rejection cases. Every mandatory semantic test passes; expected skips/platform gaps are enumerated. Tests must inspect evidence identity and answer compatibility, not only valid JSON or substrings.

Mock provider inputs and responses at the SDK boundary, including wrong entity/period, unknown evidence IDs, conflicting output, invalid usage totals and ambiguous outcomes. Verify deterministic answers survive absent keys/provider failure and prohibit external calls on refresh/history. Unit-test intent validation, date resolution, mapping, cohorts, ratio aggregation and action rules; integrate secure SQLite snapshots, real KPI service, Streamlit and ingestion/recovery. Compare authoritative records/lineage before and after chatbot reads; separate operational writes by a deliberate test ingestion from prohibited chat writes.

Performance acceptance records source counts/history shape, hardware, Python/dependency versions, clock policy, cold/warm distinction, repetitions, p50/p95 local query latency, mocked/provider latency separately, process memory, WAL/temp disk and bounds. Approve actual workload/repetitions before running. Existing historical 100K results do not demonstrate chatbot performance. Tests for meaningful concurrency/recovery are retained; implementation-mirroring tests do not substitute for business oracles.

## 10. Document alignment and later implementation updates

The 2026-10-30 documentation-only approval authorizes aligning the ten existing Markdown files now. The phase map below also identifies later operational changes: pending removals must stay pending until P0 verification; chatbot usage instructions and completion claims follow the relevant verified phase. It does not authorize edits to configuration, dependencies, source or tests.

| Existing file(s) | Future update and phase |
| --- | --- |
| `B2B_Manufacturing_Supply_Chain_Automation_PRD.md` | P0 SQLite-only/rollback policy; approved chatbot functional, privacy, attribution, time and acceptance requirements before application changes |
| `ARCHITECTURE.md` | P0 import/storage boundary decisions; M1/M2 registry, session/evidence flow and short snapshot/provider boundaries |
| `RULES.md` | P0 dependency/metadata/rollback policy changes; approved chatbot safety, read-only operations and AI output contract |
| `AGENTS.md` | Reconcile status, phase naming, gates, current setup/tests and future approved PostgreSQL removal policy |
| `README.md` | P0 SQLite-only setup/verification/rollback; later chat examples, dates, privacy/cost controls and limitations after verified behavior |
| `DESIGN.md` | M2 conversational layout, context/clarification, evidence/attribution, legacy history, accessibility and truthful error states |
| `MILESTONES.md` | Append verified P0/chatbot outcomes with distinct names; retain original M1–M10 results without rewriting historical facts |
| `MEMORY.md` | Propose approved concise reconciliation of actual SQLite state, legacy S6 open gates and chatbot status; preserve decisions as history |
| `BATCH_OPTIMIZATION_PLAN.md` | Cross-reference accepted P0 boundary and legacy S6 status/compatibility decisions; keep ingestion optimization history here and chatbot detail in this file |
| `pyproject.toml`, `requirements.txt`, `.env.example`, `alembic.ini`, `migrations/` | P0 reviewed dependency/config/legacy disposition; preserve existing user changes and SQLite migration ownership |

Likely existing source/test impact, subject to phase inspection: `config/settings.py`; `database/{connection,metadata,tables,smoke_test,sqlite_schema,sqlite_storage}.py`; legacy repository modules and their shared imports; `loading/{mapper,repository}.py`; `sqlite_poc_{loader,kpi,schema}.py`; `sqlite_ops/{processing,kpi,orchestration,ai,ai_service,store,reliability,backup,configuration}.py`; `kpi/{models,service,queries}.py`; `ai/{models,prompts,provider,evidence,service,repository}.py`; `dashboard/{app,desktop,state,queries,sqlite_backend,ai_adapter}.py`, `dashboard/pages/ai_insights.py`; `ingestion/{service,folder_watcher,repository}.py`; `scripts/launch_dashboard.py`; relevant `tests/sqlite_storage`, `tests/sqlite_poc`, `tests/kpi`, `tests/dashboard`, offline AI/ETL tests and legacy integration/parity runners. All source paths are under `src/supply_chain_analytics/` unless otherwise stated. This is an impact map, not an approved edit/delete list. New chatbot modules/fixtures will be proposed in each phase review; no new files or source/test edits are authorized during documentation alignment.

## 11. Risks, safeguards and rollback

| Risk | Safeguard / decision gate |
| --- | --- |
| Deleting PostgreSQL code breaks shared SQLite imports | P0 transitive import inventory, neutral-contract extraction, isolated driver-free regression before removal |
| Removing rollback assets while data continues growing | Preserve Git history and approved recovery baseline; verified SQLite backup plus archives; document replay/transfer requirements, never assume backend switching transfers data |
| Refactor changes checkpoint identities | Inventory hashed sources and in-flight runs; fail closed, retain compatible code/evidence; separately approve recovery transition |
| Split carriers or route/product mix distort rankings | Exclusive-line service cohorts, common-cohort comparison, missingness/coverage gates and visible mixed-carrier evidence |
| Seasonal/small/partial data creates confident advice | Period/volume disclosures, ties/abstention, consistency gates and no causal or guaranteed improvement claims |
| Long-history scans or readers grow latency/WAL | Bounded cursor/output/operation budgets, short snapshots, no provider wait under locks; measure before approved indexing/optimization |
| Provider changes, unavailability, hallucination or cost | Versioned schemas, existing SDK boundary, mocks, validation, deterministic fallback, finite budgets and explicit retry controls |
| External disclosure through prompts/logs | Local identity resolution, opaque tokens, redaction/minimized evidence, no raw transcripts/payload logs; review privacy before M2 |
| Existing changes accidentally removed | Preserve initial file/ownership inventory; scoped diffs and review; no broad clean/reset or unsolicited commits |
| Legacy S6/Windows/operational or DQ policy gates obscured | Track separately; no new claim that small chatbot tests close unrelated acceptance gates |

Prefer code-only rollback within the same SQLite storage/schema. Retain the pre-chat AI page/service through a reviewed revision or compatibility path, and test old saved-generation readability. Stop dispatching new chat turns before rollback; preserve in-flight outcome ambiguity without replay. Schema changes are not assumed necessary for session chat. If later approved, use new immutable SQLite migrations and a forward/recovery plan; do not edit revision 1 or casually downgrade live data.

Before future removal/refactoring, create and verify a consistent backup with the existing API and preserve immutable archives separately. Restore only into a new private location, validate integrity/schema/FKs/checkpoints and business baselines, then explicitly repoint both processes. Never overwrite current data, copy a live database without its consistency mechanism, delete WAL/SHM files, reset Git history or remove OS PostgreSQL installations. Restoring an older backup loses visibility of later commits unless a reviewed archive replay/data-transfer plan accounts for them; incompatible transformation identities require compatible code or an approved transition.

## 11A. CHATBOT-M5H Runtime Agent Harness (requirements approved 2026-11-15; implemented as AGENT-M1..M8; hardened by AGENT-FIX-P0..P2D)

Requirements are in PRD §16.2 (agent harness), §16.3 (carrier recommendation rules), §16.4 (NLU) and §16.5 (LLM integration, tool contract, evidence, answer, final verification), which govern over older text here. Scope: wrap M1–M5 modules with enforced per-agent contracts (input/output schema, responsibility, tool allowlist, validators); LLM Planner (also asks clarifications) plus code plan-validator, executor and evidence-validator; bounded read-only tool loop; internal feedback loop with two retry budgets and safe deterministic fallback; carrier rule changes. M6 then tests the harnessed system. Natural-language understanding is decided (2026-11-15): part of the Planner, English only, names tokenized before the LLM, quantity in kg or pieces, validators and retry rules in PRD §16.4; it supersedes the earlier Groq-constrained-intent pipeline in §6 and the "NLU pending" notes elsewhere here. **LangGraph** is the chosen orchestration connecting all agents; implementation code must use it (new dependency, separate operator approval needed). User-feedback capture and the offline improvement loop are deferred. Needs operator approval to start.

**Milestones (2026-11-15):** M5H is delivered as AGENT-M1..AGENT-M8 and the former CHATBOT-M6 scope as AGENT-M9. The scope table and the "Next milestone" pointer are in `PROJECT_ROADMAP.md` (authoritative).

**Decided 2026-11-15 (PRD §16.5 summary; the PRD text governs):**

- **Graph:** `Planner -> PlanValidator -> Executor -> EvidenceBuilder -> Answer -> FinalVerifier -> Render` on LangGraph; failures loop back to Planner or Answer within the retry budgets (plan 2, answer 2); per-turn counters live in graph state.
- **LLM integration:** one shared `LLMGateway`; nodes never call the Groq SDK. `openai/gpt-oss-20b`, JSON-schema output, `tool_choice=none`, no native function calling. 20 s timeout and M8 transport retry rules. Planner max 512, Answer max 1024 completion tokens. `CHATBOT_LIVE_GROQ_ENABLED=False` means zero Groq calls; the local interpreter is the offline fallback; the M2 `GroqIntentInterpreter` is replaced by the Planner. Tests use a fake gateway, no sockets.
- **Budgets:** hard cap 6 LLM calls per turn (transport retries count), enforced by the gateway; max 5 plan steps; max 8 tool steps per turn; exceeding a cap returns the safe fallback.
- **Tool contract:** the Planner emits `{tool, args}` steps only and runs nothing; the code plan validator checks the registry allowlist and argument schemas (no SQL, no free text); the executor runs all steps with no LLM call between them; the Planner is re-called only when plan validation fails.
- **Sizes and errors:** question max 500 characters; evidence max 16 KB, top 20 groups per tool, truncation reported as `DataLimitation`. LLM-caused errors (`UNKNOWN_TOOL`, `INVALID_ARGUMENT`, invalid plan) go back to the LLM as structured codes; system errors (database, crash, timeout) never go to the LLM and the user sees a safe retry-later message; `NO_DATA` is a valid result answered as "information not available in data". No raw exception, SQL, path or stack trace is shown.
- **Diagnosis and evidence:** code recipes diagnose and rank; the LLM selects a recipe and parameters and explains; actions only from `action_catalog`. Code-generated evidence IDs (E1, E2, ...) carry KPI, value, period, filters and source step. Every claim cites at least one ID; numbers and rankings come from code; cause wording only when the recipe marks it "supported", else "possible". Missing or mismatched evidence gives a partial answer plus "information not available in data".
- **Answer generation:** the Answer LLM returns `{statement_code, evidence_ids}` only; Python renders English from templates. The LLM sees tokens (`CUST_1`); code detokenizes only at final render; an unknown token or real name in output is rejected as a leak.
- **Final verification (code):** IDs valid and owned by the turn; rendered numbers exactly match evidence; entity and period match the question; no leak; no SQL, path, secret or raw error; every question part covered or flagged. Failure feeds back (answer retry 2); then verified statements plus the "not available" template, or the fixed "cannot confirm" message if none verified. Reason codes go to the audit record only.
- **Safety and audit:** user question and tool results are delimited data, never instructions; free-text data fields never reach the LLM; output outside the schema is rejected. Privacy-safe audit per turn (turn ID, call counts, tool names, retry counts, reason codes, token usage); no question text, real names or raw LLM output stored. Limits are settings with validated ranges.

## 12. Progress and completion checklist

| Phase | Status on 2026-10-30 | Prerequisite | Required review evidence |
| --- | --- | --- | --- |
| Master plan | Created and inspected; documentation alignment approved | Documentation authorization | Source-grounded plan and file-scope verification; no runtime acceptance claimed |
| Documentation alignment | Updated and document checks passed (2026-10-30); report closes this task | Plan/document inspection complete | Scoped Markdown diffs, references, status and history checks |
| P0 | Complete (P0-CUTOVER accepted; see PROJECT_ROADMAP.md). Earlier status: not started; inspection awaited separate approval | Completed documentation alignment and separate P0 inspection authorization | Dependency/disposition manifest, data/rollback safeguards, approved implementation scope and SQLite-only regression |
| Chatbot M1 | Complete (2026-11-05); 120 tests pass; Advisor PASS | P0 accepted; separate approval | Twenty KPI contracts, registry, capability matrix, snapshot and security tests |
| Chatbot M2 | Complete (2026-11-06); live Groq smoke pass; Advisor PASS | M1 accepted; separate approval | Mocked interpretation/answer, chat/context/redaction/budgets and legacy history tests |
| Chatbot M3 | Complete (2026-11-06); 375 tests pass; Advisor PASS | M2 accepted; ranking/attribution policy approved | Customer/carrier comparison oracles, coverage and abstention |
| Chatbot M4 | Complete (2026-11-06); 436 tests pass; Advisor PASS | M3 accepted; diagnosis/action policy approved | Twenty diagnosis recipes, exact decomposition, action catalog, and evidence-backed actions; 2 optional P2s recorded; manual Streamlit UAT pending |
| Chatbot M5 | Complete (2026-11-07); 473 tests pass; Advisor re-review PASS | M4 accepted; period policy approved | Rolling/calendar/custom periods, monthly/overlap/restart/freshness evidence |
| Chatbot M5H (AGENT-M1..M8) | Complete (AGENT-M1..M8, AGENT-FIX-P0..P2D); requirements PRD §16.2–16.5; see PROJECT_ROADMAP.md | M5 accepted; operator approval; LangGraph dependency approval | Harness contracts, gateway caps, plan/evidence/final verifiers, carrier §16.3 rules, fake-gateway tests, advisor review |
| Chatbot M6 (AGENT-M9) | Planned after AGENT-M8 | M5H accepted; acceptance/workloads approved | Security, accuracy, measured performance, E2E and operator/professional sign-off |

### Planning deliverable verification

- [x] Requested documents and relevant implementation/test sources inspected.
- [x] Existing versus proposed capabilities and unresolved status/policy gates distinguished.
- [x] All twenty KPI keys, periods, attribution, missing data, incremental behavior and conversation contracts covered.
- [x] P0 and chatbot M1–M6 specify scope, dependencies, tests and exit criteria.
- [x] Future existing-file updates identified without authorizing those edits.
- [x] No runtime/database, ingestion, benchmark, package or provider work performed for this plan.
- [x] User authorized the ten-file documentation alignment and document verification on 2026-10-30.
- [x] Documentation diffs, references, scope and historical/KPI preservation checks passed (2026-10-30); report required at task close.
- [ ] Separate P0 inspection authorization received after documentation verification/report.

### Future product completion — all remain open

- [ ] P0 reviewed/implemented/verified under separate approvals; history/data/rollback preserved.
- [ ] Twenty canonical KPI values and diagnoses have independent acceptance evidence.
- [ ] Customer/carrier cost, speed and service recommendations satisfy comparability and attribution policies.
- [ ] Required rolling/custom/calendar periods and partial-history handling pass.
- [ ] Incremental commits, duplicates, overlapping facts, restarts and follow-ups preserve trustworthy history.
- [ ] Chat is session-scoped, clarifies ambiguity and exposes filters, evidence and uncertainty.
- [ ] Arbitrary SQL, prompt injection, hallucinated facts, privacy leaks and budget bypass fail closed.
- [ ] Mocked Groq failures preserve analytics and legacy insight history; live-provider testing separately authorized if required.
- [ ] Performance and platform limitations are measured/reported under approved workloads.
- [ ] Policy/status conflicts resolved by review; operator setup/restore and professional usefulness acceptance complete.
- [ ] Pre-development requirements/design alignment completed; later operational instructions and completion records updated only after the relevant phase verification; commits/pushes separately authorized.

**Current stopping point:** finish and report documentation verification. Only after that report and separate approval may read-only P0 inspection produce a concrete removal/refactor proposal. P0 implementation and every chatbot milestone require their own approval; this documentation task begins neither.
