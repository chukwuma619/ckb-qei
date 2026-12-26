"""Per-class validation of Level-1 classifications against raw transactions and the CKB Explorer API.

Implements Section 5 of the methodology:
1. Raw-transaction check of 'exposed' locks (rebuild sighash-all message, recover secp256k1 pubkey,
   confirm blake160(pubkey) == lock args).
2. Independent check of 'not exposed' locks via CKB Explorer API (separate database), resolving
   truncated input lists from raw transactions.
3. Explorer vs RPC indexer transaction-count comparison for every sampled address, resolving
   disagreements from raw transactions and reporting them by category.
4. Cross-run monotonicity check when an earlier run's exposure cache is available (exposed -> not_exposed
   is a bug by definition and is resolved from raw transactions).
5. Per-class sampling: at least N (default 100) locks per class (large_cells, small_cells, dao) and
   per label (exposed, not_exposed) -> 600 checks total, with exact Clopper-Pearson 95% CIs and
   rule-of-three upper bounds when errors == 0. Undetermined locks are reported separately.

Writes aggregate-only counts to data/validation.json. Per-lock sample lists and diagnostics stay in
cache/ (gitignored, never published; can be shared privately with the committee on request)."""
import argparse
import collections
import concurrent.futures as cf
import datetime
import json
import os
import random
import socket
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qei.common import (
    RPC_URL,
    SECP256K1_BLAKE160,
    _tx_pos,
    binomial_ci_95,
    blake160,
    ckb_hash,
    explorer_get,
    full_address,
    rpc,
    rpc_tx_hashes,
    script,
    search_key,
    tip,
    write_json,
)

DEFAULT_N = int(os.environ.get("QEI_VALIDATE_N", "100"))
DEFAULT_SEED = int(os.environ.get("QEI_VALIDATE_SEED", "20261217"))
DEFAULT_WORKERS = int(os.environ.get("QEI_VALIDATE_WORKERS", "3"))
EXPLORER_DELAY = float(os.environ.get("QEI_EXPLORER_DELAY", "0.15"))
REQ_TIMEOUT = float(os.environ.get("QEI_VALIDATE_TIMEOUT", "20"))
REQ_TRIES = int(os.environ.get("QEI_VALIDATE_TRIES", "3"))

CLASSES = ("large_cells", "small_cells", "dao")
LABELS = ("exposed", "not_exposed")

_tx_cache = {}
_tx_lock = threading.Lock()


def get_tx(tx_hash):
    with _tx_lock:
        if tx_hash in _tx_cache:
            return _tx_cache[tx_hash]
    res = rpc("get_transaction", [tx_hash], timeout=REQ_TIMEOUT, tries=REQ_TRIES)
    tx = res["transaction"] if res else None
    with _tx_lock:
        if len(_tx_cache) > 5000:
            _tx_cache.clear()
        _tx_cache[tx_hash] = tx
    return tx


def zero_lock(w):
    """WitnessArgs (molecule table) with the lock field's bytes zeroed.
    Raises ValueError on malformed or truncated Molecule bytes."""
    if len(w) < 16:
        raise ValueError(f"WitnessArgs too short ({len(w)} bytes)")
    b = bytearray(w)
    _total_size, off0, off1, _off2 = struct.unpack_from("<IIII", b, 0)
    if not (16 <= off0 <= off1 <= len(b)):
        raise ValueError(f"Invalid WitnessArgs offsets: off0={off0}, off1={off1}, len={len(b)}")
    if off1 - off0 >= 4:
        n = struct.unpack_from("<I", b, off0)[0]
        if off0 + 4 + n > off1:
            raise ValueError(f"Invalid WitnessArgs lock length: n={n}, off0={off0}, off1={off1}")
        sig = bytes(b[off0 + 4 : off0 + 4 + n])
        b[off0 + 4 : off0 + 4 + n] = bytes(n)
        return bytes(b), sig
    return bytes(b), b""


def tx_spends_lock(tx_hash, lock):
    """Check from raw transaction whether tx_hash consumes any input with the exact lock."""
    tx = get_tx(tx_hash)
    if not tx:
        return None
    if len(tx["inputs"]) > 1000:
        return None
    for inp in tx["inputs"]:
        po = inp["previous_output"]
        if int(po["tx_hash"], 16) == 0:
            continue
        prev_tx = get_tx(po["tx_hash"])
        if not prev_tx:
            return None
        if prev_tx["outputs"][int(po["index"], 16)]["lock"] == lock:
            return True
    return False


