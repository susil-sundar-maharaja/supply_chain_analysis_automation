# Agent Operating Contract

## Project Purpose

This project automates B2B manufacturing supply-chain analysis from a folder-delivered CSV through ingestion, ETL and data quality, SQLite, KPI analytics, dashboarding, and optional AI insights.

## Project State

- Project: B2B Manufacturing Supply Chain Analysis Automation
- Chatbot status (2026-11-17): P0-CUTOVER, CHATBOT-M1..M5, AGENT-M1..M9 (CHATBOT-M5H + former M6) and AGENT-FIX-P0, P1, P1B, P2A, P2B, P2C, P2D are complete. DASH-M1 (monthly freight spend chart) and QUOTE-M1 (synthetic quotation generator, done before QUOTE-M0 at operator request) are complete (2026-11-17); QUOTE-M0 quotation docs review is complete (2026-11-17); QUOTE-M2 quotation intake (SQLite revision 2) is complete (2026-11-17). QUOTE-M3 (quoted rate in carrier answers) and FINAL-FIX are complete (2026-11-18). No next milestone approved.5, §16.3; see PROJECT_ROADMAP.md). Normal live Groq dispatch remains disabled. Requirements: PRD §16.2–§16.5.
- Current Linux root: `/home/susil/Projects/supply_chain_analysis_automation`; historical Windows root: `E:\python\supply_chain_analysis_automation`. Windows compatibility remains required.
- Canonical PRD: `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`
- Authoritative Status & Roadmap: `PROJECT_ROADMAP.md` (authoritative status reference across all milestones)
- Chatbot architecture: LangGraph runtime agent harness connecting LLMGateway, Planner (NLU inside), code PlanValidator/Executor/EvidenceValidator, Answer generator, and FinalVerifier with retry budgets (PRD §16.2–§16.5). Carrier recommendation rules governed by PRD §16.3 (cost per kg primary, latest 10 shipments, 6-month stale warning, top 3 per priority).
- Current status: M1-M9 complete; M10 local technical and documentation verification complete. Whole-project operational acceptance remains open until an operator exercises and reviews the written setup/reset guide. Google Meet rehearsal is deferred and untested.
- SQLite migration: S5-A through S5-F2 completed; S5-F2 baseline `eb9da9d`. S6 100K output verified, overall acceptance partial; full 100K processor replay and unfinished-boundary crash/recovery remain open. S6-O1 closed at `c53344c365ae721e65977dd73ec6b13bbef4a866`.
- P0 recovery & scale compatibility: P0-A (preflight inventory), P0-B (verified tree preservation), P0-C (standalone restored DB verification), P0-D1 (authenticated historical verifier v1), P0-D2 (shared contracts/decoupling), P0-D3-1..4 (lifecycle acceptance, 314 tests pass) completed. Supervised historical 100K audit Trial 2 PASSED (431.37s, cgroup peak memory 929 MB, swap 0, inputs unchanged).
- P0-R1 through P0-PG3 verifications completed; P0-CUTOVER completed. Preserved 15 GiB cutover safety preflight policy applies to any future cutover actions (does not gate normal startup). See PROJECT_ROADMAP.md.
- Code Improvement Advisor: Mandatory review protocol implemented in `CODE_IMPROVEMENT_ADVISOR.md`; enforced as an explicit closure gate at the conclusion of every future coding milestone.
- Pre-M10-C3 Git baseline: `1c7075e03bbac526a0f83d75f827d2f57287503d`; historical PostgreSQL primary Alembic revision `d4f82c9a17b3`; permanent SQLite revision 1
- M9 implementation baseline: `85825502db863da492002e0c168100a0dc6ff232`
- Supporting security baseline: `318d9d424888097efdd212130f4f544182260a81` (credential-output hardening; separate from M6 KPI logic)

M6 owns deterministic KPI formulas, analytical views, filter contracts, trend/breakdown queries, and period comparisons. M7 owns dashboard presentation, navigation, charts, filters, and read-only operational displays; it consumes M6 contracts without duplicating KPI formulas. M8 owns advisory insights from bounded M6 evidence and a separate generation history (SQLite in the default application); manual generation remains available. M9 connects folder ingestion, durable M4 recovery, transactional M5 loading, KPI readiness, and optional automatic M8 generation. `AUTOMATIC_AI_GENERATION` defaults to disabled. M10 documentation does not authorize a commit or new feature work; follow the milestone approval workflow below.

