"""Offline check: verify aggregate arithmetic directly from the published CSV and JSON files.
No RPC, no network, no per-address data.
Supports both:
- Full-count snapshot (data/level1.json + data/balance_tiers.csv)
- 17 Dec 2026 preview snapshot (data/preview_20261217/level1.json + stratum_b_buckets.csv)"""
import argparse
import csv
import json
import os
import random


def _require(cond, msg):
    if not cond:
        raise SystemExit(msg)


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _read_csv(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def check_preview(preview_dir):
    d = _read_json(os.path.join(preview_dir, "level1.json"))
    A = d["stratum_a"]
    total = d["secp256k1_blake160_total_ckb_from_census"]
    rows = [
        (int(r["capacity_ckb"]), int(r["exposed_capacity_ckb"]))
        for r in _read_csv(os.path.join(preview_dir, "stratum_b_buckets.csv"))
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
    d = _read_json(l1_path)
    if d.get("mode") != "full_count":
        print(f"[{data_dir}] level1.json mode={d.get('mode')!r} (not a full_count snapshot); skipping full-count tier check.")
        return
    rows = _read_csv(tier_path)
    tot_cells = sum(int(r["cells"]) for r in rows)
    tot_locks = sum(int(r["locks"]) for r in rows)
    exp_locks = sum(int(r["exposed_locks"]) for r in rows)
    nexp_locks = sum(int(r["not_exposed_locks"]) for r in rows)
    undet_locks = sum(int(r["undetermined_locks"]) for r in rows)
    tot_cap = sum(float(r["capacity_ckb"]) for r in rows)
    exp_cap = sum(float(r["exposed_capacity_ckb"]) for r in rows)
    undet_cap = sum(float(r["undetermined_capacity_ckb"]) for r in rows)
    pub = d["total_default_lock"]
    _require(tot_cells == pub["cells"], f"cells mismatch: {tot_cells} != {pub['cells']}")
    _require(tot_locks == pub["locks"], f"locks mismatch: {tot_locks} != {pub['locks']}")
    _require(exp_locks == pub["exposed_locks"], f"exposed_locks mismatch: {exp_locks} != {pub['exposed_locks']}")
    _require(nexp_locks == pub["not_exposed_locks"], f"not_exposed_locks mismatch: {nexp_locks} != {pub['not_exposed_locks']}")
    _require(undet_locks == pub["undetermined_locks"], f"undetermined mismatch: {undet_locks} != {pub['undetermined_locks']}")
    _require(abs(tot_cap - pub["capacity_ckb"]) < 1e-3, f"capacity mismatch: {tot_cap} != {pub['capacity_ckb']}")
    _require(abs(exp_cap - pub["exposed_capacity_ckb"]) < 1e-3, f"exposed_cap mismatch: {exp_cap} != {pub['exposed_capacity_ckb']}")
    _require(abs(undet_cap - pub["undetermined_capacity_ckb"]) < 1e-3, f"undetermined_cap mismatch: {undet_cap} != {pub['undetermined_capacity_ckb']}")
    share_str = f"{exp_cap / tot_cap:.4%}" if tot_cap > 0 else "n/a"
    print(
        f"[full_count] verified {len(rows)} balance tiers: cells={tot_cells:,}, locks={tot_locks:,} "
        f"(exposed={exp_locks:,}, not_exposed={nexp_locks:,}, undet={undet_locks:,}), "
        f"capacity={tot_cap:,.2f} CKB, exposed={exp_cap:,.2f} CKB ({share_str})"
    )

    # Stratum A bands check
    sa = d["stratum_a_large_cells"]
    sb = d["stratum_b_small_cells"]
    band_path = os.path.join(data_dir, "stratum_a_bands.csv")
    if os.path.exists(band_path):
        brows = _read_csv(band_path)
        _require(sum(int(r["locks"]) for r in brows) == sa["locks"], "stratum_a_bands locks mismatch")
        _require(sum(int(r["exposed_locks"]) for r in brows) == sa["exposed_locks"], "stratum_a_bands exposed_locks mismatch")
        _require(sum(int(r["undetermined_locks"]) for r in brows) == sa["undetermined_locks"], "stratum_a_bands undetermined_locks mismatch")
        _require(abs(sum(float(r["capacity_ckb"]) for r in brows) - sa["capacity_ckb"]) < 1e-3, "stratum_a_bands capacity mismatch")
        _require(abs(sum(float(r["exposed_capacity_ckb"]) for r in brows) - sa["exposed_capacity_ckb"]) < 1e-3, "stratum_a_bands exposed_capacity mismatch")
        print(f"[full_count] verified {len(brows)} stratum A bands")

    # Stratum A + Stratum B == total capacity & cells
    _require(sa["cells"] + sb["cells"] == pub["cells"], "stratum A + B cells != total cells")
    _require(abs(sa["capacity_ckb"] + sb["capacity_ckb"] - pub["capacity_ckb"]) < 1e-3, "stratum A + B capacity != total capacity")
    _require(abs(sa["exposed_capacity_ckb"] + sb["exposed_capacity_ckb"] - pub["exposed_capacity_ckb"]) < 1e-3, "stratum A + B exposed capacity != total")

    # DAO CSV vs census.json
    census_path = os.path.join(data_dir, "census.json")
    dao_path = os.path.join(data_dir, "dao_by_lock.csv")
    census = _read_json(census_path) if os.path.exists(census_path) else None
    if census and os.path.exists(dao_path):
        drows = _read_csv(dao_path)
        _require(sum(int(r["cells"]) for r in drows) == census["dao_cells"], "dao_by_lock cells != census dao_cells")
        _require(abs(sum(float(r["capacity_ckb"]) for r in drows) - census["dao_total_ckb"]) < 1e-3, "dao_by_lock capacity != census dao_total_ckb")
        _require(abs(sum(float(r["deposit_ckb"]) for r in drows) - census["dao_deposit_ckb"]) < 1e-3, "dao_by_lock deposit != census dao_deposit_ckb")
        _require(abs(sum(float(r["withdrawing_ckb"]) for r in drows) - census["dao_withdrawing_ckb"]) < 1e-3, "dao_by_lock withdrawing != census dao_withdrawing_ckb")
        print(f"[full_count] verified {len(drows)} dao_by_lock rows against census.json")

    # Validation per-class arithmetic
    val_path = os.path.join(data_dir, "validation.json")
    val = _read_json(val_path) if os.path.exists(val_path) else None
    if val:
        for cls, cdata in val.get("by_class", {}).items():
            for lab in ("exposed", "not_exposed"):
                s = cdata.get(lab, {})
                _require(s["passed"] + s["failed"] == s["conclusive_n"], f"validation {cls}/{lab}: passed + failed != conclusive_n")
                _require(s["conclusive_n"] + s["inconclusive_or_skipped"] == s["checked_total"], f"validation {cls}/{lab}: conclusive + inconclusive != checked_total")
        print("[full_count] verified validation.json per-class arithmetic")

    # report.json consistency and numeric types
    rep_path = os.path.join(data_dir, "report.json")
    if os.path.exists(rep_path) and census and val:
        rep = _read_json(rep_path)
        _require(rep["census"] == census, "report.json census != census.json")
        _require(rep["level1_full_count"] == d, "report.json level1_full_count != level1.json")
        _require(rep["validation"] == val, "report.json validation != validation.json")
        for key, num_fields in (
            ("balance_tiers", ("cells", "locks", "capacity_ckb", "exposed_capacity_ckb", "exposed_share")),
            ("dao_by_lock", ("cells", "distinct_locks", "capacity_ckb", "deposit_ckb", "withdrawing_ckb")),
            ("stratum_a_bands", ("locks", "exposed_locks", "capacity_ckb", "exposed_capacity_ckb")),
        ):
            for row in rep.get(key, []):
                for f in num_fields:
                    _require(isinstance(row[f], (int, float)), f"report.json {key}.{f} is not numeric: {row[f]!r}")
        print("[full_count] verified report.json equality and numeric CSV types")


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
