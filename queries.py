#!/usr/bin/env python3
"""TicketLens queries: the questions a support manager asks, in SQL.

Every query here is parameterised -- values are passed to SQLite as
bound parameters (? placeholders), never glued into the SQL string.
That is not a style choice: it is what stops a ticket category like
    Fraud'; DROP TABLE tickets;--
from being run as code. It is treated as data, matches nothing, and
the table is still there afterwards. test_analytics.py proves it.

Day ranges are measured back from the most recent day in the data
rather than from today, so a report on last month's log still means
"the last 30 days of data" instead of coming back empty. Batch rows
carry no date, so they are always included in period counts --
leaving them out would understate the volumes, and the report's
per-type note covers what batch data cannot break down.

Usage:
    python queries.py by-category
    python queries.py by-urgency --days 30
    python queries.py redactions-by-type
    python queries.py review-queue
    python queries.py busiest-days
    python queries.py mode-split
    python queries.py category-trend
    python queries.py rolling-average
    python queries.py weekly-change
    python queries.py top-redactions
    python queries.py review-ageing
"""

import argparse
import sqlite3
import sys

from ingest import connect


def latest_day(conn) -> str | None:
    """The most recent day present in the data (audit rows only)."""
    row = conn.execute("SELECT MAX(day) AS d FROM tickets").fetchone()
    return row["d"]


def _window(conn, days: int | None) -> tuple[str, tuple]:
    """SQL fragment + params limiting rows to the last `days` days
    of data. Empty fragment when days is None (all data)."""
    if days is None:
        return "", ()
    return (" AND (day IS NULL OR day >= date(?, ?))",
            (latest_day(conn), f"-{days - 1} days"))


def data_range(conn) -> tuple[str | None, str | None]:
    """(first day, last day) across audit-logged tickets."""
    row = conn.execute(
        "SELECT MIN(day) AS first, MAX(day) AS last FROM tickets"
    ).fetchone()
    return row["first"], row["last"]


def total_tickets(conn, days: int | None = None) -> int:
    where, params = _window(conn, days)
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM tickets WHERE 1 = 1{where}", params
    ).fetchone()
    return row["n"]


def total_redactions(conn, days: int | None = None) -> int:
    """Total items of personal data the filter removed."""
    where, params = _window(conn, days)
    row = conn.execute(
        "SELECT COALESCE(SUM(redactions_total), 0) AS n FROM tickets"
        f" WHERE 1 = 1{where}", params,
    ).fetchone()
    return row["n"]


def tickets_by_category(conn, days: int | None = None) -> list:
    where, params = _window(conn, days)
    return conn.execute(
        "SELECT category, COUNT(*) AS n FROM tickets"
        f" WHERE 1 = 1{where} GROUP BY category ORDER BY n DESC, category",
        params,
    ).fetchall()


def tickets_by_urgency(conn, days: int | None = None) -> list:
    where, params = _window(conn, days)
    return conn.execute(
        "SELECT urgency, COUNT(*) AS n FROM tickets"
        f" WHERE 1 = 1{where}"
        " GROUP BY urgency"
        " ORDER BY CASE urgency WHEN 'HIGH' THEN 0"
        " WHEN 'MEDIUM' THEN 1 ELSE 2 END",
        params,
    ).fetchall()


def count_for_category(conn, category: str) -> int:
    """Tickets in one category. The category is a bound parameter --
    this is the function the injection test leans on."""
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM tickets WHERE category = ?",
        (category,),
    ).fetchone()
    return row["n"]


def redactions_by_type(conn) -> list:
    """Per-type totals, joined from the redactions table.

    Audit-logged tickets only -- batch reports carry a total, not a
    breakdown (see schema.sql)."""
    return conn.execute(
        "SELECT r.pii_type, SUM(r.count) AS n"
        " FROM redactions r JOIN tickets t ON t.id = r.ticket_id"
        " GROUP BY r.pii_type ORDER BY n DESC, r.pii_type"
    ).fetchall()


def review_queue(conn) -> list:
    """Tickets flagged for a human, most urgent first."""
    return conn.execute(
        "SELECT * FROM review_queue"
        " ORDER BY CASE urgency WHEN 'HIGH' THEN 0"
        " WHEN 'MEDIUM' THEN 1 ELSE 2 END, day"
    ).fetchall()


def review_queue_count(conn) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM review_queue").fetchone()
    return row["n"]


def busiest_days(conn, limit: int = 5) -> list:
    return conn.execute(
        "SELECT day, COUNT(*) AS n FROM tickets WHERE day IS NOT NULL"
        " GROUP BY day ORDER BY n DESC, day LIMIT ?",
        (limit,),
    ).fetchall()


