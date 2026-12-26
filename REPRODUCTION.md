# Third-Party Reproduction Guide

Anyone with a Linux or macOS machine, Python 3.10+, and internet access can reproduce every figure in the
CKB Quantum Exposure Index report against the public mainnet RPC (`https://mainnet.ckb.dev/`) and
the public CKB Explorer API. No local CKB node or paid infrastructure is required.

Note on `coincurve`: `requirements.txt` specifies `coincurve>=20`, which is only needed by live runs of
`scripts/validate.py` and `scripts/supplement_validation.py` (offline checks and unit tests use stdlib only).
`coincurve` publishes prebuilt wheels for Python 3.10–3.13; Python 3.14 builds it from source.

## 1. Quick offline arithmetic check (seconds, no network)

Verify that the published aggregate CSVs and JSONs are internally consistent:

```bash
python3 scripts/check_from_csv.py
```

This checks the preserved 17 Dec 2026 preview bootstrap (`data/preview_20261217/`), confirms that
`data/balance_tiers.csv`, `data/stratum_a_bands.csv`, and `data/dao_by_lock.csv` sum exactly to `data/level1.json`
and `data/census.json`, checks `data/validation.json` per-class arithmetic, and verifies `data/report.json`
consistency and numeric types.

## 2. Check a single lock you control locally

```bash
python3 - <<'PY'
from qei.common import SECP256K1_BLAKE160, lock_has_spent, script
args_hex = "0x..."  # 20-byte blake160 lock args
print("Level-1 exposed:", lock_has_spent(script(SECP256K1_BLAKE160, args_hex)))
PY
```

## 3. Full one-command reproduction from CKB mainnet

```bash
./reproduce.sh                          # uses https://mainnet.ckb.dev/
# or with another public/private RPC endpoint:
./reproduce.sh https://mainnet.ckbapp.dev/
```

What `./reproduce.sh` runs, in order:
1. `scripts/census.py` (~1.5 min): default-lock capacity census, SPHINCS+ cells/locks/capacity, Nervos DAO
   cells by lock family and phase, and Explorer `total_deposit` cross-check. Writes `data/census.json` and
   `data/dao_by_lock.csv`.
2. `scripts/level1.py` (~1.5–3 hours at 4 polite workers): full enumeration of exact `0x` plus all 256 1-byte
   prefixes (`0x00`..`0xff`), checks every unique default lock once with `lock_has_spent`, and writes
   `data/level1.json`, `data/balance_tiers.csv`, and `data/stratum_a_bands.csv`.
3. `scripts/validate.py` (~15–30 min): draws 100 exposed + 100 not-exposed locks in each of 3 classes
   (`large_cells`, `small_cells`, `dao` = 600 checks, seed `20261217`), verifies exposed locks via raw-tx
   signature recovery (trying alternative spending txs if a tx has > 300 inputs), verifies not-exposed locks
   via CKB Explorer (resolving truncated input lists via `/api/v1/transactions/{hash}` with raw RPC fallback),
   compares Explorer vs RPC tx counts (`group_by_transaction = true`), runs cross-run monotonicity if an earlier
   completed run exists, and writes `data/validation.json`.
4. `scripts/supplement_validation.py` (no-op when every group already has 100 conclusive checks): if any of the
   six groups finishes below 100 conclusive checks, draws deterministic supplemental locks from the same group
   with the same seed until the group reaches 100 conclusive checks. The original `data/validation.json` is kept
   in `cache/runs/<run_id>/validation_public_original.json`, and the rewritten `data/validation.json` preserves
   original counts under `original_sample`.
5. `scripts/build_report.py` (< 1 sec): generates `data/report.json`, `REPORT.md`, `docs/index.html`,
   and `TALK_POST_DRAFT.md` directly from the aggregate files in `data/`.

## 4. Resuming an interrupted scan

Both `scripts/level1.py` and `scripts/validate.py` save checkpoints under `cache/runs/<run_id>/`:
- To resume an interrupted full scan, simply re-run `python3 scripts/level1.py` (it detects
  `cache/runs/latest_incomplete.txt`) or pass `--run-id <run_id>`.
- To start a brand-new scan with a fresh exposure cache (recommended for a new date so stale `not_exposed`
  entries are never reused), pass `--fresh`.
- To smoke-test the full pipeline on a tiny prefix subset without touching `data/`:

```bash
.venv/bin/python scripts/level1.py --prefixes exact0x,0x00 --out-dir cache/smoke_out
```

## 5. Environment variables

- `CKB_RPC`: JSON-RPC endpoint URL (default `https://mainnet.ckb.dev/`).
- `CKB_EXPLORER_API`: CKB Explorer API base URL (default `https://mainnet-api.explorer.nervos.org`).
- `QEI_WORKERS`: parallel RPC workers for `level1.py` (default `4`; keep low on public endpoints).
- `QEI_VALIDATE_N`: validation sample size per class and label (default `100` -> 600 checks).
- `QEI_VALIDATE_SEED`: validation RNG seed (default `20261217`).
- `QEI_EXPLORER_DELAY`: polite delay in seconds between Explorer API calls (default `0.15`).

## 6. Privacy rule

Never commit or publish `cache/`. Only `data/` and `docs/` contain aggregate-only outputs.
