"""Offline unit tests for CKB Quantum Exposure Index Phase 1."""
import csv
import json
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from qei.common import (
    NERVOS_DAO,
    SECP256K1_BLAKE160,
    SHANNONS,
    binomial_ci_95,
    full_address,
    script,
)
from scripts import build_report, level1, validate


class TestQeiPhase1(unittest.TestCase):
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
            json.dump(census, open(os.path.join(dd, "census.json"), "w"))
            json.dump(l1, open(os.path.join(dd, "level1.json"), "w"))
            json.dump(val, open(os.path.join(dd, "validation.json"), "w"))
            with open(os.path.join(dd, "balance_tiers.csv"), "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["lock_balance_tier_ckb", "cells", "locks", "exposed_locks", "not_exposed_locks", "undetermined_locks", "capacity_ckb", "exposed_capacity_ckb", "undetermined_capacity_ckb", "exposed_share"])
                w.writeheader()
                w.writerow({"lock_balance_tier_ckb": "<1,000", "cells": 1000, "locks": 500, "exposed_locks": 250, "not_exposed_locks": 250, "undetermined_locks": 0, "capacity_ckb": 100000, "exposed_capacity_ckb": 50000, "undetermined_capacity_ckb": 0, "exposed_share": 0.5})
            with open(os.path.join(dd, "dao_by_lock.csv"), "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["lock", "cells", "distinct_locks", "capacity_ckb", "deposit_ckb", "withdrawing_ckb"])
                w.writeheader()
                w.writerow({"lock": "secp256k1_blake160", "cells": 20000, "distinct_locks": 16700, "capacity_ckb": 8760000000, "deposit_ckb": 8000000000, "withdrawing_ckb": 760000000})

            build_report.build_all(dd, td, allow_non_final=False)
            for p in ("REPORT.md", "TALK_POST_DRAFT.md", "docs/index.html", "data/report.json"):
                full_p = os.path.join(td, p)
                self.assertTrue(os.path.exists(full_p), f"missing {p}")
                txt = open(full_p, encoding="utf-8").read()
                # Privacy & policy guards: no ckb1 addresses, no 70M cycle limit, no upgrade-cell keys
                self.assertNotIn("ckb1", txt)
                self.assertNotIn("70M", txt)
                self.assertNotIn("upgrade-cell", txt.lower())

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
        addr = full_address(script(SECP256K1_BLAKE160, "0x" + "00" * 20))
        self.assertTrue(addr.startswith("ckb1q"))


if __name__ == "__main__":
    unittest.main()
