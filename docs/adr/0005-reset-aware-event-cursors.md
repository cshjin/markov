# Reset-aware event snapshots

The preview uses ordered, snapshot-relative event cursor positions with stable
event IDs and an explicit reset condition. A bare auto-increment sequence can be
allocated before a PostgreSQL transaction commits and then arrive behind a reader's
watermark; validating the cursor's current ordinal detects that insertion without
introducing a global writer lock into existing task/fleet lock orders. Clients
refetch authoritative state on reset and do not replay effects. This trades an
indexed per-space ordering query for simple, honest late-commit recovery; sequence
positions are not immutable event identity or an unlimited-scale transport promise.

Later, the wait endpoints ([ADR 0007](0007-wait-endpoint-and-message-attachments.md))
added a global, commit-ordered `seq`. It uses the single counter row this record
avoided, but locks it only as the last lock each writer takes before commit, so it never
enters the task and fleet lock orders. This feed's cursors are unchanged and still
detect late commits by position.
