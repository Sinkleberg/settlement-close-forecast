"""Validate the close against separate fixture controls and exercise the recovery path."""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from settlement import SAMPLE, json_bytes


CONTROL_FIELDS = (
    "opening_cents", "activity_cents", "posted_cents", "released_cents",
    "closing_cents", "bank_hold_cents", "pending_cents",
)
# Hand calculation from the staged advance register, dated notices and cashbook.
# Period, register estimate, actual, last-available benchmark, benchmark period.
FORECAST_CONTROL = [
    ("2026-01", 146235, 141360, 143000, "2025-11"),
    ("2026-02", 419862, 427399, 400000, "2025-12"),
    ("2026-03", 363399, 360166, 141360, "2026-01"),
]


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def reconcile_controls(results, sample):
    """Use literal reviewer controls that settlement.py never loads."""
    with (sample / "close_controls.csv").open(newline="", encoding="utf-8") as control:
        indexed = {(int(row["release"]), row["month"]): row for row in csv.DictReader(control)}
    cells = 0
    for release, summary in results.items():
        for close in summary["closes"]:
            key = release, close["month"]
            expected = indexed.pop(key)
            for field in CONTROL_FIELDS:
                require(close[field] == int(expected[field]), f"{key} {field} disagrees with the control.")
                cells += 1
    require(not indexed, "An independent close window was not verified.")
    return cells


def independent_forecast_check(summary, sample):
    rows = summary["forecast"]["periods"]
    actuals = {}
    with (sample / "cashbook.csv").open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            actuals[row["period"]] = int(row["posted_receipts_cents"])
    values = [
        (row["month"], row["estimate_cents"], row["actual_cents"],
         row["benchmark_cents"], row["benchmark_month"]) for row in rows
    ]
    require(values == FORECAST_CONTROL, "Backtest differs from independent dated controls.")
    require(all(row["actual_cents"] == actuals[row["month"]] for row in rows), "Recorded actuals differ.")
    require(summary["forecast"]["plan_mae_cents"] == 5215, "Plan MAE control disagrees.")
    require(summary["forecast"]["benchmark_mae_cents"] == 82615, "Benchmark MAE control disagrees.")


def independent_exceptions(before, after, sample):
    with (sample / "remittance.csv").open(newline="", encoding="utf-8") as source:
        remittance = list(csv.DictReader(source))
    with (sample / "bank.csv").open(newline="", encoding="utf-8") as source:
        bank = {row["settlement_memo"]: row for row in csv.DictReader(source)}
    swaps = before["closes"][1]["exceptions"]
    require({row["batch"] for row in swaps} == {"ST-201", "ST-202"}, "February should contain the two swaps.")
    for row in swaps:
        payable = row["batch"]
        expected = sorted(item["event"] for item in remittance if item["batch"] == payable)
        require(row["approved_keys"] == expected, "Held allocation does not match source remittance.")
        require(row["bank_reference"] == bank[payable]["journal_ref"], "Wrong independent bank row.")
        require(row["approved_cents"] == row["bank_cents"] == row["claimed_cents"] == 116985,
                "Equal-total control no longer balances to the cent.")
        require(row["missing_keys"] == expected and not set(row["unexpected_keys"]) & set(expected),
                "Wrong same-total identity was not isolated.")
    require(not after["closes"][1]["exceptions"], "February correction left a bank hold.")
    holds = {row["batch"]: row["reasons"] for row in after["closes"][2]["exceptions"]}
    require(holds == {
        "ST-302": ["duplicate-posting-key"],
        "ST-303": ["allocation-key-mismatch", "blank-posting-key"],
        "ST-399": ["unlinked-bank-credit"],
    }, "March exception categories differ from source controls.")


def exercise_recovery(scratch, sample=SAMPLE):
    cli = Path(__file__).with_name("settlement.py")
    def run(state, release, fault=False):
        args = [sys.executable, "-B", str(cli), "--sample", str(sample), "--state", str(state), str(release)]
        if fault:
            args.append("--fault-before-replace")
        return subprocess.run(args, check=False, capture_output=True, text=True, timeout=10)

    with tempfile.TemporaryDirectory(dir=scratch, prefix="close-proof-") as isolated:
        state = Path(isolated) / "close.json"
        pending = state.with_name(".close.json.pending")
        initial = run(state, 1)
        require(initial.returncode == 0 and initial.stdout.strip() == "committed", "Initial close failed.")
        baseline_bytes = state.read_bytes()
        baseline = json.loads(baseline_bytes)

        interrupted = run(state, 2, fault=True)
        require(interrupted.returncode == 74, "Correction must be interrupted before replacement.")
        require(interrupted.stdout.strip() == "Staged and flushed; live close has not been replaced.",
                "Failure did not reach the intended fault boundary.")
        require(state.read_bytes() == baseline_bytes, "Prior close changed during interruption.")
        staged = pending.read_bytes()
        require(json.loads(staged)["release"] == 2, "Interrupted file did not stage the correction.")
        recover = run(state, 2)
        require(recover.returncode == 0 and recover.stdout.strip() == "committed", "Correction retry failed.")
        corrected_bytes = state.read_bytes()
        corrected = json.loads(corrected_bytes)
        require(staged == corrected_bytes and not pending.exists(), "Restart differs from the staged correction.")
        require(corrected["previous_sha256"] == sha256(baseline_bytes).hexdigest(),
                "Corrected close does not bind the preceding close.")

        before = state.stat()
        replay = run(state, 2)
        after = state.stat()
        require(replay.returncode == 0 and replay.stdout.strip() == "already-applied", "Repeat did not no-op.")
        require(corrected_bytes == state.read_bytes() and before.st_mtime_ns == after.st_mtime_ns
                and not pending.exists(), "Repeat touched the published result.")
    base_result, fix_result = baseline["result"], corrected["result"]
    control_cells = reconcile_controls({1: base_result, 2: fix_result}, sample)
    independent_forecast_check(fix_result, sample)
    independent_exceptions(base_result, fix_result, sample)
    require(base_result["forecast"] == fix_result["forecast"], "Allocation correction affected a bank forecast.")
    return {
        "baseline": base_result, "corrected": fix_result,
        "controls": {"monthly_value_checks": control_cells, "forecast_holdouts": 3},
        "recovery": {
            "fault_exit": interrupted.returncode, "prior_bytes_preserved": True,
            "restart_matches_staged_bytes": True, "repeat_no_write": True,
            "baseline_sha256": sha256(baseline_bytes).hexdigest(), "corrected_sha256": sha256(corrected_bytes).hexdigest(),
        },
        "source_sha256": {"baseline": baseline["input_sha256"], "corrected": corrected["input_sha256"]},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", required=True, type=Path, help="Existing disposable scratch folder")
    parser.add_argument("--output", required=True, type=Path, help="New evidence JSON file")
    args = parser.parse_args()
    proof = exercise_recovery(args.scratch)
    with args.output.open("xb") as output:
        output.write(json_bytes(proof))
    print(f"{proof['controls']['monthly_value_checks']} independent close cells and three holdouts matched.")
    print("Interrupted correction preserved the prior file. Retry matched staged bytes. Replay made zero writes.")


if __name__ == "__main__":
    main()
