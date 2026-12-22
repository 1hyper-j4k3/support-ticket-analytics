"""Tests for TicketLens -- run with:
python -m pytest -q   (No pytest?  python test_analytics.py  works too.)

Everything runs on small fixture files written in exactly the
formats the AI support assistant produces, loaded into in-memory
databases. No network, no sample data, no leftovers.
"""

import json
import tempfile
from pathlib import Path

import ingest
import queries
import report

# --- Fixtures: five audit lines and three batch rows, with known
# totals the tests below check against. ------------------------------

AUDIT_LINES = [
    {"timestamp": "2026-12-15T09:00:00+00:00", "command": "triage",
     "mode": "real", "file": "ticket-a.txt",
     "redactions": {"email": 1, "name": 2, "card": 1},
     "urgency": "HIGH", "category": "Fraud", "review_needed": False},
    {"timestamp": "2026-12-15T10:00:00+00:00", "command": "summarise",
     "mode": "demo", "file": "ticket-b.txt",
     "redactions": {"email": 1},
     "urgency": "LOW", "category": "General", "review_needed": True},
    {"timestamp": "2026-12-16T09:30:00+00:00", "command": "draft",
     "mode": "real", "file": "ticket-c.txt",
     "redactions": {"phone": 1, "postcode": 1},
     "urgency": "MEDIUM", "category": "Delivery",
     "review_needed": False},
    {"timestamp": "2026-12-16T11:00:00+00:00", "command": "batch",
     "mode": "demo", "file": "ticket-d.txt",
     "redactions": {"email": 2, "name": 1},
     "urgency": "MEDIUM", "category": "Billing", "review_needed": True},
    {"timestamp": "2026-12-21T08:00:00+00:00", "command": "triage",
     "mode": "real", "file": "ticket-e.txt",
     "redactions": {"card": 1, "sort_code": 1},
     "urgency": "HIGH", "category": "Fraud", "review_needed": False},
]

BATCH_CSV = (
    "file,urgency,category,review_needed,redactions_total,"
    "one_line_summary\n"
    "ticket-x.txt,MEDIUM,Billing,no,4,Customer queries a charge.\n"
    "ticket-y.txt,HIGH,Fraud,yes,9,Customer reports an unknown payment.\n"
    "ticket-z.txt,LOW,General,no,1,Customer asks a general question.\n"
)


def write_fixtures(folder: Path) -> tuple[Path, Path]:
    audit = folder / "audit.log"
    audit.write_text(
        "".join(json.dumps(line) + "\n" for line in AUDIT_LINES),
        encoding="utf-8")
    batch = folder / "batch_report.csv"
    batch.write_text(BATCH_CSV, encoding="utf-8")
    return audit, batch


def loaded_db():
    """A fresh in-memory database with both fixtures ingested."""
    conn = ingest.connect(":memory:")
    with tempfile.TemporaryDirectory() as tmp:
        audit, batch = write_fixtures(Path(tmp))
        ingest.ingest_audit_log(conn, audit)
        ingest.ingest_batch_csv(conn, batch)
    conn.commit()
    return conn


# --- Schema and ingestion ---------------------------------------------


def test_schema_creates_cleanly():
    conn = ingest.connect(":memory:")
    names = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
    assert "tickets" in names
    assert "redactions" in names
    assert "review_queue" in names
    conn.close()


def test_ingest_audit_log_counts():
    conn = ingest.connect(":memory:")
    with tempfile.TemporaryDirectory() as tmp:
        audit, _batch = write_fixtures(Path(tmp))
        stats = ingest.ingest_audit_log(conn, audit)
    assert stats == {"loaded": 5, "duplicates": 0, "malformed": 0}
    assert queries.total_tickets(conn) == 5
    conn.close()


def test_ingest_batch_csv_counts():
    conn = ingest.connect(":memory:")
    with tempfile.TemporaryDirectory() as tmp:
        _audit, batch = write_fixtures(Path(tmp))
        stats = ingest.ingest_batch_csv(conn, batch)
    assert stats == {"loaded": 3, "duplicates": 0, "malformed": 0}
    assert queries.total_tickets(conn) == 3
    conn.close()


def test_reingest_adds_no_duplicates():
    conn = loaded_db()
    with tempfile.TemporaryDirectory() as tmp:
        audit, batch = write_fixtures(Path(tmp))
        again_a = ingest.ingest_audit_log(conn, audit)
        again_b = ingest.ingest_batch_csv(conn, batch)
    assert again_a["loaded"] == 0 and again_a["duplicates"] == 5
    assert again_b["loaded"] == 0 and again_b["duplicates"] == 3
    assert queries.total_tickets(conn) == 8
    conn.close()


