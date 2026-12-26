"""Full Level-1 exposure count for the CKB default lock (secp256k1_blake160) and default-lock Nervos DAO.
No sampling: enumerates exact args '0x' plus all 256 1-byte args prefixes ('0x00'..'0xff'), groups cells
by lock, checks each unique lock once via lock_has_spent, and reuses the results across all strata,
balance tiers, and Nervos DAO default-lock cells.

Each run gets its own fresh exposure cache under cache/runs/<run_id>/ so stale 'not exposed' labels from
older runs are never silently reused across runs. Interrupted runs can be resumed with --run-id (or
automatically when an incomplete run is present and --fresh is not passed).

Writes aggregate-only files to data/. Per-lock working files stay in cache/ (gitignored, never published)."""
import argparse
import collections
import concurrent.futures as cf
import csv
import datetime
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qei.common import (
    NERVOS_DAO,
    RPC_URL,
    SECP256K1_BLAKE160,
    SHANNONS,
    enumerate_cells_by_prefix,
    get_cells_all,
    lock_has_spent,
    script,
    search_key,
    tip,
    write_json,
)

THRESHOLD = 1_000_000 * SHANNONS
DEFAULT_WORKERS = int(os.environ.get("QEI_WORKERS", "4"))

# Balance tiers over each lock's total live default-lock CKB.
BALANCE_TIERS = [
    (0, 1_000, "<1,000"),
    (1_000, 10_000, "1,000-10,000"),
    (10_000, 100_000, "10,000-100,000"),
    (100_000, 1_000_000, "100,000-1,000,000"),
    (1_000_000, 10_000_000, "1,000,000-10,000,000"),
    (10_000_000, 100_000_000, "10,000,000-100,000,000"),
    (100_000_000, None, ">=100,000,000"),
]

# Stratum A bands (over each lock's cells >= 1M CKB) for direct continuity with preview.
STRATUM_A_BANDS = [
    (1_000_000, 10_000_000),
    (10_000_000, 100_000_000),
    (100_000_000, None),
]


def parse_prefixes(spec):
    """Parse --prefixes like '0x00,0x01' or '0x00-0x03' or 'exact0x,0x00'.
    Validates byte-aligned hex and rejects duplicate or overlapping prefixes."""
    out = []
    for part in spec.split(","):
        part = part.strip().lower()
        if not part:
            continue
        if part in ("0x", "exact0x"):
            out.append("exact0x")
        elif "-" in part:
            lo_s, hi_s = part.split("-", 1)
            lo = int(lo_s.strip(), 16)
            hi = int(hi_s.strip(), 16)
            if not (0 <= lo <= hi <= 0xFF):
                raise ValueError(f"Invalid prefix range {part!r}: bounds must satisfy 0x00 <= lo <= hi <= 0xff")
            for i in range(lo, hi + 1):
                out.append("0x" + format(i, "02x"))
        else:
            p = part if part.startswith("0x") else "0x" + part
            if len(p) < 4 or len(p) % 2 != 0:
                raise ValueError(f"Invalid byte-aligned prefix {part!r}: must have even length >= 4 (e.g. '0x00')")
            try:
                bytes.fromhex(p[2:])
            except ValueError as e:
                raise ValueError(f"Invalid hex prefix {part!r}") from e
            out.append(p)

    seen = set()
    hex_prefixes = []
    for p in out:
        if p in seen:
            raise ValueError(f"Duplicate prefix {p!r} in --prefixes")
        seen.add(p)
        if p != "exact0x":
            hex_prefixes.append(p)

    for i, a in enumerate(hex_prefixes):
        for b in hex_prefixes[i + 1 :]:
            if a.startswith(b) or b.startswith(a):
                raise ValueError(f"Overlapping prefixes {a!r} and {b!r} in --prefixes")
    return out


def all_full_prefixes():
    return ["exact0x"] + ["0x" + format(i, "02x") for i in range(256)]


def is_dao_cell(cell):
    t = cell["output"].get("type")
    if not t:
        return False
    return t.get("code_hash") == NERVOS_DAO[0] and t.get("hash_type") == NERVOS_DAO[1]


