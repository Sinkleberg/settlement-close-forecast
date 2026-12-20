# Settlement close and cash forecast

![March settlement review. Out of $3,601.66 in bank credits, $2,057.47 cleared and $1,544.19 stayed on hold.](evidence/cover.png)

[Open the offline report](report.html) · [View the 2880 × 1800 preview](evidence/settlement-review.png) · [Inspect the recorded evidence](evidence/result.json)

![Three monthly closes, a same-total allocation correction and cutoff-based forecast results](evidence/settlement-review.png)

This example reconciles three fictional USD settlement closes from independently maintained processor, remittance, allocation and bank ledgers. It also scores advance estimates against the cashbook using only information available before each month. All money calculations use integer cents.

## Verified result

| Corrected close | January | February | March |
| --- | ---: | ---: | ---: |
| Opening processor balance | $0.00 | $955.35 | $972.47 |
| Net period activity | $2,368.95 | $4,291.11 | $2,995.45 |
| Posted bank credits | $1,413.60 | $4,273.99 | $3,601.66 |
| Verified cash released | $1,413.60 | $4,273.99 | $2,057.47 |
| Ending processor balance | $955.35 | $972.47 | $1,910.45 |

- **Equal cash totals hid wrong allocations.** ST-201 and ST-202 both matched their $1,169.85 bank credits, but the first export assigned each settlement the other sale and fee. Comparing the event keys with approved remittance held both. The corrected export increased February verified receipts from $1,934.29 to $4,273.99 without changing posted bank credits.
- **Later evidence stayed in the right periods.** A revised bulletin moved the new fee's effective date from February 1 to February 15. The February 14 capture used the prior rate and generated a $25.26 fee even though the fee posted on February 15. The next capture generated $32.93 under the revised rule. A $172.50 refund of January sale S-1101 posted in March and changed only the March close.
- **March remains open for $1,544.19 in bank credits.** ST-302 repeats fee key F-3302. ST-303 has a blank key instead of F-3303. ST-399 has no approved remittance. The separate $401.26 ST-304 payout remains pending at March 31 and appears at the bank on April 3.
- **The exact correction is safe to replay with one writer.** A child process stopped after flushing the full correction but before replacing the state file. The old bytes survived. Restart committed the same staged bytes, and a later retry left the committed bytes and modification time unchanged.

## Forecast holdout

Each forecast origin is the last day of the preceding month. The advance estimate uses visible register rows, the fee bulletin then available for each activity date, and already-notified refunds. The simple benchmark uses the latest posted monthly cashbook total actually available at that origin. Actuals are scored afterward and tied independently to the bank ledger, including posted credits with unresolved allocation.

| Holdout | Actual | Advance estimate | Absolute error | Benchmark | Absolute error |
| --- | ---: | ---: | ---: | ---: | ---: |
| January | $1,413.60 | $1,462.35 | $48.75 | $1,430.00 | $16.40 |
| February | $4,273.99 | $4,198.62 | $75.37 | $4,000.00 | $273.99 |
| March | $3,601.66 | $3,633.99 | $32.33 | $1,413.60 | $2,188.06 |
| **Mean absolute error** | | | **$52.15** | | **$826.15** |

The benchmark was closer in January. The three observations demonstrate the backtest method on fictional input. The sample is too small to establish reliable forecast performance. The January 31 model used the fee change then announced for February 1. Its correction was published February 9 and was unavailable at the forecast origin.

## Five-minute check

1. Open the report and locate the February cash released after the allocation correction. Check that March's three held references are still visible.
2. Compare ST-201 and ST-202 in the [first allocation export](sample/allocation-v1.csv) with the [approved remittance](sample/remittance.csv) and [bank credits](sample/bank.csv). Check the same references in [release 2](sample/allocation-v2.csv).
3. Compare the [dated fee bulletins](sample/fee_bulletins.csv) and [processor activity](sample/activity.csv) at the February boundary. Find R-1101 on March 5.
4. Find the January result where the simple benchmark was closer. Check the cutoff of the February plan and the cashbook publication dates in [the result receipt](evidence/result.json).
5. Run the tests. A child-process fault leaves the first close readable, retry commits the correction, and another replay preserves the file bytes and modification time.

## Reproduce

Python 3.10 or later, standard library only. Start in this directory. Use a fresh scratch folder for each proof run.

~~~text
python -B -m unittest -v
mkdir scratch
python -B proof.py --scratch scratch --output scratch/result.json
python -B report.py --evidence scratch/result.json --output report-rebuilt.html
~~~

The verifier reads 42 pre-recorded values from [separate close controls](sample/close_controls.csv) and compares them with computed results across both releases. Manual holdout controls in proof.py check the advance estimates and dated benchmark values. [Browser checks](evidence/browser-checks.json) record offline desktop and mobile inspection.

The fictional inputs model one USD credit per reference and one sequential local writer. The process-interruption check covers a stopped writer before file replacement. Power-loss durability, FX, multiple writers, bank integrations and real bookkeeping are outside the exercise.

## Portfolio copy

My fictional portfolio demo reconciles three monthly settlement exports against processor activity, approved remittance and posted bank credits. It catches two equal-total allocation swaps and verifies that correcting them clears $2,339.70 while other credits stay on hold. It also shows how to test advance cash estimates with dated inputs, independent actuals and a simple benchmark.
