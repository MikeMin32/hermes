# Subscription synchronization

VM Control is authoritative. Hermes delivers Telegram reminders and accepts
Telegram edits, then sends those edits to VM Control before saving them.

`services/subscription_inventory.py` reads SQLite and reports every row. It
does not write. Rows already linked to VM Control are `already-linked`.
Other supported rows are `create`. A pull later sets `external_source` and
`external_id` on the same SQLite row when the imported record carries that
row's id, so reminder history stays with the row.

`services/sqlite_backup.py` uses the SQLite backup API, checks integrity,
and restores into a temporary database. Keep backup files outside the
repository and mode `0600`.

Proxy synchronization is unchanged. Subscription pulls never archive proxy
rows, and proxy pulls never archive rows marked as subscriptions.

Production deployment commands are in the VM Control file
`docs/production-rollout.md`. This repository does not run in Docker.