## Required Reading Before Coding

Read in this order:

1. `PROJECT_ROADMAP.md`
2. `AGENTS.md`
3. `B2B_Manufacturing_Supply_Chain_Automation_PRD.md`
4. `ARCHITECTURE.md`
5. `RULES.md`
6. `README.md`
7. `MILESTONES.md`
8. `DESIGN.md` only when dashboard or UI work is relevant
9. Relevant source code, migrations, and tests for the current milestone
10. `CODE_IMPROVEMENT_ADVISOR.md` for quality review at milestone completion

For approved P0/chatbot planning, also read [AI_ANALYTICS_CHATBOT_PLAN.md](AI_ANALYTICS_CHATBOT_PLAN.md), the detailed extension plan; its proposed policies remain pending milestone review. Also read `MEMORY.md` for concise project context and `BATCH_OPTIMIZATION_PLAN.md` for current milestone status; read `RULES.md` for engineering rules as listed above. After verified milestones, propose updates to `MEMORY.md` for approval; preserve prior decisions unless explicitly approved.

Current source code and migrations describe the actual implemented state. The canonical PRD defines approved product requirements, `RULES.md` defines engineering policy, and `ARCHITECTURE.md` defines system integration boundaries. `MILESTONES.md` is historical context only and must never override current source, migrations, or canonical requirements. If these sources conflict, stop after inspection and report the conflict instead of guessing.

## Standardized Coding-Agent Workflow

```text
INSPECT -> PLAN -> OPERATOR APPROVAL -> IMPLEMENT -> VERIFY AND SAVE EVIDENCE -> INDEPENDENT CODE IMPROVEMENT ADVISOR -> FINAL SIGN-OFF
```

### Stage Requirements

1. **INSPECT**
   - Read-only inspection of active code, contracts, tests, documentation, and Git status.
   - Do not modify source, tests, database, dependencies, migrations, documentation, or Git state.
   - Never combine inspection and implementation in a single step unless explicitly authorized.
   - Report findings only.

2. **PLAN**
   - Define exact milestone scope, file boundary, acceptance criteria, and required tests BEFORE coding.
   - Use lightweight testing appropriate for an 8 GB RAM laptop.
   - Identify actual modification risks. Avoid unnecessary backups; take backups only when justified by actual modification risk.
   - Never plan to repeat completed milestones without identifying a verified, genuine blocker.

3. **OPERATOR APPROVAL**
   - STOP after inspection and plan presentation. Await explicit operator approval before making any code modifications or state-altering actions.
   - Explicit approval is strictly required for deletion, backup, deployment, database operations, and major changes.

4. **IMPLEMENT**
   - Implement strictly within the approved milestone and file scope.
   - Write all code test-first, following the TDD skill in `/home/susil/.claude/skills/tdd/SKILL.md` (read it before coding): write a failing test (RED), make it pass with minimal code (GREEN), then refactor. No production code without a failing test first.
   - Never start the next milestone automatically.
   - Preserve documentation integrity, public API contracts, and existing comments/docstrings.

5. **VERIFY AND SAVE EVIDENCE**
   - Run relevant regression tests once. Rerun only when code changes or test failures justify additional verification; avoid redundant reruns.
   - Every test execution must immediately save JUnit XML (`--junitxml=...`), logs, and a summary.
   - Store evidence under: `/home/susil/sca_workspace/evidence/<milestone>`.
   - Derive test totals from actual evidence. Never claim `PASS` from narrative alone.
   - Use lightweight testing appropriate for an 8 GB RAM laptop.

6. **INDEPENDENT CODE IMPROVEMENT ADVISOR**
   - Every completed milestone requires a SEPARATE Code Improvement Advisor review using `CODE_IMPROVEMENT_ADVISOR.md`.
   - The advisor evaluates 8 dimensions: correctness, code quality, security, performance, maintainability, test quality, AI/ML integration, and data integrity.
   - The advisor must issue a dedicated review report with findings and verdict (`PASS`, `PASS WITH FINDINGS`, or `BLOCKED`).
   - Resolve all P0/P1 findings before final sign-off.
   - The advisor never automatically edits code; all fixes require explicit approval.
   - At the end of every milestone, also run the improve-codebase-architecture skill in `/home/susil/.claude/skills/improve-codebase-architecture/SKILL.md` (read it and follow it) on the milestone's changed area. Report its findings to the operator; any resulting change requires explicit approval and is not part of the closed milestone.