def test_malformed_lines_are_skipped_not_fatal():
    conn = ingest.connect(":memory:")
    good = json.dumps(AUDIT_LINES[0])
    content = (good + "\n"
               "this is not json\n"
               '{"timestamp": "2026-12-15T12:00:00+00:00"}\n'  # no keys
               + good.replace("ticket-a", "ticket-a2") + "\n")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "audit.log"
        path.write_text(content, encoding="utf-8")
        stats = ingest.ingest_audit_log(conn, path)
    assert stats["loaded"] == 2
    assert stats["malformed"] == 2
    assert queries.total_tickets(conn) == 2
    conn.close()


# --- The queries, on data whose answers are known ----------------------


def test_redaction_rows_join_to_tickets():
    conn = loaded_db()
    by_type = {row["pii_type"]: row["n"]
               for row in queries.redactions_by_type(conn)}
    assert by_type == {"email": 4, "name": 3, "card": 2, "phone": 1,
                       "postcode": 1, "sort_code": 1}
    conn.close()


def test_tickets_by_category():
    conn = loaded_db()
    by_category = {row["category"]: row["n"]
                   for row in queries.tickets_by_category(conn)}
    assert by_category == {"Fraud": 3, "Billing": 2, "Delivery": 1,
                           "General": 2}
    conn.close()


def test_tickets_by_urgency():
    conn = loaded_db()
    by_urgency = {row["urgency"]: row["n"]
                  for row in queries.tickets_by_urgency(conn)}
    assert by_urgency == {"HIGH": 3, "MEDIUM": 3, "LOW": 2}
    conn.close()


def test_review_queue_view_holds_only_flagged_tickets():
    conn = loaded_db()
    queue = queries.review_queue(conn)
    assert len(queue) == 3
    files = {row["source_file"] for row in queue}
    assert files == {"ticket-b.txt", "ticket-d.txt", "ticket-y.txt"}
    assert queries.review_queue_count(conn) == 3
    conn.close()


def test_busiest_days():
    conn = loaded_db()
    days = [(row["day"], row["n"]) for row in queries.busiest_days(conn)]
    assert days[0][1] == 2 and days[1][1] == 2
    assert {d for d, _n in days[:2]} == {"2026-12-15", "2026-12-16"}
    assert days[2] == ("2026-12-21", 1)
    conn.close()


def test_mode_split():
    conn = loaded_db()
    modes = {row["mode"]: row["n"] for row in queries.mode_split(conn)}
    assert modes == {"real": 3, "demo": 2}
    conn.close()


def test_category_trend_compares_weeks():
    conn = ingest.connect(":memory:")
    older = dict(AUDIT_LINES[0],
                 timestamp="2026-12-10T09:00:00+00:00",
                 file="ticket-old.txt")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "audit.log"
        lines = [older] + AUDIT_LINES
        path.write_text(
            "".join(json.dumps(line) + "\n" for line in lines),
            encoding="utf-8")
        ingest.ingest_audit_log(conn, path)
    conn.commit()
    trend = {row["category"]: (row["prev_7"], row["last_7"])
             for row in queries.category_trend(conn)}
    # Latest day is 2026-12-21: last 7 = 15th-21st, previous = 8th-14th.
    assert trend["Fraud"] == (1, 2)
    assert trend["Billing"] == (0, 1)
    conn.close()


# --- The report ---------------------------------------------------------


def test_report_contains_the_headline_figures():
    conn = loaded_db()
    text = report.build_report(conn, days=30)
    assert "8 tickets" in text          # 5 audit + 3 batch
    assert "3 tickets" in text          # the review queue
    assert "26 items of personal data" in text  # 12 audit + 14 batch
    assert "Fraud" in text and "sort_code" in text
    conn.close()


# --- Security: hostile strings are data, not code -----------------------


def test_sql_injection_is_treated_as_data():
    hostile = "Fraud'; DROP TABLE tickets;--"
    conn = ingest.connect(":memory:")
    line = dict(AUDIT_LINES[0], category=hostile)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "audit.log"
        path.write_text(json.dumps(line) + "\n", encoding="utf-8")
        stats = ingest.ingest_audit_log(conn, path)
    conn.commit()
    assert stats["loaded"] == 1
    # The hostile string was stored as a category, like any other.
    assert queries.count_for_category(conn, hostile) == 1
    # The classic always-true injection matches nothing.
    assert queries.count_for_category(conn, "' OR '1'='1") == 0
    # And the table the string tried to drop is still there.
    assert queries.total_tickets(conn) == 1
    conn.close()


# --- The upgrade: window functions, ageing, data quality, indexes ------


