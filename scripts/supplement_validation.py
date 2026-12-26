"""Follow-up to scripts/validate.py: reach at least N conclusive checks in every (class, label) group.

Steps (all deterministic):
1. Original checks that were skipped or inconclusive can be resolved from another raw transaction of the
   same lock. Resolutions are recorded privately in cache/runs/<run_id>/validation_resolution_private.json
   (written by the resolution step) and applied here. Original outcomes are kept unchanged.
2. If a group still has fewer than N conclusive checks, supplemental locks are drawn from the same
   population, excluding the group's original sample, with the same seeded RNG continued after the six
   original draws (groups in fixed order: large cells, small cells, Nervos DAO, and within each class exposed then not exposed). Draws are
   checked with exactly the same functions as the original checks, one at a time, until the group reaches
   N conclusive checks.

The original data/validation.json is preserved as cache/runs/<run_id>/validation_public_original.json.
The rewritten data/validation.json keeps the original per-group counts under "original_sample" and reports
final per-group counts (original + resolutions + supplements) under "by_class". Aggregate only."""
import argparse
import collections
import datetime
import json
import os
import random
import shutil
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import validate as v
from qei.common import write_json


def is_conclusive(outcome):
    return outcome == "pass" or outcome.startswith("fail_")


def main():
    socket.setdefaulttimeout(v.REQ_TIMEOUT + 5)

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--run-dir", default=None, help="Run directory (default: cache/latest_run.json)")
    ap.add_argument("--n", type=int, default=v.DEFAULT_N)
    ap.add_argument("--seed", type=int, default=v.DEFAULT_SEED)
    ap.add_argument("--out-dir", default="data")
    ap.add_argument("--cache-dir", default="cache", help="Private cache directory (default: cache)")
    args = ap.parse_args()
    run_dir = args.run_dir
    if not run_dir:
        with open(os.path.join(args.cache_dir, "latest_run.json"), encoding="utf-8") as f:
            run_dir = json.load(f)["run_dir"]

    with open(os.path.join(run_dir, f"validation_private_seed{args.seed}_n{args.n}.json"), encoding="utf-8") as f:
        priv = json.load(f)
    samples, results = priv["samples"], priv["results_by_lock"]
    with open(os.path.join(run_dir, "locks.json"), encoding="utf-8") as f:
        locks_dict = json.load(f)
    with open(os.path.join(run_dir, "exposure.json"), encoding="utf-8") as f:
        exposure = json.load(f)
    snapshot_tip_block = None
    meta_path = os.path.join(run_dir, "meta.json")
    if os.path.exists(meta_path):
        with open(meta_path, encoding="utf-8") as f:
            run_meta = json.load(f)
        tip_end_obj = run_meta.get("tip_at_end")
        if isinstance(tip_end_obj, dict) and "number" in tip_end_obj:
            snapshot_tip_block = tip_end_obj["number"]
    pops = v.classify_populations(locks_dict, exposure)

    # Recreate the original seeded draws and confirm they match the saved sample lists.
    rng = random.Random(args.seed)
    for cls in v.CLASSES:
        for label in v.LABELS:
            pop = pops[cls][label]
            k = min(args.n, len(pop))
            redraw = rng.sample(pop, k) if k > 0 else []
            if redraw != samples[cls][label]:
                sys.exit(f"Saved sample for {cls}/{label} does not match a redraw with seed {args.seed}")

    res_path = os.path.join(run_dir, "validation_resolution_private.json")
    if os.path.exists(res_path):
        with open(res_path, encoding="utf-8") as f:
            resolutions = json.load(f)["results"]
    else:
        resolutions = {}

    orig_pub_path = os.path.join(args.out_dir, "validation.json")
    backup_path = os.path.join(run_dir, "validation_public_original.json")
    with open(orig_pub_path, encoding="utf-8") as f:
        current_public = json.load(f)
    if "follow_up" not in current_public:
        # fresh output from validate.py: this is the original sample
        shutil.copy2(orig_pub_path, backup_path)
    with open(backup_path, encoding="utf-8") as f:
        original_public = json.load(f)

    supp_path = os.path.join(run_dir, f"validation_supplement_private_seed{args.seed}_n{args.n}.json")
    if os.path.exists(supp_path):
        with open(supp_path, encoding="utf-8") as f:
            supp = json.load(f)
    else:
        supp = {"seed": args.seed, "groups": {}}

    final = {}
    follow = {"resolutions": [], "supplements": {}}
    made_new_draws = False
    for cls in v.CLASSES:
        for label in v.LABELS:
            gkey = f"{cls}/{label}"
            entries = []  # (args, original_outcome, final_outcome, tx_cmp, source)
            for a in samples[cls][label]:
                r = results[f"{label}:{a}"]
                o = r["classification"]
                fo = o
                if not is_conclusive(o) and a in resolutions and is_conclusive(resolutions[a].get("resolved_outcome") or ""):
                    fo = resolutions[a]["resolved_outcome"]
                    default_method = (
                        "signature recovery on a smaller alternative spending transaction of the same lock"
                        if label == "exposed"
                        else "alternative raw-transaction check"
                    )
                    follow["resolutions"].append(
                        {
                            "group": gkey,
                            "original_outcome": o,
                            "resolved_outcome": fo,
                            "method": resolutions[a].get("method") or default_method,
                        }
                    )
                entries.append((a, o, fo, r["tx_count_comparison"], "original"))
            conclusive = sum(is_conclusive(e[2]) for e in entries)
            drawn = supp["groups"].setdefault(gkey, [])
            if conclusive < args.n:
                excluded = set(samples[cls][label])
                remaining = [a for a in pops[cls][label] if a not in excluded]
                i = 0
                while conclusive < args.n and remaining:
                    if i < len(drawn):
                        d = drawn[i]
                        # keep the RNG in the same state and confirm the cached draw matches
                        picked = rng.sample(remaining, 1)[0]
                        if picked != d["args"]:
                            sys.exit(f"Saved supplemental draw {i} for {gkey} does not match RNG replay with seed {args.seed}")
                        remaining.remove(d["args"])
                    else:
                        pick = rng.sample(remaining, 1)[0]
                        remaining.remove(pick)
                        _, rec = v.validate_one_job((f"{label}:{pick}", label, pick), snapshot_tip_block=snapshot_tip_block)
                        d = {"args": pick, "classification": rec["classification"], "tx_count_comparison": rec["tx_count_comparison"]}
                        drawn.append(d)
                        made_new_draws = True
                        write_json(supp_path, supp)
                        print(f"  supplement {gkey}: {d['classification']} / {d['tx_count_comparison']}", flush=True)
                    entries.append((d["args"], None, d["classification"], d["tx_count_comparison"], "supplement"))
                    conclusive += is_conclusive(d["classification"])
                    i += 1
            final[(cls, label)] = entries

    # Aggregate (overall is deduplicated by unique (label, args) key across overlapping classes)
    by_class = {}
    overall = {l: collections.Counter() for l in v.LABELS}
    overall_tx = collections.Counter()
    orig_tx = collections.Counter()
    seen_overall = set()
    seen_orig = set()
    for cls in v.CLASSES:
        by_class[cls] = {"population": original_public["by_class"][cls]["population"]}
        txc = collections.Counter()
        for label in v.LABELS:
            entries = final[(cls, label)]
            c = collections.Counter(e[2] for e in entries)
            s = v.summarize_stratum_outcomes(c)
            s["original_checks"] = sum(e[4] == "original" for e in entries)
            s["original_inconclusive_or_skipped"] = sum(e[4] == "original" and not is_conclusive(e[1]) for e in entries)
            s["original_resolved_by_alternative_tx"] = sum(e[4] == "original" and not is_conclusive(e[1]) and is_conclusive(e[2]) for e in entries)
            s["supplemental_checks"] = sum(e[4] == "supplement" for e in entries)
            s["supplemental_conclusive"] = sum(e[4] == "supplement" and is_conclusive(e[2]) for e in entries)
            by_class[cls][label] = s
            for e in entries:
                txc[e[3]] += 1
                key = (label, e[0])
                if key not in seen_overall:
                    seen_overall.add(key)
                    overall[label][e[2]] += 1
                    overall_tx[e[3]] += 1
                if e[4] == "original" and key not in seen_orig:
                    seen_orig.add(key)
                    orig_tx[e[3]] += 1
        by_class[cls]["tx_count_comparison"] = dict(sorted(txc.items()))

    for cls in v.CLASSES:
        for label in v.LABELS:
            gkey = f"{cls}/{label}"
            ds = supp["groups"].get(gkey, [])
            if ds:
                follow["supplements"][gkey] = {"drawn": len(ds), "outcomes": dict(sorted(collections.Counter(d["classification"] for d in ds).items()))}

    follow_up_tip = v.tip() if made_new_draws else original_public["tip_at_end"]
    out = dict(original_public)
    out["by_class"] = by_class
    out["overall"] = {
        "exposed": v.summarize_stratum_outcomes(overall["exposed"]),
        "not_exposed": v.summarize_stratum_outcomes(overall["not_exposed"]),
        "tx_count_comparison": dict(sorted(overall_tx.items())),
    }
    out["overall_note"] = "Deduplicated across overlapping classes (each unique lock counted once per label)."
    out["unique_locks_checked"] = len(seen_overall)
    out["tip_at_end"] = follow_up_tip
    out["original_sample"] = {
        "by_class": original_public["by_class"],
        "overall": original_public["overall"],
        "run_utc": original_public["run_utc"],
        "tip_at_start": original_public["tip_at_start"],
        "tip_at_end": original_public["tip_at_end"],
    }
    out["follow_up"] = {
        "completed_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "tip_at_end": follow_up_tip,
        "target_conclusive_per_group": args.n,
        "resolved_original_checks": follow["resolutions"],
        "supplemental_samples": follow["supplements"],
        "supplement_rule": (
            "Supplemental locks were drawn from the same class/label population, excluding that group's original "
            "sample, using the same seeded RNG (seed %d) continued after the six original draws, groups in the order "
            "large cells, small cells, Nervos DAO, and within each class exposed then not exposed. Each draw was checked with the same functions as the "
            "original checks, and drawing continued until the group reached %d conclusive checks." % (args.seed, args.n)
        ),
        "original_tx_count_comparison": dict(sorted(orig_tx.items())),
        "sampling_note": (
            "Supplements were added only to groups that were short of the target, and only because some original checks "
            "were inconclusive, so the final samples in those groups are slightly larger than %d and the decision to add "
            "them depended on the original outcomes. The supplemental locks were chosen at random from the remaining "
            "locks of the same group, not picked by hand. Inconclusive checks carry no pass/fail result, so the error "
            "intervals are computed over conclusive checks only." % args.n
        ),
    }
    out["total_checks_including_supplements"] = sum(len(final[k]) for k in final)
    write_json(orig_pub_path, out)
    for cls in v.CLASSES:
        for label in v.LABELS:
            s = by_class[cls][label]
            print(cls, label, "conclusive", s["conclusive_n"], "passed", s["passed"], "failed", s["failed"],
                  "inconclusive", s["inconclusive_or_skipped"], "supp", s["supplemental_checks"], "resolved", s["original_resolved_by_alternative_tx"])
    print("tx", out["overall"]["tx_count_comparison"])


if __name__ == "__main__":
    main()