7. **FINAL SIGN-OFF**
   - No milestone is COMPLETE without:
     1. Verified acceptance criteria matching milestone scope.
     2. Saved test evidence under `/home/susil/sca_workspace/evidence/<milestone>`.
     3. Independent advisor PASS (or operator-accepted PASS WITH FINDINGS with zero unresolved P0/P1 issues).
     4. Final milestone report.
     5. A drafted `MEMORY.md` update for the completed work (one dated entry: what was done, key decisions, evidence path, open items), shown to the operator and applied only after approval. Do this at the end of every milestone or task, not only major milestones.
   - Do not commit or start subsequent milestones without explicit operator approval.

## Project Guardrails

- Gmail and email ingestion are permanently out of scope. The intake channels are `data/inbox/` (shipments) and `data/quotes/inbox/` (transporter quotations, PRD §10.5); do not reintroduce Gmail, OAuth, email polling, or Pub/Sub.
- Do not change the synthetic generators' business logic or seed without approval (shipments: `scripts/generate_manufacturing_supply_chain_dataset.py`; quotations: `scripts/generate_carrier_quotations.py`).
- Do not modify the sample CSV or issue manifest, or the sample quotation files in `data/quotes/sample/` and their `quotation_issue_manifest.csv`. Both issue manifests are test-only and never business input.
- Do not persist an intermediate CSV-to-JSON conversion.
- SQLite is the approved authoritative store for the single-user application (S5-F2, 2026-10-29). P0-PG2 retired PostgreSQL runtime paths in this candidate; any remaining compatibility references are historical. DATABASE_URL alone does not select PostgreSQL. Raw CSV is the immutable archive and audit input.
- Never blindly drop missing values or automatically delete statistical outliers. Quarantine unsafe data.
- AI may explain curated results but cannot modify authoritative records.
- Never commit secrets or expose `DATABASE_URL`, passwords, or API keys.
- Avoid destructive Git commands. Do not use `git reset --hard` or broad `git clean` unless explicitly approved.
- Avoid unnecessary backups. Take backups only when justified by actual modification risk.
- Obtain explicit operator approval prior to deletion, backup, deployment, database operations, and major changes.
- Preserve existing 15 GiB cutover safety policy where applicable (operator-approved 15 GiB free-space admission threshold for explicitly approved cutover work, 4 GiB runtime allocation ceiling, 5 GiB floor; does not gate normal application startup).
- Do not modify the unrelated parent repository at `E:\python\.git`. This project is an independent Git repository.
- Use the project `.venv` and Windows-compatible commands and paths.
- Legacy PostgreSQL application database: `supply_chain_analytics`.
- Legacy PostgreSQL application role: `supply_chain_app`.
- Historical PostgreSQL operator records below are archived; they are not a current candidate setup or rollback procedure. Never store passwords in documentation.

## Workspace and Ephemeral Storage Guardrails

Permanent coding-agent instructions:

1. Never create temporary test folders directly under `/home/susil`.
2. Use: `/home/susil/sca_workspace/temp/<run-id>`.
3. Store retained reports and manifests in: `/home/susil/sca_workspace/evidence/<milestone>`.
4. Set pytest --basetemp and relevant temporary environment variables to approved private workspace paths.
5. Keep temporary folders private (0700).
6. Never automatically delete test data. Cleanup requires verification and explicit operator approval.
7. Never move or rename existing recovery or historical evidence directories.

## SQLite-first verification

Normal setup and checks use `python -m supply_chain_analytics.sqlite_ops.configuration initialize`
(first-time new storage only) and `python -m supply_chain_analytics.sqlite_ops.configuration check`.
Never initialize over existing data. Shared configuration selects SQLite by default;
no PostgreSQL connection/service is needed. See README and the current batch plan
for offline test selection. S6 100K verification needs separate authorization.

## Historical PostgreSQL Verification Commands (archived record; not runnable for this candidate)

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m alembic check
.\.venv\Scripts\python.exe -m supply_chain_analytics.database.smoke_test
.\.venv\Scripts\python.exe -m pip check
```

Folder watcher:

```powershell
.\.venv\Scripts\python.exe -m supply_chain_analytics.ingestion.folder_watcher
```