def mode_split(conn) -> list:
    """Demo vs real runs (audit-logged tickets only)."""
    return conn.execute(
        "SELECT mode, COUNT(*) AS n FROM tickets"
        " WHERE mode IS NOT NULL GROUP BY mode ORDER BY n DESC"
    ).fetchall()


def category_trend(conn) -> list:
    """Per category: tickets in the last 7 days of data vs the 7
    days before that, and the change. This is how a spike in one
    kind of problem shows up before it becomes a flood."""
    last = latest_day(conn)
    if last is None:
        return []
    return conn.execute(
        "SELECT category,"
        " SUM(CASE WHEN day >= date(?, '-6 days') THEN 1 ELSE 0 END)"
        "   AS last_7,"
        " SUM(CASE WHEN day < date(?, '-6 days')"
        "          AND day >= date(?, '-13 days') THEN 1 ELSE 0 END)"
        "   AS prev_7"
        " FROM tickets WHERE day IS NOT NULL"
        " GROUP BY category ORDER BY last_7 DESC, category",
        (last, last, last),
    ).fetchall()


def rolling_average(conn, window: int = 7) -> list:
    """Tickets per day with a trailing rolling average.

    A recursive CTE first builds the calendar between the first and
    last day in the data, so quiet days count as zero instead of
    vanishing -- a rolling average over only-the-busy-days would
    flatter the numbers. The window function then averages each day
    with the `window - 1` days before it: every row keeps its own
    value AND gains an aggregate over its neighbourhood, which is
    the thing plain GROUP BY cannot do.
    """
    return conn.execute(
        "WITH RECURSIVE calendar(day) AS ("
        "  SELECT MIN(day) FROM tickets WHERE day IS NOT NULL"
        "  UNION ALL"
        "  SELECT date(day, '+1 day') FROM calendar"
        "  WHERE day < (SELECT MAX(day) FROM tickets"
        "               WHERE day IS NOT NULL)"
        "), daily AS ("
        "  SELECT c.day AS day, COUNT(t.id) AS n"
        "  FROM calendar c"
        "  LEFT JOIN tickets t ON t.day = c.day"
        "  GROUP BY c.day"
        ")"
        " SELECT day, n,"
        " ROUND(AVG(n) OVER (ORDER BY day"
        "   ROWS BETWEEN ? PRECEDING AND CURRENT ROW), 2)"
        "   AS rolling_avg"
        " FROM daily ORDER BY day",
        (window - 1,),
    ).fetchall()


def category_week_change(conn) -> list:
    """Tickets per category per week, with the change from the
    previous week, via LAG.

    Weeks are strftime's %W (Monday-first week of year). LAG reaches
    back to the previous week *that category appears in* -- if a
    category goes quiet for a week and returns, the comparison is
    against its last active week, and the week labels in the output
    make that visible rather than hiding it.
    """
    return conn.execute(
        "WITH weekly AS ("
        "  SELECT category, strftime('%Y-%W', day) AS week,"
        "         COUNT(*) AS n"
        "  FROM tickets WHERE day IS NOT NULL"
        "  GROUP BY category, week"
        "), with_prev AS ("
        "  SELECT category, week, n,"
        "         LAG(n) OVER (PARTITION BY category"
        "                      ORDER BY week) AS prev_n"
        "  FROM weekly"
        ")"
        " SELECT category, week, n, prev_n,"
        "        n - prev_n AS change"
        " FROM with_prev ORDER BY category, week"
    ).fetchall()


def top_redaction_types(conn, limit: int = 5) -> list:
    """The most common types of personal data removed, ranked.

    RANK() gives tied types the same rank (and skips the ranks the
    tie used up) -- two types tied at 4th are both 4th, and the next
    is 6th, which is the honest way to present a league table.
    Audit-logged tickets only, like redactions_by_type.
    """
    return conn.execute(
        "WITH totals AS ("
        "  SELECT pii_type, SUM(count) AS n FROM redactions"
        "  GROUP BY pii_type"
        "), ranked AS ("
        "  SELECT pii_type, n,"
        "         RANK() OVER (ORDER BY n DESC) AS rnk"
        "  FROM totals"
        ")"
        " SELECT pii_type, n, rnk FROM ranked"
        " ORDER BY rnk, pii_type LIMIT ?",
        (limit,),
    ).fetchall()


def review_queue_ageing(conn) -> list:
    """Review-queue tickets by age bucket, oldest bucket first.
    (The bucketing itself lives in the review_queue_ageing view.)"""
    return conn.execute(
        "SELECT age_bucket, tickets FROM review_queue_ageing"
        " ORDER BY CASE age_bucket WHEN '15+ days' THEN 0"
        " WHEN '8-14 days' THEN 1 WHEN '4-7 days' THEN 2"
        " WHEN '0-3 days' THEN 3 ELSE 4 END"
    ).fetchall()


