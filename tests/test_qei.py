"""Offline unit tests for CKB Quantum Exposure Index."""
import csv
import json
import os
import random
import struct
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from qei import common
from qei.common import (
    NERVOS_DAO,
    SECP256K1_BLAKE160,
    SHANNONS,
    binomial_ci_95,
    full_address,
    script,
)
from scripts import build_report, level1, supplement_validation, validate


class TestQei(unittest.TestCase):
    def test_binomial_ci_zero_errors(self):
        ci = binomial_ci_95(0, 100)
        self.assertEqual(ci["errors"], 0)
        self.assertEqual(ci["n"], 100)
        self.assertEqual(ci["rate"], 0.0)
        self.assertAlmostEqual(ci["rule_of_three_95_upper"], 0.03, places=6)
        self.assertEqual(ci["clopper_pearson_95"][0], 0.0)
        # Exact 95% two-sided Clopper-Pearson upper bound for 0/100 is 1 - 0.025^(1/100) ~= 0.0362167
        self.assertAlmostEqual(ci["clopper_pearson_95"][1], 0.0362167, places=4)

    def test_binomial_ci_nonzero_errors(self):
        ci = binomial_ci_95(2, 100)
        self.assertIsNone(ci["rule_of_three_95_upper"])
        self.assertAlmostEqual(ci["rate"], 0.02, places=6)
        self.assertGreater(ci["clopper_pearson_95"][0], 0.002)
        self.assertLess(ci["clopper_pearson_95"][0], 0.003)
        self.assertGreater(ci["clopper_pearson_95"][1], 0.068)
        self.assertLess(ci["clopper_pearson_95"][1], 0.072)

    def test_prefix_coverage_includes_exact_empty_and_256_bytes(self):
        prefs = level1.all_full_prefixes()
        self.assertEqual(len(prefs), 257)
        self.assertEqual(prefs[0], "exact0x")
        self.assertEqual(prefs[1], "0x00")
        self.assertEqual(prefs[-1], "0xff")
        self.assertEqual(level1.parse_prefixes("exact0x,0x00-0x02"), ["exact0x", "0x00", "0x01", "0x02"])

    def test_aggregate_prefix_cells_classes(self):
        a1 = "0x" + "11" * 20
        a2 = "0x" + "22" * 20
        cells = [
            {
                "output": {"lock": script(SECP256K1_BLAKE160, a1), "type": None, "capacity": hex(2_000_000 * SHANNONS)},
                "output_data": "0x",
            },
            {
                "output": {
                    "lock": script(SECP256K1_BLAKE160, a1),
                    "type": script(NERVOS_DAO, "0x"),
                    "capacity": hex(500 * SHANNONS),
                },
                "output_data": "0x0000000000000000",
            },
            {
                "output": {
                    "lock": script(SECP256K1_BLAKE160, a2),
                    "type": script(NERVOS_DAO, "0x"),
                    "capacity": hex(1_000 * SHANNONS),
                },
                "output_data": "0x0100000000000000",
            },
        ]
        agg = level1.aggregate_prefix_cells(cells)
        self.assertEqual(agg[a1]["large_cells"], 1)
        self.assertEqual(agg[a1]["small_cells"], 1)
        self.assertEqual(agg[a1]["dao_cells"], 1)
        self.assertEqual(agg[a1]["dao_deposit_cap"], 500 * SHANNONS)
        self.assertEqual(agg[a2]["dao_withdrawing_cap"], 1_000 * SHANNONS)

        exposure = {a1: True, a2: False}
        pops = validate.classify_populations(agg, exposure)
        self.assertEqual(pops["large_cells"]["exposed"], [a1])
        self.assertEqual(pops["small_cells"]["not_exposed"], [a2])
        self.assertEqual(pops["dao"]["exposed"], [a1])
        self.assertEqual(pops["dao"]["not_exposed"], [a2])

    def test_cross_run_monotonicity_detects_regression(self):
        with tempfile.TemporaryDirectory() as td:
            prev_p = os.path.join(td, "prev_exposure.json")
            with open(prev_p, "w", encoding="utf-8") as f:
                json.dump({"0xaa": True, "0xbb": False, "0xcc": False, "0xdd": True}, f)
            curr = {"0xaa": True, "0xbb": True, "0xcc": False, "0xdd": False}
            # Stub check_exposed to avoid network in unit test
            orig = validate.check_exposed
            validate.check_exposed = lambda a: "pass"
            try:
                res = validate.check_cross_run_consistency(prev_p, curr)
            finally:
                validate.check_exposed = orig
            self.assertEqual(res["overlapping_locks"], 4)
            self.assertEqual(res["stays_exposed"], 1)
            self.assertEqual(res["newly_exposed"], 1)
            self.assertEqual(res["stays_not_exposed"], 1)
            self.assertEqual(res["regression_exposed_to_not_exposed"], 1)
            self.assertEqual(res["regression_raw_tx_resolution"], {"pass": 1})

    def test_binomial_ci_invalid_k_raises(self):
        with self.assertRaises(ValueError):
            binomial_ci_95(-1, 10)
        with self.assertRaises(ValueError):
            binomial_ci_95(11, 10)

    def test_parse_prefixes_validation(self):
        with self.assertRaises(ValueError):
            level1.parse_prefixes("0x00,0x00")
        with self.assertRaises(ValueError):
            level1.parse_prefixes("0x00,0x0011")
        with self.assertRaises(ValueError):
            level1.parse_prefixes("0x0f-0x01")
        with self.assertRaises(ValueError):
            level1.parse_prefixes("0x00-0x100")
        with self.assertRaises(ValueError):
            level1.parse_prefixes("0x0")
        with self.assertRaises(ValueError):
            level1.parse_prefixes("0xzz")

    def test_zero_lock_valid_and_malformed(self):
        sig = bytes(range(65))
        lock_field = struct.pack("<I", 65) + sig
        header = struct.pack("<IIII", 16 + len(lock_field), 16, 16 + len(lock_field), 16 + len(lock_field))
        zeroed, extracted = validate.zero_lock(header + lock_field)
        self.assertEqual(extracted, sig)
        self.assertEqual(zeroed[20:85], bytes(65))

        with self.assertRaises(ValueError):
            validate.zero_lock(b"\x00" * 8)
        with self.assertRaises(ValueError):
            validate.zero_lock(struct.pack("<IIII", 20, 20, 18, 20) + b"\x00" * 4)
        with self.assertRaises(ValueError):
            validate.zero_lock(struct.pack("<IIII", 24, 16, 24, 24) + struct.pack("<I", 65) + b"\x00" * 4)

    def test_lock_has_spent_meets_in_middle_and_handles_timeout(self):
        lock = script(SECP256K1_BLAKE160, "0x" + "aa" * 20)
        calls = []

        def fake_rpc_meet(method, params, timeout=30, tries=3):
            order = params[1]
            calls.append(order)
            # Each page has 1000 outputs; asc hits (10, 0), desc hits (9, 0) -> met!
            bn = "0xa" if order == "asc" else "0x9"
            return {
                "objects": [{"io_type": "output", "block_number": bn, "tx_index": "0x0"}] * 1000,
                "last_cursor": "0xcursor1",
            }

        with mock.patch.object(common, "rpc", side_effect=fake_rpc_meet):
            self.assertFalse(common.lock_has_spent(lock, max_pages=10))
        self.assertEqual(len(calls), 2)

        def fake_rpc_timeout(method, params, timeout=30, tries=3):
            raise TimeoutError("timed out")

        with mock.patch.object(common, "rpc", side_effect=fake_rpc_timeout), mock.patch.object(common.time, "sleep"):
            self.assertIsNone(common.lock_has_spent(lock, max_pages=5))

        def fake_rpc_input(method, params, timeout=30, tries=3):
            return {"objects": [{"io_type": "input", "block_number": "0x1", "tx_index": "0x0"}], "last_cursor": "0x"}

        with mock.patch.object(common, "rpc", side_effect=fake_rpc_input):
            self.assertTrue(common.lock_has_spent(lock))

    def test_not_exposed_truncated_does_not_hide_later_spend_and_returns_none_hashes(self):
        args_hex = "0x" + "33" * 20
        addr = full_address(script(SECP256K1_BLAKE160, args_hex))
        page_data = {
            "data": [
                {
                    "attributes": {
                        "transaction_hash": "0x" + "a1" * 32,
                        "block_number": 100,
                        "display_inputs": [],
                        "display_inputs_count": 2,
                    }
                },
                {
                    "attributes": {
                        "transaction_hash": "0x" + "b2" * 32,
                        "block_number": 101,
                        "display_inputs": [{"address_hash": addr}],
                        "display_inputs_count": 1,
                    }
                },
            ],
            "meta": {"total": 2, "total_pages": 1},
        }
        with (
            mock.patch.object(validate, "explorer_get", return_value=page_data),
            mock.patch.object(validate, "tx_spends_lock", return_value=None),
            mock.patch.object(validate.time, "sleep"),
        ):
            outcome, total, exp_hashes = validate.check_not_exposed_and_explorer_txs(args_hex)
        self.assertEqual(outcome, "fail_spend_found")
        self.assertEqual(total, 2)
        self.assertIsNone(exp_hashes)

    def test_compare_tx_counts_marks_over_50_diffs_unresolved(self):
        args_hex = "0x" + "44" * 20
        rpc_set = {f"0x{i:064x}" for i in range(60)}
        exp_set = set()
        with (
            mock.patch.object(validate, "rpc_tx_hashes", return_value=(rpc_set, False)),
            mock.patch.object(validate, "explorer_tx_spends_addr", return_value=None),
            mock.patch.object(validate, "tx_spends_lock", return_value=False),
        ):
            res = validate.compare_tx_counts(args_hex, "not_exposed", exp_total=0, exp_hashes=exp_set)
        self.assertEqual(res, "diff_partially_unresolved_raw")

    def test_supplement_validation_handles_exhausted_population(self):
        a1 = "0x" + "11" * 20
        a2 = "0x" + "22" * 20
        with tempfile.TemporaryDirectory() as td:
            run_dir = os.path.join(td, "run")
            out_dir = os.path.join(td, "out")
            os.makedirs(run_dir)
            os.makedirs(out_dir)

            locks_dict = {
                a1: {"large_cells": 1, "small_cells": 0, "dao_cells": 0},
                a2: {"large_cells": 1, "small_cells": 0, "dao_cells": 0},
            }
            exposure = {a1: False, a2: False}
            pops = validate.classify_populations(locks_dict, exposure)
            rng = random.Random(7)
            samples = {}
            for cls in validate.CLASSES:
                samples[cls] = {}
                for lab in validate.LABELS:
                    pop = pops[cls][lab]
                    k = min(1, len(pop))
                    samples[cls][lab] = rng.sample(pop, k) if k > 0 else []

            orig_a = samples["large_cells"]["not_exposed"][0]
            results_by_lock = {
                f"not_exposed:{orig_a}": {
                    "label": "not_exposed",
                    "classification": "inconclusive_truncated_inputs",
                    "tx_count_comparison": "exact_match",
                }
            }
            with open(os.path.join(run_dir, "locks.json"), "w", encoding="utf-8") as f:
                json.dump(locks_dict, f)
            with open(os.path.join(run_dir, "exposure.json"), "w", encoding="utf-8") as f:
                json.dump(exposure, f)
            with open(os.path.join(run_dir, "validation_private_seed7_n1.json"), "w", encoding="utf-8") as f:
                json.dump({"seed": 7, "n_per_stratum": 1, "samples": samples, "results_by_lock": results_by_lock}, f)
            orig_pub = {
                "run_utc": "2026-12-26T00:00:00+00:00",
                "seed": 7,
                "target_n_per_class_and_label": 1,
                "tip_at_start": {"number": 1, "hash": "0x0"},
                "tip_at_end": {"number": 2, "hash": "0x0"},
                "by_class": {
                    c: {
                        "population": {l: len(pops[c][l]) for l in ("exposed", "not_exposed", "undetermined")},
                        "exposed": validate.summarize_stratum_outcomes({}),
                        "not_exposed": validate.summarize_stratum_outcomes({}),
                        "tx_count_comparison": {},
                    }
                    for c in validate.CLASSES
                },
                "overall": {
                    "exposed": validate.summarize_stratum_outcomes({}),
                    "not_exposed": validate.summarize_stratum_outcomes({}),
                    "tx_count_comparison": {},
                },
            }
            with open(os.path.join(out_dir, "validation.json"), "w", encoding="utf-8") as f:
                json.dump(orig_pub, f)

            def fake_job(job, snapshot_tip_block=None):
                key, label, _a = job
                return key, {"label": label, "classification": "inconclusive_truncated_inputs", "tx_count_comparison": "exact_match"}

            with (
                mock.patch.object(supplement_validation.v, "validate_one_job", side_effect=fake_job),
                mock.patch.object(supplement_validation.v, "tip", return_value={"number": 3, "hash": "0x0"}),
                mock.patch.object(sys, "argv", ["supplement_validation.py", "--run-dir", run_dir, "--out-dir", out_dir, "--n", "1", "--seed", "7"]),
            ):
                supplement_validation.main()

            with open(os.path.join(out_dir, "validation.json"), encoding="utf-8") as f:
                final_val = json.load(f)
            self.assertEqual(final_val["by_class"]["large_cells"]["not_exposed"]["supplemental_checks"], 1)
            self.assertEqual(final_val["by_class"]["large_cells"]["not_exposed"]["conclusive_n"], 0)
            self.assertEqual(final_val["unique_locks_checked"], 2)

    def test_build_report_refuses_non_final_by_default_and_builds_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            dd = os.path.join(td, "data")
            os.makedirs(dd)
            census = {
                "rpc": "https://mainnet.ckb.dev/",
                "tip_at_start": {"number": 21300000, "hash": "0x0"},
                "tip_at_end": {"number": 21300010, "hash": "0x0"},
                "secp256k1_blake160_total_ckb": 47_000_000_000.0,
                "secp256k1_blake160_indexer_heights": [21300000, 21300005],
                "secp_share_of_circulating": 0.938,
                "sphincs_plus_total_ckb": 273_000_000.0,
                "sphincs_plus_cells": 146,
                "sphincs_plus_distinct_locks": 51,
                "sphincs_plus_share_of_circulating": 0.0054,
                "sphincs_plus_share_in_dao": 0.93,
                "dao_cells": 22300,
                "dao_total_ckb": 9_400_000_000.0,
                "dao_deposit_ckb": 8_520_000_000.0,
                "dao_withdrawing_ckb": 880_000_000.0,
                "cross_check_explorer_dao_total_deposit_ckb": 8_520_000_000.0,
                "cross_check_dao_deposit_diff_ckb": 0.0,
            }
            l1 = {
                "mode": "full_count",
                "run_id": "full_test",
                "tip_at_start": {"number": 21300010, "hash": "0x0"},
                "tip_at_end": {"number": 21300500, "hash": "0x0"},
                "total_default_lock": {
                    "cells": 500000, "locks": 110000, "exposed_locks": 55000, "not_exposed_locks": 55000,
                    "undetermined_locks": 0, "capacity_ckb": 47_000_000_000.0, "exposed_capacity_ckb": 34_100_000_000.0,
                    "undetermined_capacity_ckb": 0.0, "exposed_share": 0.7255, "exposed_lock_share": 0.5,
                },
                "stratum_a_large_cells": {
                    "cells": 2600, "locks": 1280, "exposed_locks": 340, "capacity_ckb": 42_800_000_000.0,
                    "exposed_capacity_ckb": 31_800_000_000.0, "exposed_share": 0.743,
                },
                "stratum_b_small_cells": {
                    "cells": 497400, "locks": 109000, "exposed_locks": 54800, "capacity_ckb": 4_200_000_000.0,
                    "exposed_capacity_ckb": 2_300_000_000.0, "exposed_share": 0.5476,
                },
                "nervos_dao_default_lock": {
                    "cells": 20000, "locks": 16700, "exposed_locks": 2160, "capacity_ckb": 8_760_000_000.0,
                    "exposed_capacity_ckb": 2_230_000_000.0, "exposed_share": 0.2546,
                    "deposit_capacity_ckb": 8_000_000_000.0, "deposit_exposed_capacity_ckb": 2_000_000_000.0,
                    "deposit_exposed_share": 0.25, "withdrawing_capacity_ckb": 760_000_000.0,
                    "withdrawing_exposed_capacity_ckb": 230_000_000.0, "withdrawing_exposed_share": 0.3026,
                },
            }
            val = {
                "seed": 20261217,
                "total_checks_planned": 600,
                "tip_at_start": {"number": 21300500, "hash": "0x0"},
                "tip_at_end": {"number": 21300600, "hash": "0x0"},
                "by_class": {
                    c: {
                        "exposed": validate.summarize_stratum_outcomes({"pass": 100}),
                        "not_exposed": validate.summarize_stratum_outcomes({"pass": 100}),
                    }
                    for c in validate.CLASSES
                },
                "overall": {"tx_count_comparison": {"exact_match": 600}},
                "undetermined_locks_by_class": {c: 0 for c in validate.CLASSES},
            }
            with open(os.path.join(dd, "census.json"), "w", encoding="utf-8") as f:
                json.dump(census, f)
            with open(os.path.join(dd, "level1.json"), "w", encoding="utf-8") as f:
                json.dump(dict(l1, mode="partial_test"), f)
            with open(os.path.join(dd, "validation.json"), "w", encoding="utf-8") as f:
                json.dump(val, f)
            with self.assertRaises(SystemExit):
                build_report.build_all(dd, td, allow_non_final=False)

            with open(os.path.join(dd, "level1.json"), "w", encoding="utf-8") as f:
                json.dump(l1, f)
            with open(os.path.join(dd, "balance_tiers.csv"), "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["lock_balance_tier_ckb", "cells", "locks", "exposed_locks", "not_exposed_locks", "undetermined_locks", "capacity_ckb", "exposed_capacity_ckb", "undetermined_capacity_ckb", "exposed_share"])
                w.writeheader()
                w.writerow({"lock_balance_tier_ckb": "<1,000", "cells": 1000, "locks": 500, "exposed_locks": 250, "not_exposed_locks": 250, "undetermined_locks": 0, "capacity_ckb": 100000, "exposed_capacity_ckb": 50000, "undetermined_capacity_ckb": 0, "exposed_share": 0.5})
            with open(os.path.join(dd, "dao_by_lock.csv"), "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=["lock", "cells", "distinct_locks", "capacity_ckb", "deposit_ckb", "withdrawing_ckb"])
                w.writeheader()
                w.writerow({"lock": "secp256k1_blake160", "cells": 20000, "distinct_locks": 16700, "capacity_ckb": 8760000000, "deposit_ckb": 8000000000, "withdrawing_ckb": 760000000})

            build_report.build_all(dd, td, allow_non_final=False)
            for p in ("REPORT.md", "TALK_POST_DRAFT.md", "docs/index.html", "data/report.json"):
                full_p = os.path.join(td, p)
                self.assertTrue(os.path.exists(full_p), f"missing {p}")
                with open(full_p, encoding="utf-8") as f:
                    txt = f.read()
                # Privacy & policy guards: no ckb1 addresses, no 70M cycle limit, no upgrade-cell keys
                self.assertNotIn("ckb1", txt)
                self.assertNotIn("70M", txt)
                self.assertNotIn("upgrade-cell", txt.lower())
            with open(os.path.join(dd, "report.json"), encoding="utf-8") as f:
                rep = json.load(f)
            self.assertIsInstance(rep["balance_tiers"][0]["locks"], int)
            self.assertIsInstance(rep["balance_tiers"][0]["capacity_ckb"], float)
            self.assertIsInstance(rep["dao_by_lock"][0]["cells"], int)
            self.assertIsInstance(rep["dao_by_lock"][0]["capacity_ckb"], float)

            # Follow-up prose must reflect dynamic counts (no hardcoded 26 Dec numbers)
            val_fu = {
                "seed": 42,
                "target_n_per_class_and_label": 50,
                "total_checks_planned": 300,
                "total_checks_including_supplements": 301,
                "tip_at_start": {"number": 21300500, "hash": "0x0"},
                "tip_at_end": {"number": 21300600, "hash": "0x0"},
                "by_class": {
                    c: {
                        "exposed": validate.summarize_stratum_outcomes({"pass": 50}),
                        "not_exposed": validate.summarize_stratum_outcomes({"pass": 49, "fail_spend_found": 1}),
                    }
                    for c in validate.CLASSES
                },
                "original_sample": {
                    "by_class": {
                        "large_cells": {
                            "exposed": validate.summarize_stratum_outcomes({"pass": 49, "skipped_large_tx": 1}),
                            "not_exposed": validate.summarize_stratum_outcomes({"pass": 48, "fail_spend_found": 1, "inconclusive_truncated_inputs": 1}),
                        },
                        "small_cells": {
                            "exposed": validate.summarize_stratum_outcomes({"pass": 50}),
                            "not_exposed": validate.summarize_stratum_outcomes({"pass": 49, "fail_spend_found": 1}),
                        },
                        "dao": {
                            "exposed": validate.summarize_stratum_outcomes({"pass": 50}),
                            "not_exposed": validate.summarize_stratum_outcomes({"pass": 49, "fail_spend_found": 1}),
                        },
                    }
                },
                "overall": {
                    "exposed": validate.summarize_stratum_outcomes({"pass": 150}),
                    "not_exposed": validate.summarize_stratum_outcomes({"pass": 147, "fail_spend_found": 3}),
                    "tx_count_comparison": {"exact_match": 301},
                },
                "follow_up": {
                    "resolved_original_checks": [{"group": "large_cells/exposed", "original_outcome": "skipped_large_tx", "resolved_outcome": "pass"}],
                    "supplemental_samples": {"large_cells/not_exposed": {"drawn": 1, "outcomes": {"pass": 1}}},
                    "supplement_rule": "test rule",
                },
                "undetermined_locks_by_class": {c: 0 for c in validate.CLASSES},
            }
            census_diff = dict(census, cross_check_explorer_dao_total_deposit_ckb=8_500_000_000.0, cross_check_dao_deposit_diff_ckb=20_000_000.0)
            with open(os.path.join(dd, "census.json"), "w", encoding="utf-8") as f:
                json.dump(census_diff, f)
            with open(os.path.join(dd, "validation.json"), "w", encoding="utf-8") as f:
                json.dump(val_fu, f)
            build_report.build_all(dd, td, allow_non_final=False)
            with open(os.path.join(td, "TALK_POST_DRAFT.md"), encoding="utf-8") as f:
                draft = f.read()
            self.assertNotIn("600 in total", draft)
            self.assertNotIn("Five of those checks", draft)
            self.assertNotIn("about 3%", draft)
            self.assertNotIn("once it's published", draft)
            self.assertIn("300 in total", draft)
            self.assertIn("differed from the Explorer", draft)
            self.assertIn("0 locks", draft)
            with open(os.path.join(td, "docs/index.html"), encoding="utf-8") as f:
                page = f.read()
            self.assertIn("301 checks", page)
            self.assertIn("stratum_a_bands.csv", page)

            # Non-follow-up branch must also reflect dynamic counts (no hardcoded 100/3%/3.62%/1.22%/off by 1)
            val_nofu = {
                "seed": 99,
                "target_n_per_class_and_label": 50,
                "total_checks_planned": 300,
                "tip_at_start": {"number": 21300500, "hash": "0x0"},
                "tip_at_end": {"number": 21300600, "hash": "0x0"},
                "by_class": {
                    c: {
                        "exposed": validate.summarize_stratum_outcomes({"pass": 50}),
                        "not_exposed": validate.summarize_stratum_outcomes({"pass": 49, "fail_spend_found": 1}),
                    }
                    for c in validate.CLASSES
                },
                "overall": {
                    "exposed": validate.summarize_stratum_outcomes({"pass": 148, "inconclusive_no_input_in_window": 2}),
                    "not_exposed": validate.summarize_stratum_outcomes({"pass": 149, "fail_spend_found": 1}),
                    "tx_count_comparison": {"exact_match": 299, "exact_tx_set_explorer_meta_diff": 1},
                },
                "undetermined_locks_by_class": {c: 0 for c in validate.CLASSES},
            }
            with open(os.path.join(dd, "validation.json"), "w", encoding="utf-8") as f:
                json.dump(val_nofu, f)
            build_report.build_all(dd, td, allow_non_final=False)
            with open(os.path.join(td, "TALK_POST_DRAFT.md"), encoding="utf-8") as f:
                draft_nofu = f.read()
            self.assertNotIn("100 checked locks", draft_nofu)
            self.assertNotIn("about 3%", draft_nofu)
            self.assertNotIn("3.62%", draft_nofu)
            self.assertNotIn("1.22%", draft_nofu)
            self.assertNotIn("off by 1", draft_nofu)
            self.assertNotIn("Every check reached a conclusive result", draft_nofu)
            self.assertIn("up to 50 checked locks", draft_nofu)
            self.assertIn("2 inconclusive, 1 failure", draft_nofu)
            self.assertIn("pagination counter differed", draft_nofu)

    def test_check_exposure_all_saves_out_of_order(self):
        import time as _time
        with tempfile.TemporaryDirectory() as td:
            orig = level1.lock_has_spent
            seen_order = []
            def fake_spent(lock):
                a = lock["args"]
                if a == "0x00":
                    _time.sleep(0.15)
                seen_order.append(a)
                return a != "0x02"
            level1.lock_has_spent = fake_spent
            try:
                res = level1.check_exposure_all(
                    ["0x00", "0x01", "0x02", "0x03"],
                    td,
                    workers=2,
                    checkpoint_every=2,
                    checkpoint_seconds=60.0,
                )
            finally:
                level1.lock_has_spent = orig
            self.assertEqual(res, {"0x00": True, "0x01": True, "0x02": False, "0x03": True})
            # Fast locks must finish before the slow 0x00 lock
            self.assertNotEqual(seen_order[0], "0x00")
            with open(os.path.join(td, "exposure.json"), encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved, res)

    def test_full_address_bech32m(self):
        addr = full_address(script(SECP256K1_BLAKE160, "0xb39bbc0b3673c7d36450bc14cfcdad2d559c6c64"))
        self.assertEqual(
            addr,
            "ckb1qzda0cr08m85hc8jlnfp3zer7xulejywt49kt2rr0vthywaa50xwsqdnnw7qkdnnclfkg59uzn8umtfd2kwxceqxwquc4",
        )


    def test_rpc_tx_hashes_groups_by_transaction(self):
        seen_params = []

        def fake_rpc(method, params, timeout=60, tries=6):
            seen_params.append((method, params))
            return {"objects": [{"tx_hash": "0xaa"}, {"tx_hash": "0xbb"}], "last_cursor": "0x"}

        with mock.patch.object(common, "rpc", side_effect=fake_rpc):
            hashes, trunc = common.rpc_tx_hashes(script(SECP256K1_BLAKE160, "0x" + "11" * 20))
        self.assertFalse(trunc)
        self.assertEqual(hashes, {"0xaa", "0xbb"})
        self.assertTrue(seen_params[0][1][0].get("group_by_transaction"))

    def test_compare_tx_counts_meta_off_by_one_same_set(self):
        with mock.patch.object(validate, "rpc_tx_hashes", return_value=({"0x1", "0x2"}, False)):
            res = validate.compare_tx_counts("0x" + "22" * 20, "not_exposed", exp_total=3, exp_hashes={"0x1", "0x2"})
        self.assertEqual(res, "exact_tx_set_explorer_meta_diff")

    def test_not_exposed_over_1000_exits_page1_with_none_hashes(self):
        args_hex = "0x" + "55" * 20
        page_data = {
            "data": [{"attributes": {"transaction_hash": "0x" + "c1" * 32, "block_number": 100, "display_inputs": [], "display_inputs_count": 1}}],
            "meta": {"total": 1500, "total_pages": 15},
        }
        with (
            mock.patch.object(validate, "explorer_get", return_value=page_data) as m_get,
            mock.patch.object(validate.time, "sleep"),
        ):
            outcome, total, exp_hashes = validate.check_not_exposed_and_explorer_txs(args_hex)
        self.assertEqual(m_get.call_count, 1)
        self.assertEqual(outcome, "inconclusive_too_many_txs")
        self.assertEqual(total, 1500)
        self.assertIsNone(exp_hashes)

    def test_explorer_tx_spends_addr_detects_truncation_without_expected_arg(self):
        addr = "ckb1qtest"
        truncated = {"data": {"attributes": {"display_inputs": [{"address_hash": "other"}], "display_inputs_count": 5}}}
        complete_false = {"data": {"attributes": {"display_inputs": [{"address_hash": "other"}], "display_inputs_count": 1}}}
        complete_true = {"data": {"attributes": {"display_inputs": [{"address_hash": addr}], "display_inputs_count": 1}}}
        with mock.patch.object(validate.time, "sleep"):
            with mock.patch.object(validate, "explorer_get", return_value=truncated):
                self.assertIsNone(validate.explorer_tx_spends_addr("0x" + "01" * 32, addr))
            with mock.patch.object(validate, "explorer_get", return_value=complete_false):
                self.assertFalse(validate.explorer_tx_spends_addr("0x" + "01" * 32, addr))
            with mock.patch.object(validate, "explorer_get", return_value=complete_true):
                self.assertTrue(validate.explorer_tx_spends_addr("0x" + "01" * 32, addr))

    def test_not_exposed_need_full_resolution(self):
        args_hex = "0x" + "66" * 20
        page_data = {
            "data": [
                {
                    "attributes": {
                        "transaction_hash": "0x" + "d1" * 32,
                        "block_number": 100,
                        "display_inputs": [],
                        "display_inputs_count": 3,
                    }
                }
            ],
            "meta": {"total": 1, "total_pages": 1},
        }
        with (
            mock.patch.object(validate, "explorer_get", return_value=page_data),
            mock.patch.object(validate.time, "sleep"),
        ):
            with mock.patch.object(validate, "explorer_tx_spends_addr", return_value=False):
                outcome, total, exp_hashes = validate.check_not_exposed_and_explorer_txs(args_hex)
            self.assertEqual(outcome, "pass")
            self.assertEqual(total, 1)
            self.assertEqual(exp_hashes, {"0x" + "d1" * 32})

            with mock.patch.object(validate, "explorer_tx_spends_addr", return_value=True):
                outcome2, total2, exp_hashes2 = validate.check_not_exposed_and_explorer_txs(args_hex)
            self.assertEqual(outcome2, "fail_spend_found")
            self.assertEqual(total2, 1)
            self.assertIsNone(exp_hashes2)


if __name__ == "__main__":
    unittest.main()