def aggregate_prefix_cells(cells):
    """Group cells from one prefix into compact per-lock stats."""
    locks = {}
    for c in cells:
        a = c["output"]["lock"]["args"]
        cap = int(c["output"]["capacity"], 16)
        rec = locks.get(a)
        if rec is None:
            rec = {
                "total_cap": 0,
                "total_cells": 0,
                "large_cap": 0,
                "large_cells": 0,
                "small_cap": 0,
                "small_cells": 0,
                "dao_cap": 0,
                "dao_cells": 0,
                "dao_deposit_cap": 0,
                "dao_withdrawing_cap": 0,
            }
            locks[a] = rec
        rec["total_cap"] += cap
        rec["total_cells"] += 1
        if cap >= THRESHOLD:
            rec["large_cap"] += cap
            rec["large_cells"] += 1
        else:
            rec["small_cap"] += cap
            rec["small_cells"] += 1
        if is_dao_cell(c):
            rec["dao_cap"] += cap
            rec["dao_cells"] += 1
            if c.get("output_data") == "0x0000000000000000":
                rec["dao_deposit_cap"] += cap
            else:
                rec["dao_withdrawing_cap"] += cap
    return locks


def enumerate_prefixes(prefixes, run_dir, workers):
    """Stage 1: enumerate all cells across the requested prefixes, saving per-prefix checkpoints."""
    pref_dir = os.path.join(run_dir, "prefixes")
    os.makedirs(pref_dir, exist_ok=True)
    todo = [p for p in prefixes if not os.path.exists(os.path.join(pref_dir, f"{p}.json"))]
    done_initial = len(prefixes) - len(todo)
    print(f"stage 1 (enumeration): {len(prefixes)} prefixes ({done_initial} cached in this run, {len(todo)} todo)", flush=True)

    t0 = time.time()
    completed = 0

    def work(pref):
        if pref == "exact0x":
            cs = get_cells_all(search_key(script(SECP256K1_BLAKE160, "0x"), "lock", "exact"))
        else:
            cs = enumerate_cells_by_prefix(SECP256K1_BLAKE160, pref, kind="lock")
        agg = aggregate_prefix_cells(cs)
        payload = {
            "prefix": pref,
            "cells": len(cs),
            "locks_count": len(agg),
            "tip_after": tip()["number"],
            "locks": agg,
        }
        write_json(os.path.join(pref_dir, f"{pref}.json"), payload)
        return pref, len(cs), len(agg)

    if todo:
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(work, p): p for p in todo}
            for fut in cf.as_completed(futs):
                pref, ncells, nlocks = fut.result()
                completed += 1
                if completed % 16 == 0 or completed == len(todo):
                    elapsed = time.time() - t0
                    rate = completed / elapsed if elapsed > 0 else 0
                    eta = (len(todo) - completed) / rate if rate > 0 else 0
                    print(
                        f"  enumerated {done_initial + completed}/{len(prefixes)} prefixes "
                        f"(last={pref}: {ncells} cells, {nlocks} locks; elapsed={elapsed:.0f}s, eta={eta:.0f}s)",
                        flush=True,
                    )

    # Merge all prefix files into one per-lock dict
    merged = {}
    prefix_tips = []
    for pref in prefixes:
        with open(os.path.join(pref_dir, f"{pref}.json"), encoding="utf-8") as f:
            d = json.load(f)
        prefix_tips.append(d["tip_after"])
        for a, rec in d["locks"].items():
            if a in merged:
                for k in rec:
                    merged[a][k] += rec[k]
            else:
                merged[a] = dict(rec)

    write_json(os.path.join(run_dir, "locks.json"), merged)
    return merged, (min(prefix_tips) if prefix_tips else None), (max(prefix_tips) if prefix_tips else None), bool(todo)


