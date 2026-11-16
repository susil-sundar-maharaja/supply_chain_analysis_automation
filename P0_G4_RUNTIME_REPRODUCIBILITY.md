# P0-G4 Native Runtime Lock & Offline Reproducibility Report

## 1. Scope & Objective
This document records the exact Linux CPython 3.12.3 / SQLite 3.45.1 offline runtime lock, wheelhouse construction, clean virtual environment reconstruction, native identity verification, and offline regression results for Milestone P0-CUTOVER-G4.

## 2. Linux Runtime Specifications
- **Operating System:** Linux (x86_64, glibc 2.39, Linux Mint 22)
- **CPython Version:** 3.12.3 (GCC 13.3.0)
- **Authoritative Database:** SQLite 3.45.1
- **Active Native Store:** SQLite Revision 1 (12 business tables, 6 operational tables, 4 analytical views)
- **Legacy Dependencies Excluded:** `psycopg`, `psycopg_binary`, `sqlalchemy`, `alembic`, `asyncpg`, `pg8000` are completely absent from the native runtime environment.

## 3. Runtime Dependency Lock
The exact dependency lock is stored in:
`linux-py312-runtime.lock`
- 60 runtime packages pinned to exact versions with SHA-256 wheel hashes.
- Core pins:
  - `pandas==3.1.0`
  - `numpy==2.5.4`
  - `pandera==0.33.1`
  - `pyarrow==25.0.1`
  - `pydantic==2.14.1`
  - `pydantic-core==2.50.1`
  - `pydantic-settings==2.16.1`
  - `streamlit==1.65.0`
  - `plotly==7.1.0`
  - `pytest==9.1.1`
  - `pytest-cov==7.1.0`
  - `groq==1.7.0`
  - `watchdog==6.0.0`

## 4. Preserved Wheelhouse Inventory
Preserved in dedicated persistent storage:
`/home/susil/sca_workspace/evidence/p0-g4/wheelhouse/`
- Total Wheels: 63
  - 60 locked runtime dependencies (100% matched against `linux-py312-runtime.lock` SHA-256 hashes)
  - 2 build tools: `setuptools-68.1.2-py3-none-any.whl`, `wheel-0.42.0-py3-none-any.whl`
  - 1 candidate project wheel: `supply_chain_analytics-0.1.0-py3-none-any.whl`
- Total Wheelhouse Storage: 124 MiB
- Hash Manifests:
  - `wheelhouse-manifest.sha256` (63 wheels)
  - `build-wheels-manifest.sha256` (3 build/candidate wheels)

## 5. Source Identity & Approved Native Digest
The native logic digest is bound to exactly 24 pinned source files:
- Manifest: `linux-py312-native-files.sha256`
- Recomputed Transformation Version:
  `m4-v2:cd6f8d3d1dcb72ebeb5cb100eff5001f0830ac623315710865218a7b412776d3:ae690d69a27c02bba2a269fd2cf7f36533a6dd9149d196d246d66de2d9001d11`
- Expected Native Digest: `cd6f8d3d1dcb72ebeb5cb100eff5001f0830ac623315710865218a7b412776d3`
- Reconstructed Digest: `cd6f8d3d1dcb72ebeb5cb100eff5001f0830ac623315710865218a7b412776d3`
- Match: 100% exact match.

## 6. Clean Offline Reconstruction
A fresh disposable virtual environment was reconstructed at:
`/home/susil/sca_workspace/temp/p0-g4-repro-venv`
- Built with CPython 3.12.3 and SQLite 3.45.1.
- Installed 100% offline from the preserved wheelhouse using:
  `pip install --no-index --find-links=/home/susil/sca_workspace/evidence/p0-g4/wheelhouse -r linux-py312-runtime.lock`
  `pip install --no-index --find-links=/home/susil/sca_workspace/evidence/p0-g4/wheelhouse --no-deps supply_chain_analytics-0.1.0-py3-none-any.whl`
- Verification: `pip check` reported zero broken requirements.
- Import Provenance: `supply_chain_analytics` imports directly from `p0-g4-repro-venv/lib/python3.12/site-packages/supply_chain_analytics/__init__.py`.
- PostgreSQL/SQLAlchemy/Alembic are confirmed completely absent.

## 7. Windows Offline Lock Strategy (Design Only; Untested on Linux)
Windows deployment compatibility remains required by project guardrails.
The Windows offline lock strategy is specified as follows:
1. Target Platform: Windows 11 x86_64, CPython 3.12.x, SQLite 3.45.x.
2. Wheelhouse Acquisition:
   `pip download --only-binary=:all: --platform win_amd64 --python-version 3.12 --implementation cp --abi cp312 -r requirements.txt -d wheelhouse_win`
