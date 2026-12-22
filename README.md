# TicketLens — support ticket analytics in SQL

The third part of one system:

1. **PII Redactor** — strips personal data out of text before it is shared.
2. **Privacy-First AI Support Assistant** — summarises, drafts and triages support tickets, redacting personal data locally *before* anything reaches an AI API, and logs every run (counts and decisions only — never ticket text, never a removed value).
3. **TicketLens** (this project) — the reporting layer on top of that log. It loads the assistant's audit log and batch reports into a real SQLite database and answers the questions a support manager actually asks, in SQL.

> "My assistant logged every run — counts only, never the personal data itself. Then I asked: what would a manager want from that log? So I built the analytics layer: a proper schema, safe parameterised queries, and a one-page report — volumes, the review queue, and how much personal data the filter caught. It's the same data-pipeline idea behind tools like Microsoft Fabric and Power BI, built from scratch so I understand every layer."

## What it does

- **Ingest** — reads the assistant's `audit.log` (JSON lines) and any `batch_report.csv` files into SQLite. Re-running ingest never double-counts a ticket (unique indexes + insert-or-ignore), and malformed lines are skipped with a count, not a crash.
- **Schema** — two normalised tables: `tickets` (one row per ticket) and `redactions` (one row per ticket per type of personal data removed), plus indexes and a `review_queue` view. See `schema.sql` — the comments explain the design, including the two honest wrinkles (batch reports carry no timestamp and no per-type breakdown, so those fields are empty for batch rows).
- **Queries** — real SQL, **parameterised only**: tickets by category and urgency, redactions by type of personal data, the human-review queue, busiest days, demo-vs-real split, and a week-on-week category trend that shows a problem spiking before it becomes a flood.
- **Window functions** — the reporting questions plain GROUP BY can't answer: a 7-day rolling average of daily volume (built on a recursive-CTE calendar, so quiet days count as zero instead of vanishing), week-on-week change per category via `LAG`, redaction types ranked with `RANK` (ties share a rank, honestly), and a review-queue ageing view that buckets flagged tickets by how long they've been waiting.
- **Report** — a one-page management report in two formats from the same queries, so they can't disagree: Markdown, or a single self-contained HTML file (`--format html`) with inline CSS and inline SVG bar charts — no libraries, no JavaScript, nothing external, works opened straight from disk. Both carry a data-quality section: what ingest read, loaded, ignored as duplicates and skipped as malformed (recorded per run in an `ingest_runs` table), plus a consistency check that counts redactions with no matching ticket and reports the number instead of assuming it's zero.

## Why those indexes

Four indexes, each there for a question the reports actually ask. `idx_tickets_category` backs the by-category grouping — SQLite can read the tickets in category order straight from the index instead of scanning the table and sorting, and a test proves it by running `EXPLAIN QUERY PLAN` on the by-category query and asserting the index is the one used. `idx_tickets_urgency` and `idx_tickets_day` do the same job for the urgency breakdown and every day-based query (busiest days, the trend, the rolling average). `idx_redactions_type` backs the join-and-group behind redactions by type. Indexes aren't free — every insert has to maintain them — so each one earns its place by serving a named query, and the two partial unique indexes do double duty as the deduplication mechanism.

## What this shows

The skills this project evidences, mapped to the feature that proves each one — with the figures from the bundled sample data (260 tickets: 246 audit-logged, 14 from a batch report):

- **Joins** — redactions by type joins `redactions` to `tickets`: 563 items of personal data removed, led by email (141), name (125) and phone (76) — and 33 card numbers, the ones that matter most.
- **Aggregation** — GROUP BY volumes by category (Billing 82, Account access 54, General 44, Delivery 40, Fraud 40) and urgency, plus the busiest-days ranking.
- **Window functions** — `AVG … OVER` for the 7-day rolling average, `LAG` for week-on-week change per category, `RANK` for the redaction league table. Each row keeps its own value and gains one from its neighbours — the thing GROUP BY fundamentally can't do (LEARNING.md explains it in plain English).
- **Views** — the review queue (53 tickets waiting on a human) and its ageing breakdown are views: stored questions, answered fresh, never a stale copy.
- **Parameterised queries** — every value is a bound parameter; the injection test feeds the database a DROP TABLE string and it lands as an ordinary category.
- **Data quality** — ingest records what it saw per file (260 read, 260 loaded, 0 duplicates, 0 malformed on the sample), and the report runs its own consistency check (0 orphan redactions) rather than trusting the pipeline.

## The security point

Every query passes its values to SQLite as bound parameters, never as text glued into the SQL string. So a ticket category like

```
Fraud'; DROP TABLE tickets;--
```

is treated as data: it matches nothing, drops nothing, and the table is still there afterwards. There is a test that proves it (`test_sql_injection_is_treated_as_data`). String-built SQL is how injection happens; this project doesn't build any.

## Try it (no downloads, no accounts — Python standard library only)

Generate a few weeks of synthetic sample data, load it, and report on it:

```
python make_sample_data.py
python ingest.py sample_data/audit.log sample_data/batch_report.csv
python report.py --days 30 --out report.md
python report.py --days 30 --format html --out report.html
```

Or ask individual questions:

```
python queries.py by-category
python queries.py by-urgency --days 30
python queries.py redactions-by-type
python queries.py review-queue
python queries.py busiest-days
python queries.py category-trend
python queries.py rolling-average
python queries.py weekly-change
python queries.py top-redactions
python queries.py review-ageing
```

Run the tests:

```
python test_analytics.py
```

## Files

| File | What it is |
|---|---|
| `schema.sql` | The database design: two tables, indexes, dedup constraints, the review-queue and review-ageing views, the ingest-runs log |
| `ingest.py` | Loads audit logs and batch CSVs into the database, recording what it saw per file |
| `queries.py` | The questions, as parameterised SQL — GROUP BY staples plus window functions (also a small CLI) |
| `report.py` | Generates the one-page report: Markdown, or self-contained HTML with inline SVG charts |
| `make_sample_data.py` | Fabricates realistic sample inputs (seeded, so the demo is repeatable) |
| `test_analytics.py` | The test suite (plain runner, no pytest needed) |
| `sample_data/` | Generated sample `audit.log` and `batch_report.csv` |
| `LEARNING.md` | The four ideas worth being able to explain: normalisation, parameterised queries, views, window functions |

## Honest limitations

- This evidences SQL and data modelling — the skills tools like Fabric and Power BI sit on top of. It is not, and does not claim to be, experience of those products.
- Audit-log deduplication keys on (timestamp, command, ticket file). Two genuinely separate runs in the same second on the same file would collapse into one row — an accepted trade-off, chosen so re-ingesting a whole log is always safe.
- Batch reports have no timestamps, so day-by-day analysis (busiest days, the trend) covers audit-logged tickets. Period totals always include batch rows.