def check_exposure_all(args_list, run_dir, workers, checkpoint_every=250, checkpoint_seconds=60.0):
    """Stage 2: check lock_has_spent once for each unique lock, saving completed results
    independently of submission order with bounded in-flight concurrency and periodic checkpoints."""
    exp_path = os.path.join(run_dir, "exposure.json")
    if os.path.exists(exp_path):
        with open(exp_path, encoding="utf-8") as f:
            exposure = json.load(f)
    else:
        exposure = {}
    unique_args = sorted(set(args_list))
    todo = [a for a in unique_args if a not in exposure]
    already_done = len(unique_args) - len(todo)
    print(
        f"stage 2 (exposure): {len(unique_args)} unique locks "
        f"({already_done} already checked in this run, {len(todo)} todo)",
        flush=True,
    )

    if not todo:
        return exposure

    t0 = time.monotonic()
    last_save = t0
    checked = 0
    since_save = 0
    max_in_flight = max(workers * 4, 8)
    it = iter(todo)
    in_flight = {}

    def work(a):
        return a, lock_has_spent(script(SECP256K1_BLAKE160, a))

    def save_checkpoint():
        nonlocal last_save, since_save
        write_json(exp_path, exposure)
        last_save = time.monotonic()
        since_save = 0
        elapsed = last_save - t0
        rate = checked / elapsed if elapsed > 0 else 0
        eta = (len(todo) - checked) / rate if rate > 0 else 0
        total_done = already_done + checked
        print(
            f"  checked {total_done}/{len(unique_args)} locks "
            f"({100.0 * total_done / len(unique_args):.1f}%, {rate:.1f}/s, eta={eta / 60:.1f}m)",
            flush=True,
        )

    try:
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            def refill():
                while len(in_flight) < max_in_flight:
                    try:
                        a = next(it)
                    except StopIteration:
                        break
                    in_flight[ex.submit(work, a)] = time.monotonic()

            refill()
            while in_flight:
                done_futs, _ = cf.wait(in_flight.keys(), timeout=30.0, return_when=cf.FIRST_COMPLETED)
                now = time.monotonic()
                if not done_futs:
                    oldest = max(now - started for started in in_flight.values())
                    print(
                        f"  waiting: {len(in_flight)} locks in-flight, oldest running {oldest:.0f}s "
                        f"(saved {already_done + checked - since_save}/{len(unique_args)})",
                        flush=True,
                    )
                    if since_save > 0 and now - last_save >= checkpoint_seconds:
                        save_checkpoint()
                    continue
                for fut in done_futs:
                    in_flight.pop(fut)
                    a, res = fut.result()
                    exposure[a] = res
                    checked += 1
                    since_save += 1
                refill()
                if since_save >= checkpoint_every or (since_save > 0 and time.monotonic() - last_save >= checkpoint_seconds):
                    save_checkpoint()
    finally:
        if since_save > 0 or not os.path.exists(exp_path):
            write_json(exp_path, exposure)
    return exposure


def summarize_class(locks_dict, exposure, cap_key, cells_key, include_top20=False):
    sel = {a: r for a, r in locks_dict.items() if r[cells_key] > 0}
    total_cells = sum(r[cells_key] for r in sel.values())
    total_cap = sum(r[cap_key] for r in sel.values())
    exp_locks = [a for a in sel if exposure.get(a) is True]
    nexp_locks = [a for a in sel if exposure.get(a) is False]
    undet_locks = [a for a in sel if exposure.get(a) is None]

    exp_cap = sum(sel[a][cap_key] for a in exp_locks)
    nexp_cap = sum(sel[a][cap_key] for a in nexp_locks)
    undet_cap = sum(sel[a][cap_key] for a in undet_locks)

    out = {
        "cells": total_cells,
        "locks": len(sel),
        "exposed_locks": len(exp_locks),
        "not_exposed_locks": len(nexp_locks),
        "undetermined_locks": len(undet_locks),
        "non_20_byte_args_locks": sum(1 for a in sel if len(a) != 42),
        "capacity_ckb": total_cap / SHANNONS,
        "exposed_capacity_ckb": exp_cap / SHANNONS,
        "not_exposed_capacity_ckb": nexp_cap / SHANNONS,
        "undetermined_capacity_ckb": undet_cap / SHANNONS,
        "exposed_share": (exp_cap / total_cap) if total_cap else None,
        "exposed_lock_share": (len(exp_locks) / len(sel)) if sel else None,
    }
    if include_top20 and total_cap:
        top20 = sorted(sel.items(), key=lambda x: -x[1][cap_key])[:20]
        out["top20_locks_share"] = sum(r[cap_key] for _, r in top20) / total_cap
        out["top20_exposed"] = sum(1 for a, _ in top20 if exposure.get(a) is True)
    return out