3. Hash Generation: Generate `windows-py312-runtime.lock` recording exact SHA-256 hashes of `win_amd64` and `any` wheels.
4. Offline Verification: Create an isolated Windows venv and install exclusively via `--no-index --find-links=wheelhouse_win`.
5. Disclaimer: Windows lock strategy is documented for architectural compliance only; no Windows execution or verification was performed or is claimed in this Linux Mint session.

## 8. Verification Results Summary (Historical Initial Run: 826 Passed)
*Note: Preserved as historical context for the initial test execution before historical recovery runtime variables were configured.*
- Group 01 (Foundation, Settings, Shared Contracts, Default Cutover, Application): 69 passed (44.98s)
- Group 02 (Dependency Separation, AI & Entrypoint Separation): 20 passed (78.51s)
- Group 03 (Native Identity & Verification): 86 passed (69.40s)
- Group 04 (ETL Batch Checkpoint, Pipeline, Quality, Spool): 139 passed, 9 skipped (Windows ACLs) (162.05s)
- Group 05 (KPI Models, Loading Mapper, SQLite PoC, Folder Watcher, Ingestion): 70 passed, 1 skipped (Windows native observer) (39.31s)
- Group 06 (Storage KPI, Mixed Backup, Lifecycle Acceptance, Repositories, Reliability): 141 passed, 38 skipped (historical recovery cross-checks unconfigured) (142.42s)
- Group 08 (Storage AI, AI Foundation, AI Generation): 164 passed (3.89s)
- Group 09 (Dashboard AI Adapter, Insights, App, Components): 72 passed (54.37s)
- Group 07 (Historical Recovery & S6 Oracle): 65 passed, 79 skipped (historical recovery cross-checks unconfigured)
- **Total Passing Tests in Initial Run:** 826 passed.

## 9. Final Verification Results Summary (Full Parity with Generated JUnit XML Evidence)
Executed in `/home/susil/sca_workspace/temp/p0-g4-repro-venv` with explicit historical frozen runtime environment variables:
- `SCA_HISTORICAL_SOURCE_ROOT=/home/susil/sca-p0-b-recovery-20261031/verified-tree`
- `SCA_HISTORICAL_PYTHON=/home/susil/sca-p0-b-recovery-20261031/verified-tree/.venv/bin/python`

All 11 genuine JUnit XML evidence files generated and preserved under `/home/susil/sca_workspace/evidence/p0-g4/`:

| Suite XML File | Tests | Passed | Skipped | Failed | Errors | Description |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `group01.xml` | 69 | 69 | 0 | 0 | 0 | Foundation, settings, contracts, default cutover, application |
| `group02.xml` | 20 | 20 | 0 | 0 | 0 | Dependency separation, AI orchestration, app entrypoint separation |
| `group03.xml` | 86 | 86 | 0 | 0 | 0 | Native identity & logic digest verification |
| `group04.xml` | 148 | 139 | 9 | 0 | 0 | ETL batch checkpoint, pipeline, quality, spool (9 Windows ACL skips) |
| `group05.xml` | 71 | 70 | 1 | 0 | 0 | KPI models, mapper, SQLite POC, watcher (1 Windows observer skip) |
| `group06.xml` | 179 | 179 | 0 | 0 | 0 | Storage KPI, mixed backup, lifecycle acceptance, repositories, reliability |
| `group07.xml` | 145 | 144 | 1 | 0 | 0 | Historical recovery V1, selected V1, S6 oracle (1 safety-excluded) |
| `group08.xml` | 164 | 164 | 0 | 0 | 0 | Storage AI, AI foundation, deterministic AI generation |
| `group09.xml` | 93 | 93 | 0 | 0 | 0 | Dashboard AI adapter, insights, app, components, desktop launcher |
| `dependency-module.xml` | 3 | 3 | 0 | 0 | 0 | Subprocess dependency isolation |
| `security-verify.xml` | 12 | 12 | 0 | 0 | 0 | Spool Linux security & ACL isolation |
| **TOTAL** | **990** | **979** | **11** | **0** | **0** | **100% G3 Baseline Parity Verified** |

- **Total Executions:** 990
- **Total Passing Tests:** 979
- **Platform Skips:** 10 (9 Windows ACLs in spool, 1 Windows folder watcher observer)
- **Safety Excluded:** 1 (`test_historical_recovery_v1.py:335`: Requires explicit P0-C evidence and preserved P0-B source paths)
- **Failures / Errors:** 0
- **Final Verdict:** 100% PASS with full, verifiable JUnit XML evidence.
