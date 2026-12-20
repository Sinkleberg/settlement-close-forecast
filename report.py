"""Render a self-contained buyer report from the verified evidence JSON."""

import argparse
from datetime import date
from html import escape
import json
from pathlib import Path
from string import Template


ROOT = Path(__file__).parent
FIELDS = (
    ("Opening processor balance", "opening_cents", ""),
    ("Net processor activity", "activity_cents", ""),
    ("Bank credits posted", "posted_cents", ""),
    ("Verified cash released", "released_cents", "verified"),
    ("Ending processor balance", "closing_cents", "ending"),
)


def usd(cents):
    whole, fraction = divmod(abs(cents), 100)
    return f"{'−' if cents < 0 else ''}${whole:,}.{fraction:02}"


def close_cells(closes):
    return "\n".join(
        f'<tr class="{style}"><th scope="row">{label}</th>'
        + "".join(f"<td>{usd(close[key])}</td>" for close in closes)
        + "</tr>"
        for label, key, style in FIELDS
    )


def forecast_cells(forecast):
    ceiling = max(row["actual_cents"] for row in forecast["periods"])
    cells = []
    for row in forecast["periods"]:
        month = date.fromisoformat(row["month"] + "-01").strftime("%b")
        bars = "".join(
            f'<span class="bar {kind}" style="--width:{row[key] * 100 / ceiling:.2f}%"></span>'
            for kind, key in (("actual", "actual_cents"), ("advance", "estimate_cents"))
        )
        cells.append(f"""<tr><th scope="row">{month}<span class="bars" aria-hidden="true">{bars}</span></th>
          <td>{usd(row['actual_cents'])}</td><td>{usd(row['estimate_cents'])}</td>
          <td>{usd(abs(row['error_cents']))}</td><td>{usd(abs(row['benchmark_error_cents']))}</td></tr>""")
    return "\n".join(cells)


def render(proof):
    closes = proof["corrected"]["closes"]
    feb_before = proof["baseline"]["closes"][1]
    feb_after, march = closes[1:]
    forecast = proof["corrected"]["forecast"]
    released = feb_after["released_cents"] - feb_before["released_cents"]
    record = {entry["sale"]: entry for entry in feb_after["fee_checks"]}
    fee_before, fee_after = (record[sale] for sale in ("S-2203", "S-2204"))
    refund, = march["cross_period_refunds"]
    duplicate, missing, unlinked = march["exceptions"]
    template = Template((ROOT / "report.in.html").read_text(encoding="utf-8"))
    return template.substitute(
        styles=(ROOT / "report.css").read_text(encoding="utf-8"),
        release_delta=usd(released), bank_hold=usd(march["bank_hold_cents"]),
        plan_mae=usd(forecast["plan_mae_cents"]), benchmark_mae=usd(forecast["benchmark_mae_cents"]),
        close_rows=close_cells(closes), forecast_rows=forecast_cells(forecast),
        feb_posted=usd(feb_before["posted_cents"]), feb_before=usd(feb_before["released_cents"]),
        feb_after=usd(feb_after["released_cents"]), pending=usd(march["pending_cents"]),
        fee_before=usd(fee_before["actual_cents"]), fee_after=usd(fee_after["actual_cents"]),
        refund=usd(-refund["refund_cents"]), refund_id=escape(refund["event"]),
        duplicate=usd(duplicate["bank_cents"]), missing=usd(missing["bank_cents"]),
        unlinked=usd(unlinked["bank_cents"]), controls=proof["controls"]["monthly_value_checks"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", default=ROOT / "evidence/result.json", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    proof = json.loads(args.evidence.read_text(encoding="utf-8"))
    args.output.write_text(render(proof), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