def check_exposed(args_hex, max_pages=40, page_size=1000, max_large_tx_skips=10):
    """Verify an 'exposed' lock by recovering the secp256k1 public key from a raw spending tx.
    Pages both desc and asc like lock_has_spent, and tries alternative spending transactions if
    the first one has > 300 inputs."""
    import coincurve

    lock = script(SECP256K1_BLAKE160, args_hex)
    sk = search_key(lock, "lock", "exact")
    cur = {"desc": None, "asc": None}
    asc_high = None
    desc_low = None
    seen_txs = set()
    skipped_large = 0
    exhausted_or_met = False

    for _ in range(max_pages):
        for order in ("desc", "asc"):
            p = [sk, order, hex(page_size)] + ([cur[order]] if cur[order] else [])
            r = rpc("get_transactions", p, timeout=REQ_TIMEOUT, tries=REQ_TRIES)
            objs = r["objects"]
            for o in objs:
                if o.get("io_type") != "input":
                    continue
                txh = o["tx_hash"]
                if txh in seen_txs:
                    continue
                seen_txs.add(txh)
                tx = get_tx(txh)
                if not tx:
                    return "error_tx_not_found"
                if len(tx["inputs"]) > 300:
                    skipped_large += 1
                    if skipped_large >= max_large_tx_skips:
                        return "skipped_large_tx"
                    continue
                group = []
                for i, inp in enumerate(tx["inputs"]):
                    po = inp["previous_output"]
                    if int(po["tx_hash"], 16) == 0:
                        continue
                    prev_tx = get_tx(po["tx_hash"])
                    if not prev_tx:
                        return "error_tx_not_found"
                    prev = prev_tx["outputs"][int(po["index"], 16)]["lock"]
                    if prev == lock:
                        group.append(i)
                if int(o["io_index"], 16) not in group:
                    return "fail_group"
                wit = [bytes.fromhex(w[2:]) for w in tx["witnesses"]]
                if not group or group[0] >= len(wit):
                    return "fail_missing_witness"
                try:
                    first, sig = zero_lock(wit[group[0]])
                except ValueError:
                    return "fail_malformed_witness"
                if len(sig) != 65:
                    return "fail_sig_len"
                m = bytes.fromhex(txh[2:]) + struct.pack("<Q", len(first)) + first
                for i in group[1:]:
                    if i < len(wit):
                        m += struct.pack("<Q", len(wit[i])) + wit[i]
                for i in range(len(tx["inputs"]), len(wit)):
                    m += struct.pack("<Q", len(wit[i])) + wit[i]
                msg = ckb_hash(m)
                pub = coincurve.PublicKey.from_signature_and_message(sig, msg, hasher=None).format(compressed=True)
                return "pass" if "0x" + blake160(pub).hex() == args_hex else "fail_pubkey_mismatch"

            last_cur = r.get("last_cursor")
            if len(objs) < page_size or not last_cur or last_cur == "0x":
                exhausted_or_met = True
                break
            pos = _tx_pos(objs[-1])
            if pos is not None:
                if order == "asc":
                    asc_high = pos
                else:
                    desc_low = pos
                if asc_high is not None and desc_low is not None and asc_high >= desc_low:
                    exhausted_or_met = True
                    break
            cur[order] = last_cur
        if exhausted_or_met:
            break

    if skipped_large > 0:
        return "skipped_large_tx"
    return "fail_no_input_found" if exhausted_or_met else "inconclusive_no_input_in_window"


def explorer_tx_spends_addr(tx_hash, addr, expected_inputs_count=0):
    """Check whether tx_hash spends addr using Explorer's /api/v1/transactions/{hash} endpoint,
    which returns full display_inputs independently of the RPC indexer."""
    try:
        time.sleep(EXPLORER_DELAY)
        d = explorer_get(f"/api/v1/transactions/{tx_hash}", timeout=max(REQ_TIMEOUT, 45), tries=max(REQ_TRIES, 5))
    except Exception:
        return None
    a = d.get("data", {}).get("attributes", {})
    di = a.get("display_inputs", [])
    min_expected = max(expected_inputs_count, int(a.get("display_inputs_count", 0)))
    if min_expected and len(di) < min_expected:
        return None
    return any(i.get("address_hash") == addr for i in di)


