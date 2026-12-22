# TicketLens — the ideas to be able to explain

Four short sections. If you can say these in your own words, you
understand the project.

## 1. Normalisation — one fact, one place

The assistant's audit log buries the redactions inside each line as
a little dictionary: `{"email": 1, "name": 2}`. That is fine for a
log and wrong for a database, because "how much of each type of
personal data did we remove?" would mean unpicking text in every
row. Normalisation means reshaping data so each fact is stored
once, in the table it belongs to: tickets in `tickets`, and one row
per (ticket, type) in `redactions`, linked by the ticket's id.
Then the per-type question is a plain join and GROUP BY — and if a
new redaction type appears, it is just new rows, not a new column.

## 2. Parameterised queries — data is never code

The unsafe way to query with a variable is to glue it into the SQL
text: `"... WHERE category = '" + category + "'"`. If `category`
contains a quote and some SQL — `Fraud'; DROP TABLE tickets;--` —
the database cannot tell your data from your instructions, and it
runs both. That is SQL injection, one of the oldest attacks there
is. The safe way is a bound parameter: the SQL is fixed in advance
with `?` placeholders, and the values travel separately, so the
database only ever treats them as values. Every query in this
project is parameterised, and the test suite feeds it the DROP
TABLE string to prove it lands as an ordinary (if odd) category.

## 3. Views — a stored question, not a copy

The review queue is not a table. Nothing is copied into it and
nothing has to be kept in sync. A view is a SELECT statement saved
under a name — `review_queue` is simply "the tickets where
review_needed is set" — and every time you query it, the database
answers the question fresh from the tickets table. Use a view when
several reports ask the same question, so the definition lives in
exactly one place and can never drift out of date.

## 4. Window functions — every row keeps its value, and gains one

GROUP BY collapses rows. Ask "tickets per day" with GROUP BY and
you get one row per day — the individual days are gone, folded
into the count. That is right for totals and useless for questions
like "is this week worse than last week?" or "what is the average
day *around* this day?", because those questions are about each
row in the context of its neighbours.

A window function does the aggregate without the collapse. The
rows all survive, and each one gains an extra column computed over
a "window" of related rows — the ones around it. Three live in
queries.py:

- `AVG(n) OVER (ORDER BY day ROWS BETWEEN 6 PRECEDING AND
  CURRENT ROW)` — each day keeps its own ticket count and gains
  the average of itself and the six days before it. That is the
  rolling average: spikes smooth out, real trends show through.
- `LAG(n) OVER (PARTITION BY category ORDER BY week)` — each
  category-week keeps its count and gains the previous week's
  count next to it, so the change is a subtraction, not a
  self-join. PARTITION BY restarts the window for each category,
  the way GROUP BY would group — except nothing is collapsed.
- `RANK() OVER (ORDER BY n DESC)` — each redaction type keeps its
  total and gains its league position. Tied types share a rank,
  because they genuinely are level.

The one-sentence version: GROUP BY answers "what is the total per
group?" and throws the rows away; a window function answers "what
is the total around each row?" and keeps them.
