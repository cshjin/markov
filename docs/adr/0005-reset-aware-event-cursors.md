# Reset-aware event snapshots

The preview uses ordered, snapshot-relative event cursor positions with stable
event IDs and an explicit reset condition. A bare auto-increment sequence can be
allocated before a PostgreSQL transaction commits and then arrive behind a reader's
watermark; validating the cursor's current ordinal detects that insertion without
introducing a global writer lock into existing task/fleet lock orders. Clients
refetch authoritative state on reset and do not replay effects. This trades an
indexed per-space ordering query for simple, honest late-commit recovery; sequence
positions are not immutable event identity or an unlimited-scale transport promise.