def _explorer_block_number(a):
    blk_raw = a.get("block_number")
    if blk_raw is None:
        return None
    try:
        return int(blk_raw, 16) if isinstance(blk_raw, str) and blk_raw.startswith("0x") else int(blk_raw)
    except (ValueError, TypeError):
        return None


def check_not_exposed_and_explorer_txs(args_hex, snapshot_tip_block=None):
    """Verify a 'not exposed' lock via CKB Explorer API, returning (classification_outcome, explorer_total, explorer_tx_hashes).
    When Explorer's address_transactions listing truncates display_inputs, resolves full inputs via
    Explorer's /api/v1/transactions/{hash} endpoint (falling back to raw RPC if needed).
    When Explorer reports 501..1000 transactions (exceeding its 500-row single-direction page cap),
    paginates from both time.desc and time.asc to enumerate all unique transactions.
    When snapshot_tip_block is given, transactions committed after that block are excluded from the
    spend-failure check (to avoid false failures from spends occurring after level1.py finished) while
    still being included in exp_hashes for tx-count comparison."""
    lock = script(SECP256K1_BLAKE160, args_hex)
    addr = full_address(lock)
    exp_total = None
    exp_txs = {}
    directions = ("time.desc",)
    for direction in directions:
        page = 1
        while True:
            time.sleep(EXPLORER_DELAY)
            d = explorer_get(
                f"/api/v1/address_transactions/{addr}?page={page}&page_size=100&sort={direction}",
                timeout=REQ_TIMEOUT,
                tries=REQ_TRIES,
            )
            meta = d.get("meta", {})
            if exp_total is None:
                exp_total = int(meta.get("total", 0))
                if exp_total > 1000:
                    return "inconclusive_too_many_txs", exp_total, None
            for t in d.get("data", []):
                a = t["attributes"]
                exp_txs[a["transaction_hash"]] = a
            total_pages = int(meta.get("total_pages", 1))
            if page >= total_pages or page >= 50:
                break
            page += 1

    # Explorer caps address_transactions pagination at 500 rows per direction (5 pages x 100).
    # For 501..1000 txs, also paginate time.asc so both ends overlap and cover the full set.
    if exp_total is not None and 500 < exp_total <= 1000 and len(exp_txs) < exp_total:
        desc_hashes = set(exp_txs.keys())
        asc_hashes = set()
        page = 1
        while True:
            time.sleep(EXPLORER_DELAY)
            d = explorer_get(
                f"/api/v1/address_transactions/{addr}?page={page}&page_size=100&sort=time.asc",
                timeout=REQ_TIMEOUT,
                tries=REQ_TRIES,
            )
            meta = d.get("meta", {})
            for t in d.get("data", []):
                a = t["attributes"]
                txh = a["transaction_hash"]
                asc_hashes.add(txh)
                exp_txs[txh] = a
            total_pages = int(meta.get("total_pages", 1))
            if page >= total_pages or page >= 5:
                break
            page += 1
        if len(exp_txs) < exp_total and not (desc_hashes & asc_hashes):
            return "inconclusive_too_many_txs", exp_total, None

    exp_hashes = set(exp_txs.keys())

    def in_snapshot(a):
        if snapshot_tip_block is None:
            return True
        blk = _explorer_block_number(a)
        return blk is None or blk <= snapshot_tip_block

    need_full = []
    n_in_snapshot = 0
    for txh, a in exp_txs.items():
        if not in_snapshot(a):
            continue
        n_in_snapshot += 1
        di = a.get("display_inputs", [])
        if any(i.get("address_hash") == addr for i in di):
            return "fail_spend_found", exp_total, None
        dic = int(a.get("display_inputs_count", 0))
        if dic > len(di):
            need_full.append((txh, dic))

    if need_full:
        def _resolve_one(item):
            txh, dic = item
            spent = explorer_tx_spends_addr(txh, addr, expected_inputs_count=dic)
            if spent is None:
                spent = tx_spends_lock(txh, lock)
            return spent

        if len(need_full) <= 4:
            results = [_resolve_one(item) for item in need_full]
        else:
            with cf.ThreadPoolExecutor(max_workers=2) as ex:
                results = list(ex.map(_resolve_one, need_full))
        if any(spent for spent in results):
            return "fail_spend_found", exp_total, None
        if any(spent is None for spent in results):
            return "inconclusive_truncated_inputs", exp_total, exp_hashes

    outcome = "pass" if n_in_snapshot > 0 else "inconclusive_no_txs_in_explorer"
    return outcome, exp_total, exp_hashes


