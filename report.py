#!/usr/bin/env python3
"""TicketLens report: a one-page management report, in Markdown
or as a single self-contained HTML file (--format html: inline CSS
and inline SVG charts, no external assets, works from disk).

Built entirely from the parameterised queries in queries.py. It is
deliberately one page: the numbers a support manager (or a
compliance-minded one) would want over coffee -- how many tickets,
what they were about, what is waiting on a human, and how much
personal data the privacy filter caught before it reached the AI.

Usage:
    python report.py                      # last 30 days of data
    python report.py --days 7 --out week.md
    python report.py --format html --out report.html
"""

import argparse
import html
import sys
from datetime import date

import queries
from ingest import connect


def _table(headers: list[str], rows: list[list]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |"
              for row in rows]
    return lines


def build_report(conn, days: int = 30) -> str:
    first, last = queries.data_range(conn)
    total = queries.total_tickets(conn, days)
    redactions = queries.total_redactions(conn, days)
    queue = queries.review_queue(conn)
    modes = {row["mode"]: row["n"] for row in queries.mode_split(conn)}

    lines = [
        "# Support ticket report",
        "",
        f"Period: the last {days} days of data "
        f"({first} to {last}). Generated {date.today().isoformat()} "
        "by TicketLens from the support assistant's audit log and "
        "batch reports.",
        "",
        "## Headlines",
        "",
        f"- **{total} tickets** processed in the period.",
        f"- **{len(queue)} tickets** are waiting in the human-review "
        "queue.",
        f"- **{redactions} items of personal data** were removed by "
        "the privacy filter before anything reached the AI.",
    ]
    if modes:
        split = ", ".join(f"{n} {mode}" for mode, n in
                          sorted(modes.items(), key=lambda kv: -kv[1]))
        lines.append(f"- Runs by mode: {split}.")
    lines += ["", "## Tickets by category", ""]
    lines += _table(
        ["Category", "Tickets"],
        [[r["category"], r["n"]]
         for r in queries.tickets_by_category(conn, days)],
    )
    lines += ["", "## Tickets by urgency", ""]
    lines += _table(
        ["Urgency", "Tickets"],
        [[r["urgency"], r["n"]]
         for r in queries.tickets_by_urgency(conn, days)],
    )
    lines += ["", "## Personal data removed, by type", "",
              "Per-type figures cover audit-logged tickets; batch "
              "reports record a total only.", ""]
    lines += _table(
        ["Type", "Items removed"],
        [[r["pii_type"], r["n"]] for r in queries.redactions_by_type(conn)],
    )
    lines += ["", "## Busiest days", ""]
    lines += _table(
        ["Day", "Tickets"],
        [[r["day"], r["n"]] for r in queries.busiest_days(conn)],
    )
    lines += ["", "## Category trend", "",
              "Last 7 days of data against the 7 days before.", ""]
    trend_rows = []
    for row in queries.category_trend(conn):
        change = row["last_7"] - row["prev_7"]
        trend_rows.append([row["category"], row["prev_7"],
                           row["last_7"],
                           f"{change:+d}" if change else "0"])
    lines += _table(["Category", "Previous 7", "Last 7", "Change"],
                    trend_rows)
    lines += ["", "## Weekly change by category", "",
              "Each category's most recent week against its previous "
              "week (LAG window function -- see queries.py). The "
              "most recent week is the week in progress, so it may "
              "be part-full.", ""]
    weekly_rows = []
    latest_by_category = {}
    for row in queries.category_week_change(conn):
        latest_by_category[row["category"]] = row
    for category in sorted(latest_by_category):
        row = latest_by_category[category]
        if row["prev_n"] is None:
            weekly_rows.append([category, "-", row["n"], "first week"])
        else:
            change = row["change"]
            weekly_rows.append([category, row["prev_n"], row["n"],
                                f"{change:+d}" if change else "0"])
    lines += _table(["Category", "Previous week", "Latest week",
                     "Change"], weekly_rows)
    lines += ["", "## Human-review queue", ""]
    if queue:
        lines += _table(
            ["Urgency", "Category", "Day", "Ticket file"],
            [[r["urgency"], r["category"], r["day"] or "(batch)",
              r["source_file"] or ""] for r in queue],
        )
    else:
        lines.append("Nothing is waiting for review.")
    lines += ["", "## Review queue ageing", "",
              "How long the flagged tickets have been waiting, "
              "measured back from the most recent day in the data. "
              "Batch tickets carry no date, so they are counted "
              "separately rather than given an invented age.", ""]
    lines += _table(
        ["Age", "Tickets"],
        [[r["age_bucket"], r["tickets"]]
         for r in queries.review_queue_ageing(conn)],
    )
    lines += ["", "## Data quality", ""]
    lines += _data_quality_lines(conn)
    lines += [
        "",
        "The audit log records counts and decisions only -- never "
        "ticket text and never a value the filter removed -- so this "
        f"report can be shared as-is. The filter caught {redactions} "
        "items of personal data in the period; that number is the "
        "one that matters for data protection, because every one of "
        "them would otherwise have been sent to a third-party AI "
        "service.",
        "",
    ]
    return "\n".join(lines)