def data_quality(conn) -> dict:
    """The numbers behind the report's data-quality section.

    Ingest figures come from the ingest_runs table ingest.py writes
    (summed over every recorded run). The consistency check counts
    redactions rows whose ticket is missing -- an orphan would mean
    the join behind redactions-by-type silently drops data, so the
    report states the count rather than assuming it. Foreign keys
    should make it impossible; checking anyway is the point.
    """
    runs = conn.execute(
        "SELECT COALESCE(SUM(lines_read), 0) AS lines_read,"
        " COALESCE(SUM(loaded), 0) AS loaded,"
        " COALESCE(SUM(duplicates), 0) AS duplicates,"
        " COALESCE(SUM(malformed), 0) AS malformed,"
        " COUNT(*) AS runs"
        " FROM ingest_runs"
    ).fetchone()
    orphans = conn.execute(
        "SELECT COUNT(*) AS n FROM redactions r"
        " LEFT JOIN tickets t ON t.id = r.ticket_id"
        " WHERE t.id IS NULL"
    ).fetchone()["n"]
    by_source = {row["source_kind"]: row["n"] for row in conn.execute(
        "SELECT source_kind, COUNT(*) AS n FROM tickets"
        " GROUP BY source_kind"
    )}
    return {
        "lines_read": runs["lines_read"],
        "loaded": runs["loaded"],
        "duplicates": runs["duplicates"],
        "malformed": runs["malformed"],
        "ingest_runs": runs["runs"],
        "orphan_redactions": orphans,
        "tickets_by_source": by_source,
    }


def _print_pairs(title: str, rows, key: str) -> None:
    print(title)
    for row in rows:
        print(f"  {row[key]:<16} {row['n']}")
    if not rows:
        print("  (no data)")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Ask the TicketLens database questions.")
    parser.add_argument("query", choices=[
        "by-category", "by-urgency", "redactions-by-type",
        "review-queue", "busiest-days", "mode-split", "category-trend",
        "rolling-average", "weekly-change", "top-redactions",
        "review-ageing",
    ])
    parser.add_argument("--db", default="tickets.db",
                        help="database file (default: tickets.db)")
    parser.add_argument("--days", type=int, default=None,
                        help="only count the last N days of data")
    args = parser.parse_args(argv)

    try:
        conn = connect(args.db)
    except sqlite3.Error as err:
        print(f"Error: could not open '{args.db}': {err}",
              file=sys.stderr)
        return 2

    if args.query == "by-category":
        _print_pairs("Tickets by category:",
                     tickets_by_category(conn, args.days), "category")
    elif args.query == "by-urgency":
        _print_pairs("Tickets by urgency:",
                     tickets_by_urgency(conn, args.days), "urgency")
    elif args.query == "redactions-by-type":
        _print_pairs("Personal data removed, by type:",
                     redactions_by_type(conn), "pii_type")
    elif args.query == "review-queue":
        rows = review_queue(conn)
        print(f"Human-review queue: {len(rows)} ticket(s)")
        for row in rows:
            print(f"  [{row['urgency']:<6}] {row['category']:<15} "
                  f"{row['day'] or '(batch)':<12} "
                  f"{row['source_file'] or ''}")
    elif args.query == "busiest-days":
        _print_pairs("Busiest days:", busiest_days(conn), "day")
    elif args.query == "mode-split":
        _print_pairs("Runs by mode:", mode_split(conn), "mode")
    elif args.query == "category-trend":
        print("Category trend (last 7 days of data vs the 7 before):")
        for row in category_trend(conn):
            change = row["last_7"] - row["prev_7"]
            arrow = f"{change:+d}" if change else "no change"
            print(f"  {row['category']:<16} {row['prev_7']:>3} -> "
                  f"{row['last_7']:>3}  ({arrow})")
    elif args.query == "rolling-average":
        print("Daily volume with 7-day rolling average:")
        for row in rolling_average(conn):
            print(f"  {row['day']}  {row['n']:>3} tickets"
                  f"  (rolling avg {row['rolling_avg']})")
    elif args.query == "weekly-change":
        print("Tickets per category per week (change vs previous"
              " week):")
        for row in category_week_change(conn):
            if row["prev_n"] is None:
                note = "first week"
            else:
                note = f"{row['change']:+d}"
            print(f"  {row['category']:<16} week {row['week']}"
                  f"  {row['n']:>3}  ({note})")
    elif args.query == "top-redactions":
        print("Most common personal data removed (ranked):")
        for row in top_redaction_types(conn, limit=10):
            print(f"  {row['rnk']:>2}. {row['pii_type']:<16}"
                  f" {row['n']}")
    elif args.query == "review-ageing":
        print("Review queue by age:")
        for row in review_queue_ageing(conn):
            print(f"  {row['age_bucket']:<16} {row['tickets']}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
