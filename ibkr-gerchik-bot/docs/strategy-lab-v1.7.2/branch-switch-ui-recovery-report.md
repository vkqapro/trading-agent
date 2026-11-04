# Strategy Lab branch-switch UI recovery report

**Date:** 2026-11-03 / 2026-11-04 ET  
**Current branch:** `feature-crypto-scanner`  
**Scope:** standalone `strategy_lab/` only

## Incident

After a Git branch switch, the Strategy Lab worktree no longer contained its
standalone frontend, selected migrations, isolated runtime files, or a
matching frozen-data object representation. The initial symptom was an HTTP
500 at `/` because `strategy_lab/frontend/index.html` was absent. After the
frontend was recovered, the browser showed `STANDALONE ERROR` because the
research SQLite database was missing the `strategy_lab_runs` migration.

No production service, API, database, log, configuration, process, or broker
order path was inspected or used during this recovery.

## Repairs

1. Restored the standalone Strategy Lab source, migrations, isolated runtime,
   research data, and prior Strategy Lab reports from the local Git recovery
   tree (`651ef38`), without switching branches.
2. Used the standalone lifecycle scripts to stop only the positively verified
   Strategy Lab listener, restore research data while it was stopped, then
   restart it. The current listener is PID `23332` on `127.0.0.1:8560`.
3. Recovered the canonical frozen CSV bytes directly from the local recovery
   tree. Windows Git newline conversion had changed their bytes, so the
   immutable SHA-256 verifier correctly marked the snapshots as corrupted.
4. Added `strategy_lab/.gitattributes` with
   `data/frozen/objects/*.csv -text` to prevent future checkout line-ending
   conversion of content-addressed frozen objects.
5. Restored the standalone database migrations, including
   `002_strategy_lab_up.sql`, and confirmed `/api/strategy-lab/runs` now
   responds successfully. The UI's normal page load already uses cache-only
   coverage from `/api/strategy-lab/data/status`; the strict generic
   empty-universe validation remains unchanged.

## Verified standalone state

| Check | Result |
|---|---|
| Root page | HTTP 200 |
| `/api/status` | HTTP 200; `production_interaction: false`; `historical_enabled: false` |
| `/api/strategy-lab/runs` | HTTP 200 |
| Provider diagnostics | HTTP 200 |
| Five-year SPY snapshot detail | HTTP 200 |
| AAPL snapshot detail | HTTP 200 |
| Lifecycle status | `STATUS READY`, PID `23332` |

Validated frozen datasets visible to the standalone API include:

| Snapshot | Symbol | Bars | Provenance |
|---|---:|---:|---|
| `SNAP-c798d219999145ee876e6c4b` | SPY | 1,254 | `IBKR_TWS_RESEARCH_CLIENT` |
| `SNAP-e6929926f8487690306dbbd4` | AAPL | 1,368 | `IBKR_TWS_RESEARCH_CLIENT` |

Several older fixture manifests remain reported as `CORRUPTED` because they
reference no longer-present objects. They are retained rather than silently
deleted; the UI excludes them and offers only valid snapshots.

## Safety record

| Safety check | Result |
|---|---:|
| Broker orders, cancels, or modifications | 0 |
| IBKR historical requests during repair | 0 |
| Production interactions | 0 |
| Production restarts | 0 |
| Production source/configuration edits | 0 |

## Follow-up

The recovered Strategy Lab artifacts are staged but not committed on
`feature-crypto-scanner`. Commit or preserve these standalone changes before
another branch switch; no commit or branch operation was performed as part of
this repair.