def _data_quality_lines(conn) -> list[str]:
    """The data-quality section, as Markdown lines. Shared facts
    with the HTML report via queries.data_quality()."""
    dq = queries.data_quality(conn)
    sources = dq["tickets_by_source"]
    split = ", ".join(f"{sources[k]} {k}" for k in sorted(sources))
    modes = {row["mode"]: row["n"] for row in queries.mode_split(conn)}
    mode_text = ", ".join(f"{n} {mode}" for mode, n in
                          sorted(modes.items(), key=lambda kv: -kv[1]))
    return [
        f"- Ingest: {dq['lines_read']} records read across "
        f"{dq['ingest_runs']} file(s) -- {dq['loaded']} loaded, "
        f"{dq['duplicates']} duplicates ignored, "
        f"{dq['malformed']} malformed skipped.",
        f"- Tickets by source: {split}.",
        f"- Runs by mode: {mode_text or 'none recorded'}.",
        f"- Consistency check: {dq['orphan_redactions']} redactions "
        "rows without a matching ticket (expected: 0 -- an orphan "
        "would mean the per-type figures silently drop data).",
    ]


def _svg_bar_chart(rows: list[tuple[str, int]], width: int = 640,
                   bar_height: int = 22, gap: int = 8) -> str:
    """A horizontal bar chart as inline SVG, built with string
    formatting -- no chart library, no JavaScript, nothing external,
    so the report file works opened straight from disk. Labels are
    HTML-escaped: category names come from data, and data is never
    trusted to be markup-safe."""
    if not rows:
        return "<p>No data.</p>"
    label_w, value_w = 150, 50
    chart_w = width - label_w - value_w
    height = len(rows) * (bar_height + gap) + gap
    peak = max(n for _label, n in rows) or 1
    parts = [f'<svg width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" role="img">']
    for i, (label, n) in enumerate(rows):
        y = gap + i * (bar_height + gap)
        w = max(1, round(chart_w * n / peak))
        parts.append(
            f'<text x="0" y="{y + bar_height - 6}" '
            f'font-size="13">{html.escape(str(label))}</text>'
            f'<rect x="{label_w}" y="{y}" width="{w}" '
            f'height="{bar_height}" fill="#2f6f4e"></rect>'
            f'<text x="{label_w + w + 6}" y="{y + bar_height - 6}" '
            f'font-size="13">{n}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def _html_table(headers: list[str], rows: list[list]) -> str:
    head = "".join(f"<th>{html.escape(str(h))}</th>" for h in headers)
    body = ""
    for row in rows:
        cells = "".join(f"<td>{html.escape(str(c))}</td>" for c in row)
        body += f"<tr>{cells}</tr>"
    return f"<table><tr>{head}</tr>{body}</table>"


_HTML_STYLE = """
body { font-family: system-ui, sans-serif; margin: 2rem auto;
       max-width: 760px; padding: 0 1rem; color: #1c1c1c; }
h1 { font-size: 1.5rem; } h2 { font-size: 1.1rem; margin-top: 2rem; }
table { border-collapse: collapse; margin: 0.5rem 0 1rem; }
th, td { border: 1px solid #bbb; padding: 0.3rem 0.7rem;
         text-align: left; }
th { background: #eef3f0; }
.cards { display: flex; gap: 1rem; flex-wrap: wrap; }
.card { border: 1px solid #bbb; border-radius: 8px; padding: 1rem;
        min-width: 150px; }
.card .big { font-size: 1.8rem; font-weight: 700; display: block; }
svg text { fill: #1c1c1c; }
"""


def build_html_report(conn, days: int = 30) -> str:
    """The same report as build_report(), as one self-contained
    HTML file: inline CSS, inline SVG charts, no external assets.
    Every figure comes from the same queries.py functions, so the
    two formats cannot disagree."""
    first, last = queries.data_range(conn)
    total = queries.total_tickets(conn, days)
    redactions = queries.total_redactions(conn, days)
    queue = queries.review_queue(conn)
    modes = {row["mode"]: row["n"] for row in queries.mode_split(conn)}
    by_category = [(r["category"], r["n"])
                   for r in queries.tickets_by_category(conn, days)]
    by_type = [(r["pii_type"], r["n"])
               for r in queries.redactions_by_type(conn)]

    latest_by_category = {}
    for row in queries.category_week_change(conn):
        latest_by_category[row["category"]] = row
    weekly_rows = []
    for category in sorted(latest_by_category):
        row = latest_by_category[category]
        if row["prev_n"] is None:
            weekly_rows.append([category, "-", row["n"], "first week"])
        else:
            change = row["change"]
            weekly_rows.append([category, row["prev_n"], row["n"],
                                f"{change:+d}" if change else "0"])
    trend_rows = []
    for row in queries.category_trend(conn):
        change = row["last_7"] - row["prev_7"]
        trend_rows.append([row["category"], row["prev_7"],
                           row["last_7"],
                           f"{change:+d}" if change else "0"])
    dq = queries.data_quality(conn)
    sources = dq["tickets_by_source"]
    source_text = ", ".join(f"{sources[k]} {k}" for k in sorted(sources))
    mode_text = ", ".join(
        f"{n} {html.escape(str(mode))}" for mode, n in
        sorted(modes.items(), key=lambda kv: -kv[1]))

    queue_table = (
        _html_table(["Urgency", "Category", "Day", "Ticket file"],
                    [[r["urgency"], r["category"], r["day"] or "(batch)",
                      r["source_file"] or ""] for r in queue])
        if queue else "<p>Nothing is waiting for review.</p>")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Support ticket report</title>
<style>{_HTML_STYLE}</style>
</head>
<body>
<h1>Support ticket report</h1>
<p>Period: the last {days} days of data ({first} to {last}).
Generated {date.today().isoformat()} by TicketLens from the support
assistant's audit log and batch reports.</p>
<div class="cards">
<div class="card"><span class="big">{total}</span>tickets processed</div>
<div class="card"><span class="big">{len(queue)}</span>in the human-review queue</div>
<div class="card"><span class="big">{redactions}</span>items of personal data removed</div>
</div>
<h2>Tickets by category</h2>
{_svg_bar_chart(by_category)}
{_html_table(["Category", "Tickets"], [list(r) for r in by_category])}
<h2>Tickets by urgency</h2>
{_html_table(["Urgency", "Tickets"],
             [[r["urgency"], r["n"]]
              for r in queries.tickets_by_urgency(conn, days)])}
<h2>Personal data removed, by type</h2>
<p>Per-type figures cover audit-logged tickets; batch reports
record a total only.</p>
{_svg_bar_chart(by_type)}
{_html_table(["Type", "Items removed"], [list(r) for r in by_type])}
<h2>Busiest days</h2>
{_html_table(["Day", "Tickets"],
             [[r["day"], r["n"]] for r in queries.busiest_days(conn)])}
<h2>Category trend</h2>
<p>Last 7 days of data against the 7 days before.</p>
{_html_table(["Category", "Previous 7", "Last 7", "Change"], trend_rows)}
<h2>Weekly change by category</h2>
<p>Each category's most recent week against its previous week
(LAG window function). The most recent week is the week in
progress, so it may be part-full.</p>
{_html_table(["Category", "Previous week", "Latest week", "Change"],
             weekly_rows)}
<h2>Human-review queue</h2>
{queue_table}
<h2>Review queue ageing</h2>
{_html_table(["Age", "Tickets"],
             [[r["age_bucket"], r["tickets"]]
              for r in queries.review_queue_ageing(conn)])}
<h2>Data quality</h2>
<ul>
<li>Ingest: {dq['lines_read']} records read across
{dq['ingest_runs']} file(s) -- {dq['loaded']} loaded,
{dq['duplicates']} duplicates ignored, {dq['malformed']} malformed
skipped.</li>
<li>Tickets by source: {html.escape(source_text)}.</li>
<li>Runs by mode: {mode_text or "none recorded"}.</li>
<li>Consistency check: {dq['orphan_redactions']} redactions rows
without a matching ticket (expected: 0).</li>
</ul>
<p>The audit log records counts and decisions only -- never ticket
text and never a value the filter removed -- so this report can be
shared as-is. The filter caught {redactions} items of personal data
in the period; every one of them would otherwise have been sent to
a third-party AI service.</p>
</body>
</html>
"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate the one-page ticket report.")
    parser.add_argument("--db", default="tickets.db",
                        help="database file (default: tickets.db)")
    parser.add_argument("--days", type=int, default=30,
                        help="reporting period, in days of data "
                             "(default: 30)")
    parser.add_argument("--format", choices=["md", "html"],
                        default="md",
                        help="report format (default: md)")
    parser.add_argument("--out", default=None,
                        help="write the report to this file "
                             "(default: print it)")
    args = parser.parse_args(argv)

    conn = connect(args.db)
    if queries.total_tickets(conn) == 0:
        print("Error: the database is empty -- run ingest.py first.",
              file=sys.stderr)
        conn.close()
        return 2
    if args.format == "html":
        report = build_html_report(conn, days=args.days)
    else:
        report = build_report(conn, days=args.days)
    conn.close()
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(report)
        print(f"Report written to {args.out}")
    else:
        print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
