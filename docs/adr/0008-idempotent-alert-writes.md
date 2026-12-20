# ADR-0008: Alerts are unique per rule and edit, written with ON CONFLICT DO NOTHING

## Status
Accepted

## Context
The consumer does not commit Kafka offsets by hand; aiokafka commits them on a timer every
few seconds. If the consumer stops after it has written an alert and before the offset is
committed, it reads the same edit again on restart, and the rule fires again on it.
`fired_alerts` had no column that identified the edit, and no unique constraint, so a
Threshold alert was written twice. A Window-Count alert was nearly safe by accident: the
Redis window counts each `event_id` once and the alerted marker (ADR-0007) blocks a second
alert, but nothing in the table itself stopped a duplicate.

## Decision
`fired_alerts` stores the edit's `event_id`, which is the same on every delivery (ADR-0003),
and has a unique constraint on `(rule_type, rule_id, event_id)`. `record_alert` inserts with
`ON CONFLICT DO NOTHING`, so a second delivery of the same edit is a no-op, and returns
whether a row was written. The project has no migration tool, so `create_tables()` adds the
column and the unique index to a database created before this change with
`ADD COLUMN IF NOT EXISTS` and `CREATE UNIQUE INDEX IF NOT EXISTS`.

## Alternatives considered
- **Unique on `event_id` alone**: simpler, but wrong. One edit can trip several rules (two
  Threshold rules, or a Threshold and a Window-Count rule), and each is its own alert.
- **Commit offsets by hand after each alert is written**: narrows the gap but cannot close it.
  The write and the offset commit go to two different systems, so a crash between them still
  repeats the edit. It also costs a broker round trip per message.
- **Check for an existing row before inserting**: two steps instead of one, and two consumers
  could both pass the check. The database constraint holds in every case.
- **Kafka transactions / exactly-once**: covers Kafka-to-Kafka pipelines, not a write to
  Postgres.

## Consequences
- Processing stays at-least-once; storage of alerts becomes idempotent. Stream statistics in
  Redis can still count a replayed edit twice, which is acceptable for approximate live
  numbers.
- Rows written before this change have no `event_id`. Postgres does not compare NULLs in a
  unique constraint, so they never conflict with each other or with new rows.
- A future migration tool should take over the two upgrade statements in `database.py`.