def build_balance_tiers(locks_dict, exposure):
    rows = []
    for lo, hi, label in BALANCE_TIERS:
        lo_s = lo * SHANNONS
        hi_s = hi * SHANNONS if hi is not None else None
        sel = [
            (a, r)
            for a, r in locks_dict.items()
            if r["total_cap"] >= lo_s and (hi_s is None or r["total_cap"] < hi_s)
        ]
        tot_cap = sum(r["total_cap"] for _, r in sel)
        exp_cap = sum(r["total_cap"] for a, r in sel if exposure.get(a) is True)
        undet_cap = sum(r["total_cap"] for a, r in sel if exposure.get(a) is None)
        rows.append(
            {
                "lock_balance_tier_ckb": label,
                "cells": sum(r["total_cells"] for _, r in sel),
                "locks": len(sel),
                "exposed_locks": sum(1 for a, _ in sel if exposure.get(a) is True),
                "not_exposed_locks": sum(1 for a, _ in sel if exposure.get(a) is False),
                "undetermined_locks": sum(1 for a, _ in sel if exposure.get(a) is None),
                "capacity_ckb": tot_cap / SHANNONS,
                "exposed_capacity_ckb": exp_cap / SHANNONS,
                "undetermined_capacity_ckb": undet_cap / SHANNONS,
                "exposed_share": (exp_cap / tot_cap) if tot_cap else 0.0,
            }
        )
    return rows


def build_stratum_a_bands(locks_dict, exposure):
    sel_a = {a: r for a, r in locks_dict.items() if r["large_cells"] > 0}
    rows = []
    for lo, hi in STRATUM_A_BANDS:
        lo_s = lo * SHANNONS
        hi_s = hi * SHANNONS if hi is not None else None
        sel = [
            (a, r)
            for a, r in sel_a.items()
            if r["large_cap"] >= lo_s and (hi_s is None or r["large_cap"] < hi_s)
        ]
        rows.append(
            {
                "lock_balance_band_ckb": f"{lo:,}-{hi:,}" if hi else f">={lo:,}",
                "locks": len(sel),
                "exposed_locks": sum(1 for a, _ in sel if exposure.get(a) is True),
                "undetermined_locks": sum(1 for a, _ in sel if exposure.get(a) is None),
                "capacity_ckb": sum(r["large_cap"] for _, r in sel) / SHANNONS,
                "exposed_capacity_ckb": sum(r["large_cap"] for a, r in sel if exposure.get(a) is True) / SHANNONS,
            }
        )
    return rows


def compare_with_preview(total_summary, stratum_b_summary, preview_path):
    if not os.path.exists(preview_path):
        return None
    with open(preview_path, encoding="utf-8") as f:
        prev = json.load(f)
    est = prev["estimate"]
    ci = est["bootstrap"]["total_share_95"]
    bounds = est["assumption_free_bounds_share"]
    full_share = total_summary["exposed_share"]
    if full_share is None:
        return None
    return {
        "preview_run_utc": prev.get("run_utc"),
        "preview_tip_range": [prev["tip_at_start"]["number"], prev["tip_at_end"]["number"]],
        "preview_estimate_exposed_share": est["estimate_exposed_share"],
        "preview_estimate_exposed_ckb": est["estimate_exposed_ckb"],
        "preview_bootstrap_95": ci,
        "preview_assumption_free_bounds": bounds,
        "preview_stratum_b_sample_exposed_share": est["stratum_b_sample_exposed_share"],
        "full_count_exposed_share": full_share,
        "full_count_exposed_ckb": total_summary["exposed_capacity_ckb"],
        "full_count_stratum_b_exposed_share": stratum_b_summary["exposed_share"],
        "delta_share_vs_preview_estimate": full_share - est["estimate_exposed_share"],
        "within_preview_bootstrap_95": ci[0] <= full_share <= ci[1],
        "within_preview_assumption_free_bounds": bounds[0] <= full_share <= bounds[1],
    }