def compare_tx_counts(args_hex, label, exp_total=None, exp_hashes=None):
    """Compare CKB Explorer transaction count with RPC indexer unique transaction count.
    Resolve any difference from raw transactions and report by category."""
    lock = script(SECP256K1_BLAKE160, args_hex)
    addr = full_address(lock)

    try:
        rpc_hashes, rpc_truncated = rpc_tx_hashes(lock, max_pages=200, page_size=1000, timeout=REQ_TIMEOUT, tries=REQ_TRIES)
    except Exception as e:
        return "error_rpc_" + type(e).__name__

    if exp_total is None:
        try:
            time.sleep(EXPLORER_DELAY)
            d = explorer_get(f"/api/v1/address_transactions/{addr}?page=1&page_size=1", timeout=REQ_TIMEOUT, tries=REQ_TRIES)
            exp_total = int(d.get("meta", {}).get("total", 0))
        except Exception as e:
            return "error_explorer_" + type(e).__name__

    if rpc_truncated:
        return "rpc_capped_high_tx_address"

    rpc_count = len(rpc_hashes)
    if exp_total == rpc_count:
        return "exact_match"

    if exp_hashes is None and exp_total <= 1000:
        exp_hashes = set()
        try:
            directions = ("time.desc", "time.asc") if exp_total > 500 else ("time.desc",)
            for direction in directions:
                page = 1
                while True:
                    time.sleep(EXPLORER_DELAY)
                    d = explorer_get(
                        f"/api/v1/address_transactions/{addr}?page={page}&page_size=100&sort={direction}",
                        timeout=REQ_TIMEOUT,
                        tries=REQ_TRIES,
                    )
                    for t in d.get("data", []):
                        exp_hashes.add(t["attributes"]["transaction_hash"])
                    if page >= int(d.get("meta", {}).get("total_pages", 1)) or page >= 5:
                        break
                    page += 1
        except Exception:
            exp_hashes = None

    if exp_hashes is None:
        return "diff_count_high_tx_unenumerated"

    only_rpc = rpc_hashes - exp_hashes
    only_exp = exp_hashes - rpc_hashes
    diff_txs = only_rpc | only_exp
    if not diff_txs:
        return "exact_tx_set_explorer_meta_diff"

    spend_in_diff = False
    unresolved = len(diff_txs) > 50
    for txh in list(diff_txs)[:50]:
        spent = explorer_tx_spends_addr(txh, addr)
        if spent is None:
            spent = tx_spends_lock(txh, lock)
        if spent is None:
            unresolved = True
        elif spent:
            spend_in_diff = True

    if label == "not_exposed" and spend_in_diff:
        return "diff_resolved_raw_spend_found"
    if unresolved:
        return "diff_partially_unresolved_raw"
    if only_rpc and not only_exp:
        return "diff_resolved_raw_rpc_ahead_no_impact"
    if only_exp and not only_rpc:
        return "diff_resolved_raw_explorer_extra_no_impact"
    return "diff_resolved_raw_both_sides_no_impact"


