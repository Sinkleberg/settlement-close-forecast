import csv
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from proof import exercise_recovery, independent_exceptions, independent_forecast_check, reconcile_controls
from settlement import SAMPLE, Snapshot, advance_estimates, analyze, apply_release, load_bulletins, load_windows


SCRATCH = os.environ.get("FINANCE_TEST_SCRATCH")


class FinanceControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = analyze(Snapshot(SAMPLE, 1))
        cls.after = analyze(Snapshot(SAMPLE, 2))

    def copy_sample(self, directory):
        root = Path(directory) / "fixture"
        shutil.copytree(SAMPLE, root)
        return root

    def test_independent_close_controls(self):
        self.assertEqual(reconcile_controls({1: self.before, 2: self.after}, SAMPLE), 42)
        for report in (self.before, self.after):
            for close in report["closes"]:
                self.assertEqual(close["unassigned_cents"], 0)

    def test_equal_total_swap_and_unresolved_rows(self):
        independent_exceptions(self.before, self.after, SAMPLE)
        before, after = self.before["closes"][1], self.after["closes"][1]
        self.assertEqual(before["posted_cents"], after["posted_cents"])
        self.assertEqual(after["released_cents"] - before["released_cents"], 233970)
        march = {row["batch"]: row for row in self.after["closes"][2]["exceptions"]}
        self.assertEqual(march["ST-302"]["duplicate_keys"], ["F-3302"])
        self.assertEqual(march["ST-303"]["missing_keys"], ["F-3303"])
        self.assertIn({"line": 21, "event": ""}, march["ST-303"]["claim_rows"])

    def test_revised_fee_effective_date_uses_capture_not_fee_posting(self):
        february = {fee["sale"]: fee for fee in self.after["closes"][1]["fee_checks"]}
        old, new = february["S-2203"], february["S-2204"]
        self.assertEqual((old["activity_date"], old["fee_posted_date"]), ("2026-02-14", "2026-02-15"))
        self.assertEqual((old["expected_cents"], old["actual_cents"]), (2526, 2526))
        self.assertEqual((new["effective_on"], new["expected_cents"], new["actual_cents"]), ("2026-02-15", 3293, 3293))

    def test_a_one_cent_fee_error_holds_even_after_cash_totals_are_adjusted_to_match(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
            root = self.copy_sample(temp)
            activity = root / "activity.csv"
            activity.write_text(activity.read_text().replace(",-2526", ",-2527"), encoding="utf-8")
            for name, before, after in (
                ("bank.csv", ",978.94", ",978.93"),
                ("cashbook.csv", ",427399", ",427398"),
            ):
                path = root / name
                path.write_text(path.read_text().replace(before, after), encoding="utf-8")
            february = analyze(Snapshot(root, 2))["closes"][1]
        exception, = february["exceptions"]
        self.assertEqual(exception["batch"], "ST-203")
        self.assertEqual(exception["reasons"], ["fee-bulletin-variance"])
        self.assertEqual(exception["bank_cents"], exception["approved_cents"])
        self.assertEqual(exception["fee_variances"], ["F-2203"])

    def test_late_refund_only_reduces_march(self):
        january, february, march = self.after["closes"]
        self.assertEqual([close["movement"]["refund"] for close in (january, february, march)], [0, 0, -17250])
        self.assertEqual(march["cross_period_refunds"], [{
            "event": "R-1101", "sale": "S-1101", "refund_cents": -17250,
            "capture_on": "2026-01-06", "refund_on": "2026-03-05",
        }])

    def test_forecast_blind_controls_include_one_benchmark_win(self):
        independent_forecast_check(self.after, SAMPLE)
        rows = self.after["forecast"]["periods"]
        self.assertEqual([row["later_rows_excluded"] for row in rows], [1, 1, 1])
        self.assertLess(abs(rows[0]["benchmark_error_cents"]), abs(rows[0]["error_cents"]))
        for row in rows:
            self.assertTrue(all(plan["known_on"] <= row["origin"] for plan in row["plan"]))
        self.assertIn("CHANGE-26 v1", {plan["bulletin"] for plan in rows[1]["plan"]})
        self.assertNotIn("CHANGE-26 v2", {plan["bulletin"] for plan in rows[1]["plan"]})
        self.assertTrue(all(plan["bulletin"] == "CHANGE-26 v2" for plan in rows[2]["plan"]))

    def test_future_fee_and_plan_revisions_do_not_leak(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
            root = self.copy_sample(temp)
            with (root / "fee_bulletins.csv").open("a", encoding="utf-8", newline="") as output:
                csv.writer(output).writerow(("CHANGE-26", 3, "2026-04-02", "2026-01-01", 9000, 2000))
            with (root / "advance_register.csv").open("a", encoding="utf-8", newline="") as output:
                csv.writer(output).writerow(("FUTURE", "2026-03-31", "2026-01-24", "2026-01-28", 700000, 0))
            original = Snapshot(SAMPLE, 2)
            mutated = Snapshot(root, 2)
            original_rows = advance_estimates(original, load_windows(original), load_bulletins(original))
            mutated_rows = advance_estimates(mutated, load_windows(mutated), load_bulletins(mutated))
        self.assertEqual([row["estimate_cents"] for row in original_rows],
                         [row["estimate_cents"] for row in mutated_rows])
        self.assertEqual(mutated_rows[0]["later_rows_excluded"], 2)

    def test_holdout_actual_changes_score_only_and_is_independently_tied_to_bank(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
            root = self.copy_sample(temp)
            cashbook = root / "cashbook.csv"
            cashbook.write_text(cashbook.read_text().replace(",427399", ",427499"), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "cashbook and bank credits differ"):
                analyze(Snapshot(root, 2))
            bank = root / "bank.csv"
            bank.write_text(bank.read_text().replace(",978.94", ",979.94"), encoding="utf-8")
            rows = analyze(Snapshot(root, 2))["forecast"]["periods"]
        original = self.after["forecast"]["periods"]
        self.assertEqual([row["estimate_cents"] for row in original], [row["estimate_cents"] for row in rows])
        self.assertEqual([row["benchmark_cents"] for row in original], [row["benchmark_cents"] for row in rows])
        self.assertEqual(rows[1]["actual_cents"], original[1]["actual_cents"] + 100)
        self.assertEqual(rows[1]["error_cents"], original[1]["error_cents"] - 100)

    def test_duplicate_bank_journal_stops_instead_of_counting_twice(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
            root = self.copy_sample(temp)
            with (root / "bank.csv").open("a", encoding="utf-8", newline="") as output:
                csv.writer(output).writerow(("B-0108", "2026-02-02", "ST-FALSE", "1.00"))
            with self.assertRaisesRegex(ValueError, "duplicate bank journal"):
                analyze(Snapshot(root, 2))

    def test_missing_close_window_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
            root = self.copy_sample(temp)
            window = root / "forecast_windows.csv"
            header, jan, _, mar = window.read_text().splitlines()
            window.write_text("\n".join((header, jan, mar)) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "consecutive"):
                analyze(Snapshot(root, 2))

    def test_real_process_abort_restart_and_byte_identical_replay(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
            result = exercise_recovery(Path(temp))
        self.assertEqual(result["recovery"]["fault_exit"], 74)
        self.assertTrue(result["recovery"]["prior_bytes_preserved"])
        self.assertTrue(result["recovery"]["restart_matches_staged_bytes"])
        self.assertTrue(result["recovery"]["repeat_no_write"])

    def test_release_rejects_skipped_stale_and_mutated_inputs(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
            root = self.copy_sample(temp)
            state = Path(temp) / "close.json"
            with self.assertRaisesRegex(ValueError, "skip a release"):
                apply_release(state, root, 2)
            self.assertFalse(state.exists())
            self.assertEqual(apply_release(state, root, 1), "committed")
            previous = state.read_bytes()
            bank = root / "bank.csv"
            bank.write_bytes(bank.read_bytes() + b"\n")
            with self.assertRaisesRegex(ValueError, "different input bytes"):
                apply_release(state, root, 1)
            with self.assertRaisesRegex(ValueError, "allocation export only"):
                apply_release(state, root, 2)
            self.assertEqual(state.read_bytes(), previous)
            bank.write_bytes((SAMPLE / "bank.csv").read_bytes())
            self.assertEqual(apply_release(state, root, 2), "committed")
            corrected = state.read_bytes()
            with self.assertRaisesRegex(ValueError, "older release"):
                apply_release(state, root, 1)
            self.assertEqual(state.read_bytes(), corrected)


if __name__ == "__main__":
    unittest.main()