def resolve_run_id(cache_dir, run_id_arg, fresh, is_partial):
    runs_dir = os.path.join(cache_dir, "runs")
    os.makedirs(runs_dir, exist_ok=True)
    marker = os.path.join(runs_dir, "latest_incomplete.txt")
    if run_id_arg:
        return run_id_arg
    if not fresh and not is_partial and os.path.exists(marker):
        with open(marker, encoding="utf-8") as f:
            prev_id = f.read().strip()
        if prev_id and os.path.isdir(os.path.join(runs_dir, prev_id)):
            print(f"Resuming incomplete run: {prev_id} (use --fresh to start a new run)", flush=True)
            return prev_id
    prefix = "test_" if is_partial else "full_"
    return prefix + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def main():
    ap = argparse.ArgumentParser(description="CKB Quantum Exposure Index: full Level-1 exposure count (no sampling)")
    ap.add_argument("--run-id", default=None, help="Run ID under cache/runs/<run_id> (resumes if exists)")
    ap.add_argument("--fresh", action="store_true", help="Force a brand-new run with a fresh exposure cache")
    ap.add_argument("--prefixes", default=None, help="Optional subset for testing, e.g. 'exact0x,0x00,0x01' or '0x00-0x03'")
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Parallel RPC workers (default: 4)")
    ap.add_argument("--out-dir", default="data", help="Output directory for aggregate files (default: data)")
    ap.add_argument("--cache-dir", default="cache", help="Private cache directory (default: cache)")
    ap.add_argument("--preview-json", default="data/preview_20261217/level1.json", help="17 Dec preview level1.json for comparison")
    args = ap.parse_args()

    is_partial = args.prefixes is not None
    if is_partial and os.path.abspath(args.out_dir) == os.path.abspath("data"):
        sys.exit("Refusing to write a --prefixes partial test run into data/. Pass --out-dir (e.g. cache/test_out).")

    prefixes = parse_prefixes(args.prefixes) if is_partial else all_full_prefixes()
    run_id = resolve_run_id(args.cache_dir, args.run_id, args.fresh, is_partial)
    run_dir = os.path.join(args.cache_dir, "runs", run_id)
    os.makedirs(run_dir, exist_ok=True)
    os.makedirs(args.out_dir, exist_ok=True)

    marker = os.path.join(args.cache_dir, "runs", "latest_incomplete.txt")
    if not is_partial:
        with open(marker, "w", encoding="utf-8") as f:
            f.write(run_id + "\n")

    meta_path = os.path.join(run_dir, "meta.json")
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
    else:
        meta = {
            "run_id": run_id,
            "mode": "partial_test" if is_partial else "full_count",
            "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "rpc": RPC_URL,
            "tip_at_start": tip(),
            "prefixes_requested": len(prefixes),
        }
        write_json(meta_path, meta)

    print(f"level1 ({meta['mode']}): run_id={run_id}, tip_at_start={meta['tip_at_start']['number']}", flush=True)

    locks_dict, enum_h_lo, enum_h_hi, did_enum_work = enumerate_prefixes(prefixes, run_dir, args.workers)
    if did_enum_work or "tip_at_enumeration_end" not in meta:
        tip_after_enum = tip()
        meta["tip_at_enumeration_end"] = tip_after_enum
        write_json(meta_path, meta)
    else:
        tip_after_enum = meta["tip_at_enumeration_end"]

    all_lock_args = list(locks_dict.keys())
    exposure = check_exposure_all(all_lock_args, run_dir, args.workers)
    tip_at_end = tip()

    # Summaries
    total_summary = summarize_class(locks_dict, exposure, "total_cap", "total_cells", include_top20=True)
    stratum_a_summary = summarize_class(locks_dict, exposure, "large_cap", "large_cells", include_top20=True)
    stratum_b_summary = summarize_class(locks_dict, exposure, "small_cap", "small_cells", include_top20=False)
    dao_summary = summarize_class(locks_dict, exposure, "dao_cap", "dao_cells", include_top20=False)

    # DAO phase exposure breakdown (deposit vs withdrawing) for default lock
    dao_dep_tot = sum(r["dao_deposit_cap"] for r in locks_dict.values())
    dao_dep_exp = sum(r["dao_deposit_cap"] for a, r in locks_dict.items() if exposure.get(a) is True)
    dao_wd_tot = sum(r["dao_withdrawing_cap"] for r in locks_dict.values())
    dao_wd_exp = sum(r["dao_withdrawing_cap"] for a, r in locks_dict.items() if exposure.get(a) is True)
    dao_summary["deposit_capacity_ckb"] = dao_dep_tot / SHANNONS
    dao_summary["deposit_exposed_capacity_ckb"] = dao_dep_exp / SHANNONS
    dao_summary["deposit_exposed_share"] = (dao_dep_exp / dao_dep_tot) if dao_dep_tot else None
    dao_summary["withdrawing_capacity_ckb"] = dao_wd_tot / SHANNONS
    dao_summary["withdrawing_exposed_capacity_ckb"] = dao_wd_exp / SHANNONS
    dao_summary["withdrawing_exposed_share"] = (dao_wd_exp / dao_wd_tot) if dao_wd_tot else None
    dao_summary["note"] = (
        "Full count of default-lock locks holding Nervos DAO cells, no sampling. "
        "A deposit can be funded by someone else's inputs, so a lock can hold DAO cells without ever having spent; "
        "'exposed' means the same lock has consumed some cell at some point."
    )

    # Reconcile with census.json if present
    census_path = os.path.join(args.out_dir, "census.json")
    reconciliation = None
    if not is_partial and os.path.exists(census_path):
        with open(census_path, encoding="utf-8") as f:
            census = json.load(f)
        c_tot = census["secp256k1_blake160_total_ckb"]
        e_tot = total_summary["capacity_ckb"]
        reconciliation = {
            "census_total_ckb": c_tot,
            "census_heights": census.get("secp256k1_blake160_indexer_heights"),
            "enumerated_total_ckb": e_tot,
            "enumeration_heights": [enum_h_lo, enum_h_hi],
            "diff_ckb": e_tot - c_tot,
            "diff_share": (e_tot - c_tot) / c_tot if c_tot else None,
            "note": "Small differences are expected because live UTXOs change across block heights during a multi-minute scan.",
        }

    # Write aggregate CSVs
    tier_rows = build_balance_tiers(locks_dict, exposure)
    tier_csv = os.path.join(args.out_dir, "balance_tiers.csv")
    with open(tier_csv + ".tmp", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(tier_rows[0]))
        w.writeheader()
        w.writerows(tier_rows)
    os.replace(tier_csv + ".tmp", tier_csv)

    band_rows = build_stratum_a_bands(locks_dict, exposure)
    band_csv = os.path.join(args.out_dir, "stratum_a_bands.csv")
    with open(band_csv + ".tmp", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(band_rows[0]))
        w.writeheader()
        w.writerows(band_rows)
    os.replace(band_csv + ".tmp", band_csv)

    out = {
        "mode": meta["mode"],
        "run_id": run_id,
        "run_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "started_utc": meta["started_utc"],
        "rpc": RPC_URL,
        "tip_at_start": meta["tip_at_start"],
        "tip_at_enumeration_end": tip_after_enum,
        "enumeration_prefix_heights": [enum_h_lo, enum_h_hi],
        "tip_at_end": tip_at_end,
        "threshold_ckb": THRESHOLD // SHANNONS,
        "prefixes_enumerated": len(prefixes),
        "total_default_lock": total_summary,
        "stratum_a_large_cells": stratum_a_summary,
        "stratum_b_small_cells": stratum_b_summary,
        "nervos_dao_default_lock": dao_summary,
        "reconciliation_with_census": reconciliation,
        "comparison_with_preview_20261217": None if is_partial else compare_with_preview(
            total_summary, stratum_b_summary, args.preview_json
        ),
    }

    write_json(os.path.join(args.out_dir, "level1.json"), out)

    meta["completed_utc"] = out["run_utc"]
    meta["tip_at_end"] = tip_at_end
    write_json(meta_path, meta)

    if not is_partial:
        if os.path.exists(marker):
            os.remove(marker)
        write_json(
            os.path.join(args.cache_dir, "latest_run.json"),
            {
                "run_id": run_id,
                "run_dir": os.path.abspath(run_dir),
                "completed_utc": out["run_utc"],
                "tip_at_start": meta["tip_at_start"],
                "tip_at_end": tip_at_end,
            },
        )

    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