def check_cross_run_consistency(prev_exp_path, curr_exposure):
    """Verify monotonicity across runs: a lock exposed in an earlier run must never become
    not_exposed in a later run. Resolves any regression via raw-transaction signature recovery."""
    if not prev_exp_path or not os.path.exists(prev_exp_path):
        return None
    with open(prev_exp_path, encoding="utf-8") as f:
        prev = json.load(f)
    overlap = set(prev.keys()) & set(curr_exposure.keys())
    counts = {
        "previous_exposure_file": os.path.basename(os.path.dirname(prev_exp_path)) + "/" + os.path.basename(prev_exp_path),
        "overlapping_locks": len(overlap),
        "stays_exposed": 0,
        "stays_not_exposed": 0,
        "newly_exposed": 0,
        "regression_exposed_to_not_exposed": 0,
        "undetermined_involved": 0,
        "regression_raw_tx_resolution": {},
    }
    regressions = []
    for a in sorted(overlap):
        p_val, c_val = prev[a], curr_exposure[a]
        if p_val is None or c_val is None:
            counts["undetermined_involved"] += 1
        elif p_val is True and c_val is True:
            counts["stays_exposed"] += 1
        elif p_val is False and c_val is False:
            counts["stays_not_exposed"] += 1
        elif p_val is False and c_val is True:
            counts["newly_exposed"] += 1
        elif p_val is True and c_val is False:
            counts["regression_exposed_to_not_exposed"] += 1
            regressions.append(a)

    for a in regressions:
        try:
            res = check_exposed(a)
        except Exception as e:
            res = "error_" + type(e).__name__
        counts["regression_raw_tx_resolution"][res] = counts["regression_raw_tx_resolution"].get(res, 0) + 1
    return counts


def find_previous_run_exposure(cache_dir, current_run_dir):
    runs_dir = os.path.join(cache_dir, "runs")
    if not os.path.isdir(runs_dir):
        return None
    curr_meta_p = os.path.join(current_run_dir, "meta.json")
    curr_cutoff = None
    if os.path.exists(curr_meta_p):
        with open(curr_meta_p, encoding="utf-8") as f:
            curr_meta = json.load(f)
        curr_cutoff = curr_meta.get("completed_utc") or curr_meta.get("started_utc")

    candidates = []
    for name in os.listdir(runs_dir):
        d = os.path.join(runs_dir, name)
        if os.path.abspath(d) == os.path.abspath(current_run_dir):
            continue
        if name.startswith("test_"):
            continue
        exp_p = os.path.join(d, "exposure.json")
        meta_p = os.path.join(d, "meta.json")
        if not (os.path.exists(exp_p) and os.path.exists(meta_p)):
            continue
        with open(meta_p, encoding="utf-8") as f:
            meta = json.load(f)
        completed = meta.get("completed_utc")
        if not completed:
            continue
        if curr_cutoff and completed > curr_cutoff:
            continue
        candidates.append((completed, name, exp_p))
    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], x[1]))
    return candidates[-1][2]


def classify_populations(locks_dict, exposure):
    """Build per-class populations: large_cells, small_cells, dao."""
    class_keys = {
        "large_cells": "large_cells",
        "small_cells": "small_cells",
        "dao": "dao_cells",
    }
    pops = {}
    for cls, cell_key in class_keys.items():
        members = [a for a, r in locks_dict.items() if r.get(cell_key, 0) > 0]
        pops[cls] = {
            "exposed": sorted(a for a in members if exposure.get(a) is True),
            "not_exposed": sorted(a for a in members if exposure.get(a) is False),
            "undetermined": sorted(a for a in members if exposure.get(a) is None),
        }
    return pops


def summarize_stratum_outcomes(outcomes_dict):
    passed = outcomes_dict.get("pass", 0)
    failed = sum(v for k, v in outcomes_dict.items() if k.startswith("fail_"))
    inconclusive = sum(
        v for k, v in outcomes_dict.items()
        if k.startswith("inconclusive_") or k.startswith("skipped_") or k.startswith("error_")
    )
    conclusive_n = passed + failed
    ci = binomial_ci_95(failed, conclusive_n)
    return {
        "checked_total": passed + failed + inconclusive,
        "conclusive_n": conclusive_n,
        "passed": passed,
        "failed": failed,
        "inconclusive_or_skipped": inconclusive,
        "outcomes": dict(sorted(outcomes_dict.items())),
        "error_interval": ci,
    }


def validate_one_job(job, snapshot_tip_block=None):
    key, label, a = job
    try:
        if label == "exposed":
            cls_res = check_exposed(a)
            tx_cmp = compare_tx_counts(a, label)
        else:
            cls_res, exp_total, exp_hashes = check_not_exposed_and_explorer_txs(a, snapshot_tip_block=snapshot_tip_block)
            tx_cmp = compare_tx_counts(a, label, exp_total=exp_total, exp_hashes=exp_hashes)
    except Exception as e:
        cls_res = "error_" + type(e).__name__
        tx_cmp = "error_" + type(e).__name__
    return key, {"label": label, "classification": cls_res, "tx_count_comparison": tx_cmp}


