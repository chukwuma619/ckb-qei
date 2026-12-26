#!/usr/bin/env bash
# One-command Phase 1 reproduction.
# Usage: ./reproduce.sh [RPC_URL]   (default: https://mainnet.ckb.dev/)
set -euo pipefail
cd "$(dirname "$0")"
export CKB_RPC="${1:-https://mainnet.ckb.dev/}"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
mkdir -p data cache docs
.venv/bin/python scripts/census.py
.venv/bin/python scripts/level1.py
.venv/bin/python scripts/validate.py
.venv/bin/python scripts/supplement_validation.py
.venv/bin/python scripts/build_report.py
echo "Done. Aggregates in data/, report in REPORT.md, static page in docs/index.html."
echo "Per-lock working files stay in cache/ (gitignored; do not publish)."
