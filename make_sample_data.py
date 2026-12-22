#!/usr/bin/env python3
"""Fabricate sample inputs for TicketLens.

Writes, into sample_data/:

  * audit.log -- a few weeks of audit lines in exactly the format
    the Privacy-First AI Support Assistant writes (one JSON object
    per ticket: timestamp, command, mode, file, redactions,
    urgency, category, review_needed).
  * batch_report.csv -- one batch report in the assistant's real
    column layout.

Everything is synthetic. The audit format never contains ticket text
or removed values by design, so there is no personal data in here
to fake carefully -- just plausible counts and categories. The
generator is seeded, so re-running it produces the same data and
the same report.

Usage:
    python make_sample_data.py            # writes sample_data/
    python make_sample_data.py --days 14 --per-day 6
"""

import argparse
import csv
import json
import random
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

OUT_DIR = Path(__file__).parent / "sample_data"

# (category, weight, typical urgencies)
CATEGORIES = [
    ("Billing", 30, ["MEDIUM", "MEDIUM", "LOW"]),
    ("Delivery", 25, ["MEDIUM", "LOW", "MEDIUM"]),
    ("Account access", 20, ["LOW", "MEDIUM", "LOW"]),
    ("Fraud", 12, ["HIGH", "HIGH", "MEDIUM"]),
    ("General", 13, ["LOW", "LOW", "MEDIUM"]),
]
COMMANDS = ["triage", "triage", "summarise", "draft", "batch"]
# The types the assistant's privacy filter reports, with rough
# frequencies -- nearly every ticket has an email and a name in it;
# card numbers are rarer and matter more.
PII_TYPES = [
    ("email", 45), ("name", 40), ("phone", 25), ("postcode", 20),
    ("card", 8), ("sort_code", 7), ("nhs", 4), ("ip_address", 5),
    ("ni_number", 3),
]


def _redactions(rng: random.Random) -> dict:
    picked = {}
    for pii_type, weight in PII_TYPES:
        if rng.random() * 100 < weight:
            picked[pii_type] = rng.choice([1, 1, 1, 2])
    return picked


def _make_record(rng: random.Random, day, category: str,
                 urgencies: list[str], ticket_no: int) -> dict:
    stamp = datetime.combine(
        day, time(rng.randint(8, 17), rng.randint(0, 59),
                  rng.randint(0, 59)), tzinfo=timezone.utc)
    return {
        "timestamp": stamp.isoformat(timespec="seconds"),
        "command": rng.choice(COMMANDS),
        "mode": rng.choices(["real", "demo"], weights=[55, 45])[0],
        "file": f"ticket-{ticket_no}.txt",
        "redactions": _redactions(rng),
        "urgency": rng.choice(urgencies),
        "category": category,
        # Roughly one ticket in six needs a human -- more often
        # when the signals conflict (fraud, medium).
        "review_needed": rng.random() < (
            0.3 if category == "Fraud" else 0.14),
    }


def make_audit_lines(rng: random.Random, days: int,
                     per_day: int) -> list[dict]:
    records = []
    today = datetime.now(timezone.utc).date()
    ticket_no = 1000
    fraud_urgencies = next(u for c, _w, u in CATEGORIES if c == "Fraud")
    for back in range(days - 1, -1, -1):
        day = today - timedelta(days=back)
        count = max(1, round(per_day * rng.uniform(0.6, 1.4)))
        for _ in range(count):
            ticket_no += rng.randint(1, 9)
            category, _w, urgencies = rng.choices(
                CATEGORIES,
                weights=[w for _c, w, _u in CATEGORIES])[0]
            records.append(_make_record(rng, day, category,
                                        urgencies, ticket_no))
        if back < 5:
            # A fraud problem lands in the last few days: two extra
            # fraud tickets a day, on top of the normal mix, so the
            # category trend in the report has a spike to show.
            for _ in range(2):
                ticket_no += rng.randint(1, 9)
                records.append(_make_record(rng, day, "Fraud",
                                            fraud_urgencies,
                                            ticket_no))
    records.sort(key=lambda r: r["timestamp"])
    return records


BATCH_ROWS = [
    ("ticket-0901.txt", "HIGH", "Fraud", "no", 9),
    ("ticket-0902.txt", "MEDIUM", "Billing", "no", 4),
    ("ticket-0903.txt", "LOW", "Account access", "no", 3),
    ("ticket-0904.txt", "MEDIUM", "Delivery", "yes", 5),
    ("ticket-0905.txt", "HIGH", "Fraud", "yes", 11),
    ("ticket-0906.txt", "LOW", "General", "no", 2),
    ("ticket-0907.txt", "MEDIUM", "Billing", "no", 6),
    ("ticket-0908.txt", "LOW", "Delivery", "no", 3),
    ("ticket-0909.txt", "MEDIUM", "Account access", "yes", 4),
    ("ticket-0910.txt", "LOW", "General", "no", 1),
    ("ticket-0911.txt", "MEDIUM", "Delivery", "no", 4),
    ("ticket-0912.txt", "HIGH", "Billing", "no", 7),
    ("ticket-0913.txt", "LOW", "Account access", "no", 2),
    ("ticket-0914.txt", "MEDIUM", "Fraud", "yes", 8),
]
SUMMARIES = {
    "Fraud": "Customer reports a payment they do not recognise and "
             "asks for the card to be stopped.",
    "Billing": "Customer queries a charge and asks what it relates to.",
    "Account access": "Customer cannot sign in and asks for help "
                      "getting back into the account.",
    "Delivery": "Customer is chasing an order that has not arrived "
                "when expected.",
    "General": "Customer asks a general question about their account.",
}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate synthetic audit.log and batch_report.csv "
                    "sample data for TicketLens.")
    parser.add_argument("--days", type=int, default=28,
                        help="days of audit history (default: 28)")
    parser.add_argument("--per-day", type=int, default=8,
                        help="average tickets per day (default: 8)")
    args = parser.parse_args(argv)

    rng = random.Random(42)
    records = make_audit_lines(rng, args.days, args.per_day)

    OUT_DIR.mkdir(exist_ok=True)
    audit_path = OUT_DIR / "audit.log"
    with open(audit_path, "w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record) + "\n")

    csv_path = OUT_DIR / "batch_report.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["file", "urgency", "category", "review_needed",
                         "redactions_total", "one_line_summary"])
        for name, urgency, category, review, total in BATCH_ROWS:
            writer.writerow([name, urgency, category, review, total,
                             SUMMARIES[category]])

    print(f"Wrote {audit_path} ({len(records)} audit lines)")
    print(f"Wrote {csv_path} ({len(BATCH_ROWS)} batch rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