def test_rolling_average_counts_quiet_days_as_zero():
    conn = loaded_db()
    rows = queries.rolling_average(conn)
    # Calendar runs 15th-21st (7 rows) even though only 3 days have
    # tickets -- quiet days are zeroes, not gaps.
    assert len(rows) == 7
    by_day = {row["day"]: (row["n"], row["rolling_avg"])
              for row in rows}
    assert by_day["2026-12-15"] == (2, 2.0)
    assert by_day["2026-12-16"] == (2, 2.0)
    assert by_day["2026-12-17"] == (0, 1.33)
    assert by_day["2026-12-21"] == (1, 0.71)  # 5 tickets / 7 days
    conn.close()


def test_category_week_change_uses_previous_week():
    conn = ingest.connect(":memory:")

    def line(day, no):
        return dict(AUDIT_LINES[0], timestamp=f"{day}T09:00:00+00:00",
                    file=f"ticket-{no}.txt", category="Fraud")

    lines = [line("2026-12-07", 1), line("2026-12-08", 2),
             line("2026-12-14", 3), line("2026-12-15", 4),
             line("2026-12-16", 5)]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "audit.log"
        path.write_text(
            "".join(json.dumps(x) + "\n" for x in lines),
            encoding="utf-8")
        ingest.ingest_audit_log(conn, path)
    conn.commit()
    rows = [r for r in queries.category_week_change(conn)
            if r["category"] == "Fraud"]
    assert [(r["week"], r["n"], r["prev_n"], r["change"])
            for r in rows] == [("2026-49", 2, None, None),
                               ("2026-50", 3, 2, 1)]
    conn.close()


def test_top_redaction_types_rank_with_ties():
    conn = loaded_db()
    rows = queries.top_redaction_types(conn, limit=10)
    ranked = {row["pii_type"]: (row["n"], row["rnk"]) for row in rows}
    assert ranked["email"] == (4, 1)
    assert ranked["name"] == (3, 2)
    assert ranked["card"] == (2, 3)
    # Three types tied on 1 item share rank 4 -- RANK does not
    # pretend one of them came fourth and the others fifth.
    assert ranked["phone"] == (1, 4)
    assert ranked["postcode"] == (1, 4)
    assert ranked["sort_code"] == (1, 4)
    conn.close()


def test_review_queue_ageing_buckets():
    conn = loaded_db()
    names = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'view'")}
    assert "review_queue_ageing" in names
    buckets = {row["age_bucket"]: row["tickets"]
               for row in queries.review_queue_ageing(conn)}
    # Latest day in the data is 2026-12-21: the two dated queue
    # items (15th and 16th) are 5-6 days old; the batch item has
    # no date and gets its own bucket, not an invented age.
    assert buckets == {"4-7 days": 2, "No date (batch)": 1}
    conn.close()


def test_data_quality_reports_ingest_stats():
    conn = loaded_db()
    dq = queries.data_quality(conn)
    assert dq["lines_read"] == 8       # 5 audit lines + 3 batch rows
    assert dq["loaded"] == 8
    assert dq["duplicates"] == 0
    assert dq["malformed"] == 0
    assert dq["ingest_runs"] == 2      # one per file
    assert dq["orphan_redactions"] == 0
    assert dq["tickets_by_source"] == {"audit": 5, "batch": 3}
    conn.close()


def test_by_category_query_uses_category_index():
    conn = loaded_db()
    plan = conn.execute(
        "EXPLAIN QUERY PLAN"
        " SELECT category, COUNT(*) AS n FROM tickets WHERE 1 = 1"
        " GROUP BY category ORDER BY n DESC, category"
    ).fetchall()
    details = " ".join(row[3] for row in plan)
    # The category index answers the grouping -- no full table scan
    # and no separate sort for the GROUP BY.
    assert "idx_tickets_category" in details
    conn.close()


def test_html_report_matches_figures_and_escapes_data():
    conn = loaded_db()
    text = report.build_html_report(conn, days=30)
    assert text.startswith("<!DOCTYPE html>")
    assert "<svg" in text                       # inline charts
    assert '<span class="big">8</span>' in text   # tickets
    assert '<span class="big">3</span>' in text   # review queue
    assert '<span class="big">26</span>' in text  # redactions
    conn.close()

    # A category containing markup is data, and is escaped as such.
    conn = ingest.connect(":memory:")
    line = dict(AUDIT_LINES[0], category="Fraud <b>bold</b>")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "audit.log"
        path.write_text(json.dumps(line) + "\n", encoding="utf-8")
        ingest.ingest_audit_log(conn, path)
    conn.commit()
    text = report.build_html_report(conn, days=30)
    assert "Fraud &lt;b&gt;bold&lt;/b&gt;" in text
    assert "Fraud <b>bold</b>" not in text
    conn.close()


if __name__ == "__main__":
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_"):
            fn()
            print(f"ok  {name}")
    print("All tests passed.")
