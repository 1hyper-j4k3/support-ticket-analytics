-- TicketLens schema.
--
-- Two normalised tables:
--   tickets    -- one row per ticket the assistant processed
--   redactions -- one row per ticket per type of personal data the
--                 privacy filter removed (card, email, name, ...)
--
-- The redactions live in their own table because one ticket can have
-- several types in any combination -- that is a one-to-many
-- relationship, and one-to-many data gets its own table rather than
-- a pile of nullable columns on tickets.
--
-- Two honest wrinkles, recorded here rather than hidden:
--   * Audit-log rows know their timestamp, command and mode. Batch
--     report rows do not carry a timestamp or a mode, so those
--     columns are NULL for batch rows (source_kind says which is
--     which). Queries that group BY day (busiest days, the trend)
--     cover audit-logged tickets; period counts always include
--     batch rows, because they cannot be placed in time and
--     leaving them out would understate the volumes.
--   * Batch reports only carry a redaction TOTAL, not a per-type
--     breakdown, so batch rows have no rows in redactions. The
--     per-type analysis covers audit-logged tickets. Every ticket
--     row does carry redactions_total, so headline totals are
--     complete across both sources.

CREATE TABLE IF NOT EXISTS tickets (
    id               INTEGER PRIMARY KEY,
    timestamp        TEXT,             -- ISO 8601, audit rows only
    day              TEXT,             -- YYYY-MM-DD, from timestamp
    command          TEXT NOT NULL,    -- summarise/draft/triage/batch
    mode             TEXT,             -- 'demo' or 'real', audit only
    urgency          TEXT NOT NULL,    -- LOW / MEDIUM / HIGH
    category         TEXT NOT NULL,    -- Fraud/Billing/.../General
    review_needed    INTEGER NOT NULL CHECK (review_needed IN (0, 1)),
    source_file      TEXT,             -- ticket file name, if known
    source_kind      TEXT NOT NULL CHECK (source_kind IN ('audit', 'batch')),
    redactions_total INTEGER NOT NULL DEFAULT 0,
    one_line_summary TEXT NOT NULL DEFAULT ''  -- batch rows only
);

CREATE TABLE IF NOT EXISTS redactions (
    ticket_id INTEGER NOT NULL REFERENCES tickets (id),
    pii_type  TEXT NOT NULL,           -- card, email, name, nhs, ...
    count     INTEGER NOT NULL CHECK (count > 0),
    PRIMARY KEY (ticket_id, pii_type)
);

CREATE INDEX IF NOT EXISTS idx_tickets_category ON tickets (category);
CREATE INDEX IF NOT EXISTS idx_tickets_urgency  ON tickets (urgency);
CREATE INDEX IF NOT EXISTS idx_tickets_day      ON tickets (day);
CREATE INDEX IF NOT EXISTS idx_redactions_type  ON redactions (pii_type);

-- Deduplication. Re-running ingest over the same files must not
-- double-count tickets, so ingest uses INSERT OR IGNORE against
-- these partial unique indexes -- one per source, because the two
-- sources have different natural keys.
--
-- Audit rows: the assistant stamps each run to the second, so
-- (timestamp, command, source_file) identifies a run. Two genuinely
-- separate runs in the same second on the same file with the same
-- command would collapse into one -- a known, accepted trade-off,
-- noted in the README.
CREATE UNIQUE INDEX IF NOT EXISTS idx_tickets_audit_dedup
    ON tickets (timestamp, command, source_file)
    WHERE source_kind = 'audit';

-- Batch rows: no timestamp, so the row is identified by the ticket
-- file plus what the report said about it.
CREATE UNIQUE INDEX IF NOT EXISTS idx_tickets_batch_dedup
    ON tickets (source_file, category, urgency, one_line_summary)
    WHERE source_kind = 'batch';

-- The human-review queue: tickets the assistant flagged as needing
-- a person. A view, not a table -- it is a question asked of the
-- tickets table, so it can never drift out of date.
CREATE VIEW IF NOT EXISTS review_queue AS
SELECT id, timestamp, day, command, mode, urgency, category,
       source_file, redactions_total
FROM tickets
WHERE review_needed = 1;

-- Ingest bookkeeping: one row per file per ingest run, written by
-- ingest.py. This is what lets the report carry a data-quality
-- section -- how many lines were read, how many loaded, how many
-- were duplicates or malformed -- instead of the numbers vanishing
-- into the terminal the moment ingest finishes. The figures are
-- per run: ingest the same file twice and both runs are recorded,
-- the second showing its tickets as duplicates.
CREATE TABLE IF NOT EXISTS ingest_runs (
    id          INTEGER PRIMARY KEY,
    ran_at      TEXT NOT NULL,         -- ISO 8601, set by ingest
    source_file TEXT NOT NULL,         -- file name (not full path)
    source_kind TEXT NOT NULL CHECK (source_kind IN ('audit', 'batch')),
    lines_read  INTEGER NOT NULL,      -- records attempted
    loaded      INTEGER NOT NULL,
    duplicates  INTEGER NOT NULL,
    malformed   INTEGER NOT NULL
);

-- How old is the review queue? The queue on its own is just a list;
-- grouped into age buckets it becomes a service question -- items
-- sitting unactioned for a fortnight are a different problem from
-- items that arrived yesterday. Age is measured back from the most
-- recent day in the data (the same convention as the reports), and
-- batch rows carry no date, so they get their own honest bucket
-- rather than a made-up age.
CREATE VIEW IF NOT EXISTS review_queue_ageing AS
SELECT CASE
           WHEN day IS NULL THEN 'No date (batch)'
           WHEN CAST(julianday((SELECT MAX(day) FROM tickets))
                     - julianday(day) AS INTEGER) <= 3
               THEN '0-3 days'
           WHEN CAST(julianday((SELECT MAX(day) FROM tickets))
                     - julianday(day) AS INTEGER) <= 7
               THEN '4-7 days'
           WHEN CAST(julianday((SELECT MAX(day) FROM tickets))
                     - julianday(day) AS INTEGER) <= 14
               THEN '8-14 days'
           ELSE '15+ days'
       END AS age_bucket,
       COUNT(*) AS tickets
FROM review_queue
GROUP BY age_bucket;
