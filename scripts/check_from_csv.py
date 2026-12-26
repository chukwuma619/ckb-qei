"""Offline check: verify aggregate arithmetic directly from the published CSV and JSON files.
No RPC, no network, no per-address data.
Supports both:
- Phase 1 full-count snapshot (data/level1.json + data/balance_tiers.csv)
- 17 Dec 2026 preview snapshot (data/preview_20261217/level1.json + stratum_b_buckets.csv)"""
import argparse
import csv
import json
import os
import random


def check_preview(preview_dir):
    d = json.load(open(os.path.join(preview_dir, "level1.json"), encoding="utf-8"))
    A = d["stratum_a"]
    total = d["secp256k1_blake160_total_ckb_from_census"]
    rows = [
        (int(r["capacity_ckb"]), int(r["exposed_capacity_ckb"]))
        for r in csv.DictReader(open(os.path.join(preview_dir, "stratum_b_buckets.csv"), encoding="utf-8"))
    ]
    b_total = total - A["capacity_ckb"]
    share = lambda rs: sum(e for _, e in rs) / sum(c for c, _ in rs)
    f = lambda s: (A["exposed_capacity_ckb"] + b_total * s) / total
    rng = random.Random(1)
    n = len(rows)
    bs = []
    for _ in range(5000):
        c = e = 0
        for _ in range(n):
            x = rows[rng.randrange(n)]
            c += x[0]
            e += x[1]
        bs.append(e / c)
    bs.sort()
    print(f"[preview 2026-12-17] buckets={n}  stratum A={A['exposed_capacity_ckb']/A['capacity_ckb']:.2%}  stratum B sample={share(rows):.2%}")
    print(f"  recomputed: estimate={f(share(rows)):.2%}  bootstrap95=[{f(bs[125]):.2%}, {f(bs[4874]):.2%}]  bounds=[{f(0):.2%}, {f(1):.2%}]")
    print(
        "  published: ",
        {k: d["estimate"][k] for k in ("estimate_exposed_share", "assumption_free_bounds_share")},
        d["estimate"]["bootstrap"]["total_share_95"],
    )


def check_full(data_dir):
    l1_path = os.path.join(data_dir, "level1.json")
    tier_path = os.path.join(data_dir, "balance_tiers.csv")
    d = json.load(open(l1_path, encoding="utf-8"))
    if d.get("mode") != "full_count":
        print(f"[{data_dir}] level1.json mode={d.get('mode')!r} (not a full_count snapshot); skipping full-count tier check.")
        return
    rows = list(csv.DictReader(open(tier_path, encoding="utf-8")))
    tot_locks = sum(int(r["locks"]) for r in rows)
    exp_locks = sum(int(r["exposed_locks"]) for r in rows)
    undet_locks = sum(int(r["undetermined_locks"]) for r in rows)
    tot_cap = sum(float(r["capacity_ckb"]) for r in rows)
    exp_cap = sum(float(r["exposed_capacity_ckb"]) for r in rows)
    pub = d["total_default_lock"]
    assert tot_locks == pub["locks"], f"locks mismatch: {tot_locks} != {pub['locks']}"
    assert exp_locks == pub["exposed_locks"], f"exposed_locks mismatch: {exp_locks} != {pub['exposed_locks']}"
    assert undet_locks == pub["undetermined_locks"], f"undetermined mismatch: {undet_locks} != {pub['undetermined_locks']}"
    assert abs(tot_cap - pub["capacity_ckb"]) < 1e-3, f"capacity mismatch: {tot_cap} != {pub['capacity_ckb']}"
    assert abs(exp_cap - pub["exposed_capacity_ckb"]) < 1e-3, f"exposed_cap mismatch: {exp_cap} != {pub['exposed_capacity_ckb']}"
    print(
        f"[full_count] verified {len(rows)} balance tiers: locks={tot_locks:,} (exposed={exp_locks:,}, undet={undet_locks:,}), "
        f"capacity={tot_cap:,.2f} CKB, exposed={exp_cap:,.2f} CKB ({exp_cap / tot_cap:.4%})"
    )


def main():
    ap = argparse.ArgumentParser(description="Offline arithmetic check from published aggregate CSV/JSON files")
    ap.add_argument("--data-dir", default="data", help="Data directory (default: data)")
    ap.add_argument("--preview-dir", default="data/preview_20261217", help="17 Dec preview directory")
    args = ap.parse_args()
    if os.path.exists(os.path.join(args.preview_dir, "level1.json")):
        check_preview(args.preview_dir)
    if os.path.exists(os.path.join(args.data_dir, "balance_tiers.csv")):
        check_full(args.data_dir)


if __name__ == "__main__":
    main()
