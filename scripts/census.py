"""Capacity census: default lock total, SPHINCS+ metrics (capacity, cells, distinct locks, DAO share),
and Nervos DAO cells by lock and phase, cross-checked against CKB Explorer.
Writes data/census.json and data/dao_by_lock.csv (aggregates only).
Per-lock DAO working files stay in cache/ (gitignored, never published)."""
import argparse
import collections
import csv
import datetime
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qei.common import (
    LOCK_CANONICAL_HASH_TYPES,
    LOCK_NAMES,
    NERVOS_DAO,
    RPC_URL,
    SECP256K1_BLAKE160,
    SHANNONS,
    SPHINCS_PLUS,
    capacity,
    capacity_split,
    explorer_get,
    get_cells_all,
    script,
    search_key,
    tip,
    write_json,
)

DAO_CSV_FIELDS = ["lock", "cells", "distinct_locks", "capacity_ckb", "deposit_ckb", "withdrawing_ckb"]


def circulating_supply():
    """CKB Explorer public API (independent of the RPC node). Optional."""
    try:
        raw = explorer_get("/api/v1/market_data/circulating_supply", timeout=30, raw_text=True)
        return float(raw.strip().strip('"'))
    except Exception as e:
        print("circulating supply unavailable:", e, file=sys.stderr)
        return None


def explorer_dao_total_deposit():
    """CKB Explorer Nervos DAO total_deposit (independent cross-check)."""
    try:
        d = explorer_get("/api/v1/contracts/nervos_dao", timeout=30)
        return int(d["data"]["attributes"]["total_deposit"]) / SHANNONS
    except Exception as e:
        print("explorer DAO total unavailable:", e, file=sys.stderr)
        return None


