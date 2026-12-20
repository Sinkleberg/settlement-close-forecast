"""Three independent USD close controls and a time-fenced settlement forecast."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import re


SAMPLE = Path(__file__).with_name("sample")
INPUTS = (
    "activity.csv", "remittance.csv", "bank.csv", "fee_bulletins.csv",
    "forecast_windows.csv", "advance_register.csv", "cashbook.csv",
)


@dataclass(frozen=True)
class Posting:
    sale: str
    kind: str
    day: date
    cents: int


@dataclass(frozen=True)
class Credit:
    key: str
    day: date
    cents: int


@dataclass(frozen=True)
class Bulletin:
    key: str
    version: int
    published: date
    effective: date
    bps: int
    fixed: int


@dataclass(frozen=True)
class Window:
    month: str
    origin: date
    close: date


class Snapshot:
    def __init__(self, directory, release):
        if release not in (1, 2):
            raise ValueError("This demonstration has releases 1 and 2.")
        self.export = f"allocation-v{release}.csv"
        names = (*INPUTS, self.export)
        self.files = {name: (directory / name).read_bytes() for name in names}
        self.hashes = {name: sha256(data).hexdigest() for name, data in self.files.items()}

    def rows(self, name, headers):
        data = csv.DictReader(StringIO(self.files[name].decode("utf-8-sig"), newline=""))
        fields = data.fieldnames or []
        if len(fields) != len(headers) or set(fields) != set(headers):
            raise ValueError(f"{name} has unexpected or duplicate columns.")
        for row in data:
            if None in row or None in row.values():
                raise ValueError(f"{name} row {data.line_num} has an uneven column count.")
            yield data.line_num, row


def integer(value):
    if re.fullmatch(r"-?[0-9]+", value) is None:
        raise ValueError(f"Invalid integer cents or rate: {value!r}")
    return int(value)


def usd_cents(value):
    if re.fullmatch(r"[0-9]+\.[0-9]{2}", value) is None:
        raise ValueError(f"Invalid positive USD credit: {value!r}")
    dollars, cents = value.split(".")
    return 100 * int(dollars) + int(cents)


def insert(index, key, value, source):
    if not key or key in index:
        raise ValueError(f"{source} has a missing or duplicate key: {key!r}")
    index[key] = value


def load_postings(source):
    postings = {}
    captures = {}
    fees = set()
    for _, row in source.rows("activity.csv", ("event_id", "sale_id", "kind", "posted_on", "amount_cents")):
        key = row["event_id"]
        sale = row["sale_id"]
        record = Posting(sale, row["kind"], date.fromisoformat(row["posted_on"]), integer(row["amount_cents"]))
        insert(postings, key, record, "Processor activity")
        if record.kind == "capture" and record.cents > 0:
            insert(captures, sale, key, "Sale captures")
        elif record.kind in ("fee", "refund") and record.cents < 0 and sale:
            if record.kind == "fee":
                if sale in fees:
                    raise ValueError(f"Duplicate fee for sale {sale}.")
                fees.add(sale)
        else:
            raise ValueError(f"Invalid posting sign or type for {key}.")
    if fees != set(captures):
        raise ValueError("Every captured sale must have exactly one fee.")
    for key, posting in postings.items():
        capture = captures.get(posting.sale)
        if capture is None or posting.day < postings[capture].day:
            raise ValueError(f"Posting precedes or lacks its capture: {key}.")
    return postings, captures


def load_bank(source):
    credits = {}
    journal = set()
    for _, row in source.rows("bank.csv", ("journal_ref", "value_on", "settlement_memo", "credit_usd")):
        ref = row["journal_ref"]
        if not ref or ref in journal:
            raise ValueError(f"Missing or duplicate bank journal reference: {ref!r}")
        journal.add(ref)
        credit = Credit(ref, date.fromisoformat(row["value_on"]), usd_cents(row["credit_usd"]))
        if credit.cents <= 0:
            raise ValueError(f"Bank credit {ref} is not positive.")
        insert(credits, row["settlement_memo"], credit, "Bank settlement memo")
    return credits


def load_links(source, postings):
    approved = defaultdict(list)
    seen = set()
    for line, row in source.rows("remittance.csv", ("batch", "event")):
        batch, key = row["batch"], row["event"]
        if not batch or key not in postings or key in seen:
            raise ValueError(f"Remittance evidence is ambiguous on row {line}.")
        seen.add(key)
        approved[batch].append(key)
    claims = defaultdict(list)
    for line, row in source.rows(source.export, ("settlement", "posting_key")):
        batch = row["settlement"]
        if not batch:
            raise ValueError(f"{source.export} row {line} has no settlement reference.")
        claims[batch].append((line, row["posting_key"]))
    return approved, claims


def load_bulletins(source):
    entries = {}
    for _, row in source.rows("fee_bulletins.csv", (
        "bulletin", "version", "published_on", "effective_on", "rate_bps", "fixed_cents",
    )):
        bulletin = Bulletin(
            row["bulletin"], integer(row["version"]), date.fromisoformat(row["published_on"]),
            date.fromisoformat(row["effective_on"]), integer(row["rate_bps"]), integer(row["fixed_cents"]),
        )
        if not bulletin.key or bulletin.version < 1 or not 0 <= bulletin.bps <= 10_000 or bulletin.fixed < 0:
            raise ValueError(f"Invalid fee bulletin {bulletin.key}.")
        insert(entries, (bulletin.key, bulletin.version), bulletin, "Fee bulletins")
    return sorted(entries.values(), key=lambda b: (b.key, b.version))


def load_windows(source):
    windows = []
    for _, row in source.rows("forecast_windows.csv", ("month", "forecast_origin", "close_on")):
        window = Window(row["month"], date.fromisoformat(row["forecast_origin"]), date.fromisoformat(row["close_on"]))
        month_start = window.close.replace(day=1)
        if (window.month != window.close.isoformat()[:7]
                or (window.close + timedelta(days=1)).day != 1
                or window.origin != month_start - timedelta(days=1)
                or (windows and window.origin != windows[-1].close)):
            raise ValueError("Close windows must be consecutive whole months with a pre-month forecast origin.")
        windows.append(window)
    if not windows:
        raise ValueError("No close windows supplied.")
    return windows


def fee_for(cents, activity_day, known_at, bulletins):
    known = {}
    for bulletin in bulletins:
        if bulletin.published <= known_at:
            known[bulletin.key] = bulletin
    eligible = [entry for entry in known.values() if entry.effective <= activity_day]
    if not eligible:
        raise ValueError(f"No known fee bulletin for {activity_day} at {known_at}.")
    latest = max(entry.effective for entry in eligible)
    winners = [entry for entry in eligible if entry.effective == latest]
    if len(winners) != 1:
        raise ValueError(f"Ambiguous fee effective date {latest}.")
    winner = winners[0]
    # Positive USD values round once, per transaction, half up.
    return (cents * winner.bps + 5_000) // 10_000 + winner.fixed, winner


def check_fees(postings, captures, bulletins, cutoff):
    checked = {}
    for key, fee in postings.items():
        if fee.kind != "fee" or fee.day > cutoff:
            continue
        capture_key = captures[fee.sale]
        capture = postings[capture_key]
        expected, bulletin = fee_for(capture.cents, capture.day, cutoff, bulletins)
        checked[key] = {
            "fee_event": key, "capture_event": capture_key, "sale": fee.sale,
            "activity_date": capture.day.isoformat(), "fee_posted_date": fee.day.isoformat(),
            "basis_points": bulletin.bps, "fixed_cents": bulletin.fixed,
            "bulletin": f"{bulletin.key} v{bulletin.version}",
            "effective_on": bulletin.effective.isoformat(),
            "expected_cents": expected, "actual_cents": -fee.cents,
        }
    return checked


def inspect_allocations(postings, bank, approved, claims, checked_fees, cutoff):
    all_claims = Counter(key for entries in claims.values() for _, key in entries if key)
    matched_cash = held_cash = processor_hold = pending = 0
    exceptions = []
    for batch, keys in approved.items():
        visible = [key for key in keys if postings[key].day <= cutoff]
        if not visible:
            continue
        expected_cents = sum(postings[key].cents for key in visible)
        credit = bank.get(batch)
        if credit is None or credit.day > cutoff:
            if len(visible) == len(keys):
                pending += expected_cents
            continue
        rows = claims.get(batch, [])
        claimed = [key for _, key in rows if key]
        claimed_keys = set(claimed)
        missing = sorted(set(keys) - claimed_keys)
        unexpected = sorted(claimed_keys - set(keys))
        duplicates = sorted(key for key in claimed_keys if all_claims[key] > 1)
        bad_fees = sorted(
            key for key in visible if key in checked_fees
            and checked_fees[key]["expected_cents"] != checked_fees[key]["actual_cents"]
        )
        reasons = []
        if missing or unexpected:
            reasons.append("allocation-key-mismatch")
        if duplicates:
            reasons.append("duplicate-posting-key")
        if len(rows) != len(claimed):
            reasons.append("blank-posting-key")
        if len(visible) != len(keys):
            reasons.append("posting-after-cutoff")
        if credit.cents != expected_cents:
            reasons.append("bank-total-mismatch")
        if bad_fees:
            reasons.append("fee-bulletin-variance")
        if reasons:
            held_cash += credit.cents
            processor_hold += expected_cents
            exceptions.append({
                "batch": batch, "bank_reference": credit.key, "bank_date": credit.day.isoformat(),
                "bank_cents": credit.cents, "approved_cents": expected_cents,
                "claimed_cents": sum(postings[key].cents for key in claimed if key in postings),
                "approved_keys": sorted(keys), "claim_rows": [
                    {"line": line, "event": key} for line, key in rows
                ], "missing_keys": missing, "unexpected_keys": unexpected, "duplicate_keys": duplicates,
                "fee_variances": bad_fees, "reasons": reasons,
            })
        else:
            matched_cash += credit.cents
    for batch, credit in bank.items():
        if credit.day > cutoff:
            continue
        if batch not in approved or not any(postings[key].day <= cutoff for key in approved[batch]):
            held_cash += credit.cents
            exceptions.append({
                "batch": batch, "bank_reference": credit.key, "bank_date": credit.day.isoformat(),
                "bank_cents": credit.cents,
                "reasons": ["unlinked-bank-credit" if batch not in approved else "no-postings-at-cutoff"],
            })
    return matched_cash, held_cash, processor_hold, pending, exceptions


def reconcile(source, windows, postings, captures, bank, bulletins):
    approved, claims = load_links(source, postings)
    reports = []
    previous_total = closing = 0
    for window in windows:
        fees = check_fees(postings, captures, bulletins, window.close)
        visible = inspect_allocations(postings, bank, approved, claims, fees, window.close)
        matched_cash, held_cash, processor_hold, pending, exceptions = visible
        period_postings = [item for item in postings.values() if window.origin < item.day <= window.close]
        movement = {
            kind: sum(item.cents for item in period_postings if item.kind == kind)
            for kind in ("capture", "fee", "refund")
        }
        posted = sum(credit.cents for credit in bank.values() if window.origin < credit.day <= window.close)
        released = matched_cash - previous_total
        opening = closing
        closing = opening + sum(movement.values()) - released
        previous_total = matched_cash
        cumulative_posted = sum(credit.cents for credit in bank.values() if credit.day <= window.close)
        if matched_cash + held_cash != cumulative_posted:
            raise ValueError(f"Bank control does not balance at {window.close}.")
        reports.append({
            "month": window.month, "close_on": window.close.isoformat(), "opening_cents": opening,
            "activity_cents": sum(movement.values()), "posted_cents": posted, "released_cents": released,
            "closing_cents": closing, "bank_hold_cents": held_cash, "pending_cents": pending,
            "unassigned_cents": closing - processor_hold - pending, "movement": movement,
            "exceptions": exceptions,
            "fee_checks": [
                check for key, check in fees.items() if window.origin < postings[key].day <= window.close
            ],
            "cross_period_refunds": [{
                "event": key, "sale": refund.sale, "refund_cents": refund.cents,
                "capture_on": postings[captures[refund.sale]].day.isoformat(), "refund_on": refund.day.isoformat(),
            } for key, refund in postings.items() if refund.kind == "refund"
                and window.origin < refund.day <= window.close
                and postings[captures[refund.sale]].day <= window.origin],
        })
    return reports


def advance_estimates(source, windows, bulletins):
    plan = {}
    for _, row in source.rows("advance_register.csv", (
        "plan_id", "known_on", "fee_activity_date", "cash_due_on", "gross_cents", "notified_refund_cents",
    )):
        known, activity, due = (date.fromisoformat(row[field]) for field in
                                ("known_on", "fee_activity_date", "cash_due_on"))
        gross, refund = (integer(row[field]) for field in ("gross_cents", "notified_refund_cents"))
        if activity > due or not 0 <= refund <= gross:
            raise ValueError(f"Invalid advance register row {row['plan_id']}.")
        insert(plan, row["plan_id"], (known, activity, due, gross, refund), "Advance register")
    estimates = []
    for window in windows:
        expected = []
        later = 0
        for key, (known, activity, due, gross, refund) in plan.items():
            if not window.origin < due <= window.close:
                continue
            if known > window.origin:
                later += 1
                continue
            fee, bulletin = fee_for(gross, activity, window.origin, bulletins)
            expected.append({
                "plan_id": key, "known_on": known.isoformat(), "activity_on": activity.isoformat(),
                "due_on": due.isoformat(), "gross_cents": gross, "fee_cents": fee, "refund_cents": refund,
                "net_cents": gross - fee - refund, "bulletin": f"{bulletin.key} v{bulletin.version}",
            })
        if not expected:
            raise ValueError(f"No advance register rows visible as of {window.origin}.")
        estimates.append({"month": window.month, "origin": window.origin.isoformat(), "plan": expected,
                          "later_rows_excluded": later, "estimate_cents": sum(row["net_cents"] for row in expected)})
    return estimates


def score_forecast(source, windows, estimates, bank):
    cashbook = {}
    for _, row in source.rows("cashbook.csv", ("period", "available_on", "posted_receipts_cents")):
        month, available = row["period"], date.fromisoformat(row["available_on"])
        if re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month) is None or available.isoformat()[:7] <= month:
            raise ValueError(f"Invalid or early cashbook entry for {month}.")
        insert(cashbook, month, (available, integer(row["posted_receipts_cents"])), "Independent cashbook")
    for window, estimate in zip(windows, estimates, strict=True):
        actual_available, actual = cashbook[window.month]
        posted = sum(credit.cents for credit in bank.values() if window.origin < credit.day <= window.close)
        if actual != posted:
            raise ValueError(f"Independent cashbook and bank credits differ for {window.month}.")
        visible = [month for month, (available, _) in cashbook.items()
                   if month < window.month and available <= window.origin]
        if not visible:
            raise ValueError(f"No prior cashbook known by {window.origin}.")
        baseline_month = max(visible)
        baseline = cashbook[baseline_month][1]
        estimate.update({
            "actual_cents": actual, "actual_available_on": actual_available.isoformat(),
            "benchmark_month": baseline_month, "benchmark_cents": baseline,
            "error_cents": estimate["estimate_cents"] - actual, "benchmark_error_cents": baseline - actual,
        })
    count = len(estimates)
    return {
        "periods": estimates, "n": count,
        "plan_mae_cents": (sum(abs(row["error_cents"]) for row in estimates) + count // 2) // count,
        "benchmark_mae_cents": (sum(abs(row["benchmark_error_cents"]) for row in estimates) + count // 2) // count,
    }


def analyze(source):
    postings, captures = load_postings(source)
    bank = load_bank(source)
    bulletins = load_bulletins(source)
    windows = load_windows(source)
    estimates = advance_estimates(source, windows, bulletins)
    return {
        "closes": reconcile(source, windows, postings, captures, bank, bulletins),
        "forecast": score_forecast(source, windows, estimates, bank),
    }


def json_bytes(record):
    return (json.dumps(record, sort_keys=True, indent=2) + "\n").encode("utf-8")


def apply_release(state, source_dir, release, fault=False):
    pending = state.with_name(f".{state.name}.pending")
    # The demonstration has one writer. Different files on the same volume are used
    # so an interrupted write never truncates the live state.
    previous = state.read_bytes() if state.exists() else None
    current = json.loads(previous) if previous is not None else None
    source = Snapshot(source_dir, release)
    if current and release == current["release"]:
        if current["input_sha256"] != source.hashes:
            raise ValueError("Previously committed release has different input bytes.")
        return "already-applied"
    last = current["release"] if current else 0
    if release != last + 1:
        raise ValueError("Cannot skip a release or replay an older release.")
    if current and any(current["input_sha256"][name] != source.hashes[name] for name in INPUTS):
        raise ValueError("This correction may change the allocation export only.")
    record = {
        "release": release, "input_sha256": source.hashes,
        "previous_sha256": sha256(previous).hexdigest() if previous is not None else None,
        "result": analyze(source),
    }
    with pending.open("wb") as target:
        target.write(json_bytes(record))
        target.flush()
        os.fsync(target.fileno())
        if fault:
            print("Staged and flushed; live close has not been replaced.", flush=True)
            os._exit(74)
    os.replace(pending, state)
    return "committed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, default=SAMPLE)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("release", type=int, choices=(1, 2))
    parser.add_argument("--fault-before-replace", action="store_true")
    args = parser.parse_args()
    try:
        outcome = apply_release(args.state, args.sample, args.release, args.fault_before_replace)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(outcome)


if __name__ == "__main__":
    main()