def main():
    socket.setdefaulttimeout(REQ_TIMEOUT + 5)

    ap = argparse.ArgumentParser(description="CKB Quantum Exposure Index: per-class Level-1 validation")
    ap.add_argument("--run-dir", default=None, help="Run directory containing locks.json and exposure.json (default: cache/latest_run.json)")
    ap.add_argument("--prev-exposure", default=None, help="Optional earlier exposure.json for cross-run monotonicity check")
    ap.add_argument("--n", type=int, default=DEFAULT_N, help="Sample size per class and label (default: 100 -> 600 checks)")
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED, help="RNG seed (default: 20261217)")
    ap.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Parallel workers (default: 3)")
    ap.add_argument("--out-dir", default="data", help="Output directory for aggregate validation.json (default: data)")
    ap.add_argument("--cache-dir", default="cache", help="Private cache directory (default: cache)")
    args = ap.parse_args()

    if args.run_dir:
        run_dir = args.run_dir
    else:
        latest_p = os.path.join(args.cache_dir, "latest_run.json")
        if not os.path.exists(latest_p):
            sys.exit("No cache/latest_run.json found. Run scripts/level1.py first or pass --run-dir.")
        with open(latest_p, encoding="utf-8") as f:
            run_dir = json.load(f)["run_dir"]

    locks_path = os.path.join(run_dir, "locks.json")
    exp_path = os.path.join(run_dir, "exposure.json")
    if not (os.path.exists(locks_path) and os.path.exists(exp_path)):
        sys.exit(f"Missing locks.json or exposure.json in {run_dir}")

    with open(locks_path, encoding="utf-8") as f:
        locks_dict = json.load(f)
    with open(exp_path, encoding="utf-8") as f:
        exposure = json.load(f)
    snapshot_tip_block = None
    meta_path = os.path.join(run_dir, "meta.json")
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as f:
            run_meta = json.load(f)
        tip_end_obj = run_meta.get("tip_at_end")
        if isinstance(tip_end_obj, dict) and "number" in tip_end_obj:
            snapshot_tip_block = tip_end_obj["number"]
    pops = classify_populations(locks_dict, exposure)

    start_tip = tip()
    rng = random.Random(args.seed)

    # Deterministic seeded sample per class and label
    samples = {}
    for cls in CLASSES:
        samples[cls] = {}
        for label in LABELS:
            pop = pops[cls][label]
            k = min(args.n, len(pop))
            samples[cls][label] = rng.sample(pop, k) if k > 0 else []

    # Load resumable private checkpoint for this run/seed/n
    priv_path = os.path.join(run_dir, f"validation_private_seed{args.seed}_n{args.n}.json")
    if os.path.exists(priv_path):
        with open(priv_path, encoding="utf-8") as f:
            priv = json.load(f)
        results_by_lock = priv.get("results_by_lock", {})
    else:
        results_by_lock = {}

    unique_jobs = []
    seen_jobs = set()
    for cls in CLASSES:
        for label in LABELS:
            for a in samples[cls][label]:
                key = f"{label}:{a}"
                if key not in seen_jobs:
                    seen_jobs.add(key)
                    unique_jobs.append((key, label, a))

    todo = [j for j in unique_jobs if j[0] not in results_by_lock]
    already_done = len(unique_jobs) - len(todo)
    print(
        f"validate: seed={args.seed}, n={args.n} per (class, label), workers={args.workers}, "
        f"{len(unique_jobs)} unique lock checks ({already_done} cached, {len(todo)} todo)",
        flush=True,
    )

    def save_priv(done_now, last_msg=""):
        write_json(
            priv_path,
            {
                "seed": args.seed,
                "n_per_stratum": args.n,
                "samples": samples,
                "results_by_lock": results_by_lock,
            },
        )
        elapsed = time.monotonic() - t0
        rate = done_now / elapsed if elapsed > 0 else 0
        eta = (len(todo) - done_now) / rate if rate > 0 else 0
        print(
            f"  validated {already_done + done_now}/{len(unique_jobs)} "
            f"({rate:.2f}/s, eta={eta / 60:.1f}m) {last_msg}",
            flush=True,
        )

    t0 = time.monotonic()
    last_save = t0
    done_now = 0
    since_save = 0

    if todo:
        max_in_flight = max(args.workers * 3, 6)
        it = iter(todo)
        in_flight = {}
        with cf.ThreadPoolExecutor(max_workers=args.workers) as ex:
            def refill():
                while len(in_flight) < max_in_flight:
                    try:
                        job = next(it)
                    except StopIteration:
                        break
                    in_flight[ex.submit(validate_one_job, job, snapshot_tip_block)] = time.monotonic()

            refill()
            while in_flight:
                done_futs, _ = cf.wait(in_flight.keys(), timeout=30.0, return_when=cf.FIRST_COMPLETED)
                now = time.monotonic()
                if not done_futs:
                    oldest = max(now - st for st in in_flight.values())
                    print(
                        f"  waiting: {len(in_flight)} checks in-flight, oldest running {oldest:.0f}s "
                        f"(saved {already_done + done_now - since_save}/{len(unique_jobs)})",
                        flush=True,
                    )
                    if since_save > 0 and now - last_save >= 30.0:
                        save_priv(done_now)
                        last_save = time.monotonic()
                        since_save = 0
                    continue
                last_msg = ""
                for fut in done_futs:
                    in_flight.pop(fut)
                    key, rec = fut.result()
                    results_by_lock[key] = rec
                    done_now += 1
                    since_save += 1
                    last_msg = f"last={rec['label']}:{rec['classification']}/{rec['tx_count_comparison']}"
                refill()
                if since_save >= 10 or (since_save > 0 and time.monotonic() - last_save >= 30.0):
                    save_priv(done_now, last_msg)
                    last_save = time.monotonic()
                    since_save = 0

        if since_save > 0 or not os.path.exists(priv_path):
            save_priv(done_now, "final")

    # Aggregate results per class & label (NO addresses in public output)
    # Overall stats are deduplicated by unique (label, args) key so overlapping classes are not double-counted.
    by_class = {}
    overall_cls = {label: collections.Counter() for label in LABELS}
    overall_tx = collections.Counter()
    seen_overall = set()

    for cls in CLASSES:
        by_class[cls] = {
            "population": {
                "exposed": len(pops[cls]["exposed"]),
                "not_exposed": len(pops[cls]["not_exposed"]),
                "undetermined": len(pops[cls]["undetermined"]),
            },
            "exposed": {},
            "not_exposed": {},
            "tx_count_comparison": {},
        }
        cls_tx_counter = collections.Counter()
        for label in LABELS:
            c_out = collections.Counter()
            for a in samples[cls][label]:
                key = f"{label}:{a}"
                r = results_by_lock[key]
                c_out[r["classification"]] += 1
                cls_tx_counter[r["tx_count_comparison"]] += 1
                if key not in seen_overall:
                    seen_overall.add(key)
                    overall_cls[label][r["classification"]] += 1
                    overall_tx[r["tx_count_comparison"]] += 1
            by_class[cls][label] = summarize_stratum_outcomes(c_out)
        by_class[cls]["tx_count_comparison"] = dict(sorted(cls_tx_counter.items()))

    prev_exp = args.prev_exposure or find_previous_run_exposure(args.cache_dir, run_dir)
    cross_run = check_cross_run_consistency(prev_exp, exposure) if prev_exp else None

    end_tip = tip()
    out = {
        "run_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "rpc": RPC_URL,
        "run_id": os.path.basename(os.path.abspath(run_dir)),
        "seed": args.seed,
        "target_n_per_class_and_label": args.n,
        "total_checks_planned": sum(len(samples[c][l]) for c in CLASSES for l in LABELS),
        "unique_locks_checked": len(unique_jobs),
        "tip_at_start": start_tip,
        "tip_at_end": end_tip,
        "by_class": by_class,
        "overall": {
            "exposed": summarize_stratum_outcomes(overall_cls["exposed"]),
            "not_exposed": summarize_stratum_outcomes(overall_cls["not_exposed"]),
            "tx_count_comparison": dict(sorted(overall_tx.items())),
        },
        "overall_note": "Deduplicated across overlapping classes (each unique lock counted once per label).",
        "undetermined_locks_by_class": {cls: len(pops[cls]["undetermined"]) for cls in CLASSES},
        "cross_run_consistency": cross_run,
    }

    write_json(os.path.join(args.out_dir, "validation.json"), out)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