def main():
    ap = argparse.ArgumentParser(description="CKB Quantum Exposure Index: capacity census")
    ap.add_argument("--out-dir", default="data", help="Output directory for aggregate JSON/CSV (default: data)")
    ap.add_argument("--cache-dir", default="cache", help="Private cache directory (default: cache)")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    os.makedirs(args.cache_dir, exist_ok=True)

    start = tip()
    print(f"census: start tip={start['number']}", flush=True)

    secp_cap, h_lo, h_hi = capacity_split(SECP256K1_BLAKE160)
    print(f"  secp256k1_blake160 total={secp_cap / SHANNONS:,.2f} CKB (heights {h_lo}-{h_hi})", flush=True)

    sph_cap_rpc, h_s = capacity(search_key(script(SPHINCS_PLUS)))
    sph_cells = get_cells_all(search_key(script(SPHINCS_PLUS)))
    sph_tip_after_cells = tip()["number"]
    sph_locks = {c["output"]["lock"]["args"] for c in sph_cells}
    sph_cap_enum = sum(int(c["output"]["capacity"], 16) for c in sph_cells)
    print(
        f"  sphincs_plus: {len(sph_cells)} cells, {len(sph_locks)} distinct locks, "
        f"{sph_cap_enum / SHANNONS:,.2f} CKB (height {h_s}->{sph_tip_after_cells})",
        flush=True,
    )

    dao_tip_start = tip()["number"]
    cells = get_cells_all(search_key(script(NERVOS_DAO), "type"))
    dao_tip_end = tip()["number"]
    by = collections.defaultdict(
        lambda: {
            "cells": 0,
            "capacity_shannons": 0,
            "deposit_shannons": 0,
            "withdrawing_shannons": 0,
            "locks": set(),
        }
    )
    dao_secp = collections.Counter()
    dao_secp_deposit = collections.Counter()
    dao_secp_withdrawing = collections.Counter()
    for c in cells:
        l = c["output"]["lock"]
        name = LOCK_NAMES.get(l["code_hash"], "other")
        canonical_ht = LOCK_CANONICAL_HASH_TYPES.get(name, "type")
        if name != "other" and l["hash_type"] != canonical_ht:
            name += "_" + l["hash_type"]
        cap = int(c["output"]["capacity"], 16)
        is_deposit = c["output_data"] == "0x0000000000000000"
        d = by[name]
        d["cells"] += 1
        d["capacity_shannons"] += cap
        d["locks"].add((l["code_hash"], l["hash_type"], l["args"]))
        d["deposit_shannons" if is_deposit else "withdrawing_shannons"] += cap
        if l["code_hash"] == SECP256K1_BLAKE160[0] and l["hash_type"] == "type":
            dao_secp[l["args"]] += cap
            if is_deposit:
                dao_secp_deposit[l["args"]] += cap
            else:
                dao_secp_withdrawing[l["args"]] += cap

    end = tip()

    rows = []
    for name, d in sorted(by.items(), key=lambda x: -x[1]["capacity_shannons"]):
        rows.append(
            {
                "lock": name,
                "cells": d["cells"],
                "distinct_locks": len(d["locks"]),
                "capacity_ckb": d["capacity_shannons"] / SHANNONS,
                "deposit_ckb": d["deposit_shannons"] / SHANNONS,
                "withdrawing_ckb": d["withdrawing_shannons"] / SHANNONS,
            }
        )

    dao_csv_path = os.path.join(args.out_dir, "dao_by_lock.csv")
    with open(dao_csv_path + ".tmp", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=DAO_CSV_FIELDS)
        w.writeheader()
        w.writerows(rows)
    os.replace(dao_csv_path + ".tmp", dao_csv_path)

    dao_total = sum(d["capacity_shannons"] for d in by.values()) / SHANNONS
    dao_deposit = sum(d["deposit_shannons"] for d in by.values()) / SHANNONS
    dao_withdrawing = sum(d["withdrawing_shannons"] for d in by.values()) / SHANNONS
    sph_dao = next((r["capacity_ckb"] for r in rows if r["lock"] == "sphincs_plus"), 0.0)
    sph_dao_cells = next((r["cells"] for r in rows if r["lock"] == "sphincs_plus"), 0)
    sph_dao_locks = next((r["distinct_locks"] for r in rows if r["lock"] == "sphincs_plus"), 0)

    circ = circulating_supply()
    exp_dao_dep = explorer_dao_total_deposit()

    out = {
        "run_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "rpc": RPC_URL,
        "tip_at_start": start,
        "tip_at_end": end,
        "secp256k1_blake160_total_ckb": secp_cap / SHANNONS,
        "secp256k1_blake160_indexer_heights": [h_lo, h_hi],
        "sphincs_plus_total_ckb": sph_cap_enum / SHANNONS,
        "sphincs_plus_total_ckb_rpc_capacity": sph_cap_rpc / SHANNONS,
        "sphincs_plus_cells": len(sph_cells),
        "sphincs_plus_distinct_locks": len(sph_locks),
        "sphincs_plus_dao_ckb": sph_dao,
        "sphincs_plus_dao_cells": sph_dao_cells,
        "sphincs_plus_dao_distinct_locks": sph_dao_locks,
        "sphincs_plus_indexer_height": h_s,
        "sphincs_plus_cells_tip": sph_tip_after_cells,
        "sphincs_plus_share_in_dao": sph_dao / (sph_cap_enum / SHANNONS) if sph_cap_enum else None,
        "dao_cells": len(cells),
        "dao_heights": [dao_tip_start, dao_tip_end],
        "dao_total_ckb": dao_total,
        "dao_deposit_ckb": dao_deposit,
        "dao_withdrawing_ckb": dao_withdrawing,
        "circulating_supply_ckb_explorer": circ,
        "cross_check_explorer_dao_total_deposit_ckb": exp_dao_dep,
    }
    if exp_dao_dep is not None:
        out["cross_check_dao_deposit_diff_ckb"] = dao_deposit - exp_dao_dep
        out["cross_check_dao_deposit_diff_share"] = (dao_deposit - exp_dao_dep) / exp_dao_dep if exp_dao_dep else None
    if circ:
        out["secp_share_of_circulating"] = out["secp256k1_blake160_total_ckb"] / circ
        out["sphincs_plus_share_of_circulating"] = out["sphincs_plus_total_ckb"] / circ

    write_json(os.path.join(args.out_dir, "census.json"), out)

    # Private per-lock DAO working files (never published)
    write_json(os.path.join(args.cache_dir, "dao_secp_args.json"), sorted(dao_secp.keys()))
    write_json(os.path.join(args.cache_dir, "dao_secp_capacity.json"), dict(dao_secp))
    write_json(
        os.path.join(args.cache_dir, "dao_secp_phases.json"),
        {
            "deposit": dict(dao_secp_deposit),
            "withdrawing": dict(dao_secp_withdrawing),
            "dao_heights": [dao_tip_start, dao_tip_end],
        },
    )
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
