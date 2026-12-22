#!/usr/bin/env python3
"""TicketLens ingest: load the assistant's outputs into SQLite.

Reads the two things the Privacy-First AI Support Assistant (project
#2) produces:

  * audit.log -- one JSON line per ticket processed. Counts and
    decisions only; the assistant never logs ticket text or any
    value its privacy filter removed.
  * batch_report.csv -- one row per ticket from a batch run:
    file, urgency, category, review_needed, redactions_total,
    one_line_summary.

and loads them into the schema in schema.sql (tickets + redactions).

Re-running ingest over the same files is safe: rows are inserted
with INSERT OR IGNORE against unique indexes, so a ticket is never
counted twice. Malformed audit lines are skipped and counted, never
fatal -- one bad line in a month's log should not lose the month.
Every file ingested is also recorded in the ingest_runs table
(lines read, loaded, duplicates, malformed), which is where the
report's data-quality section gets its figures.

Usage:
    python ingest.py audit.log
    python ingest.py audit.log batch_report.csv --db tickets.db
"""

import argparse
import csv
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = Path(__file__).parent / "schema.sql"
DEFAULT_DB = "tickets.db"


def connect(db_path: str = DEFAULT_DB) -> sqlite3.Connection:
    """Open the database, creating it and applying the schema."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    return conn


def _day_of(timestamp: str) -> str:
    """The YYYY-MM-DD day of an ISO timestamp (best effort)."""
    try:
        return datetime.fromisoformat(timestamp).date().isoformat()
    except (ValueError, TypeError):
        return str(timestamp)[:10]


def _insert_ticket(conn, **fields) -> int | None:
    """Insert one ticket row; return its id, or None if a duplicate."""
    columns = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    cur = conn.execute(
        f"INSERT OR IGNORE INTO tickets ({columns}) VALUES ({marks})",
        tuple(fields.values()),
    )
    return cur.lastrowid if cur.rowcount else None


def _record_run(conn, path: Path, source_kind: str, lines_read: int,
                stats: dict) -> None:
    """Write one ingest_runs row, so the report's data-quality
    section can say what ingest actually saw (see schema.sql)."""
    conn.execute(
        "INSERT INTO ingest_runs (ran_at, source_file, source_kind,"
        " lines_read, loaded, duplicates, malformed)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(timespec="seconds"),
         path.name, source_kind, lines_read,
         stats["loaded"], stats["duplicates"], stats["malformed"]),
    )


def ingest_audit_log(conn, path: Path) -> dict:
    """Load one audit.log file. Returns load/skip/duplicate counts."""
    stats = {"loaded": 0, "duplicates": 0, "malformed": 0}
    lines_read = 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            lines_read += 1
            try:
                record = json.loads(line)
                timestamp = record["timestamp"]
                redactions = record.get("redactions") or {}
                ticket_id = _insert_ticket(
                    conn,
                    timestamp=timestamp,
                    day=_day_of(timestamp),
                    command=record["command"],
                    mode=record.get("mode"),
                    urgency=record["urgency"],
                    category=record["category"],
                    review_needed=1 if record["review_needed"] else 0,
                    source_file=record.get("file"),
                    source_kind="audit",
                    redactions_total=sum(redactions.values()),
                )
            except (json.JSONDecodeError, KeyError, TypeError,
                    AttributeError):
                stats["malformed"] += 1
                continue
            if ticket_id is None:
                stats["duplicates"] += 1
                continue
            conn.executemany(
                "INSERT INTO redactions (ticket_id, pii_type, count)"
                " VALUES (?, ?, ?)",
                [(ticket_id, pii_type, n)
                 for pii_type, n in redactions.items() if n],
            )
            stats["loaded"] += 1
    _record_run(conn, path, "audit", lines_read, stats)
    return stats


def ingest_batch_csv(conn, path: Path) -> dict:
    """Load one batch_report.csv file. Returns load/skip counts."""
    stats = {"loaded": 0, "duplicates": 0, "malformed": 0}
    lines_read = 0
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            lines_read += 1
            try:
                ticket_id = _insert_ticket(
                    conn,
                    timestamp=None,
                    day=None,
                    command="batch",
                    mode=None,
                    urgency=row["urgency"],
                    category=row["category"],
                    review_needed=1 if row["review_needed"] == "yes" else 0,
                    source_file=row["file"],
                    source_kind="batch",
                    redactions_total=int(row["redactions_total"]),
                    one_line_summary=row["one_line_summary"],
                )
            except (KeyError, TypeError, ValueError):
                stats["malformed"] += 1
                continue
            if ticket_id is None:
                stats["duplicates"] += 1
            else:
                stats["loaded"] += 1
    _record_run(conn, path, "batch", lines_read, stats)
    return stats


def ingest_path(conn, path: Path) -> dict:
    """Load one file, choosing the parser by its suffix."""
    if path.suffix == ".csv":
        return ingest_batch_csv(conn, path)
    return ingest_audit_log(conn, path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Load assistant audit logs and batch reports "
                    "into the TicketLens database.")
    parser.add_argument("paths", nargs="+",
                        help="audit.log and/or batch_report.csv files")
    parser.add_argument("--db", default=DEFAULT_DB,
                        help=f"database file (default: {DEFAULT_DB})")
    args = parser.parse_args(argv)

    conn = connect(args.db)
    totals = {"loaded": 0, "duplicates": 0, "malformed": 0}
    for name in args.paths:
        path = Path(name)
        if not path.is_file():
            print(f"Error: '{name}' is not a file.", file=sys.stderr)
            conn.close()
            return 2
        stats = ingest_path(conn, path)
        conn.commit()
        print(f"{path.name}: {stats['loaded']} loaded, "
              f"{stats['duplicates']} duplicates ignored, "
              f"{stats['malformed']} malformed skipped")
        for key in totals:
            totals[key] += stats[key]
    conn.close()
    print(f"Database: {args.db} ({totals['loaded']} new tickets)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
