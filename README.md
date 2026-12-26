# CKB Quantum Exposure Index (Phase 1)

Reproducible measurement and public aggregate report of how much CKB under the default lock
(`secp256k1_blake160`) and in Nervos DAO sits behind public keys that are already published on-chain,
alongside SPHINCS+ post-quantum lock adoption.

Built for the Spark Program proposal
[CKB Quantum Exposure Index](https://talk.nervos.org/t/spark-program-ckb-quantum-exposure-index-how-much-ckb-sits-behind-public-keys-that-are-already-on-chain/11453).
Runs entirely against the public CKB mainnet RPC (`https://mainnet.ckb.dev/`) and the public CKB Explorer
API—no local node or paid infrastructure required.

**"Exposed" here means only that the public key has been published on-chain** (the exact lock has consumed
at least one cell in a committed transaction). It does not mean stolen, at risk today, or breakable with any
computer that exists now. See [METHODOLOGY.md](METHODOLOGY.md) for exact definitions, validation design,
and blind spots.

## Quick start

```bash
# Offline arithmetic check (no network)
python3 scripts/check_from_csv.py

# Full reproduction from CKB mainnet (Python 3.10+)
./reproduce.sh
```

See [REPRODUCTION.md](REPRODUCTION.md) for resuming interrupted scans, single-lock local checks, and
environment variables.

## Repository layout

```
reproduce.sh               One-command full reproduction pipeline
qei/common.py              RPC & Explorer clients, hashing, lock_has_spent, Clopper-Pearson CIs, bech32m
scripts/census.py          Default-lock total, SPHINCS+ metrics, Nervos DAO by lock/phase, Explorer cross-check
scripts/level1.py          Full Level-1 count (no sampling, resumable, fresh-per-run cache, balance tiers)
scripts/validate.py        Per-class validation (600 checks), raw-tx sig recovery, Explorer tx-count check, cross-run check
scripts/build_report.py    Generates data/report.json, REPORT.md, docs/index.html, TALK_POST_DRAFT.md
scripts/check_from_csv.py  Offline arithmetic verification for full count and preserved 17 Dec preview
data/                      Published aggregates only (plus data/preview_20261217/ preserved for comparison)
docs/                      One-off static report page (GitHub Pages ready, zero external dependencies)
tests/test_qei.py          Offline unit tests
METHODOLOGY.md             Phase-1 methodology (v1.0)
REPRODUCTION.md            Third-party reproduction guide
```

## Privacy

`data/` and `docs/` contain aggregates only: totals, shares, balance tiers covering many locks each, and
validation outcome counts. No addresses or per-lock results are published. Per-lock working files stay in
`cache/` (gitignored).

## Licence

Note: this README previously listed MIT (code) and CC BY 4.0 (data), while the Spark proposal states
MIT/Apache-2.0 and no `LICENSE` file has been added yet. Confirm the final licence choice and add the
corresponding `LICENSE` file before publishing.
