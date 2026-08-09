# 🪽 Hermes Relay

A private Telegram control panel for a single Proxmox host. It lists allowlisted
QEMU VMs and performs **start**, **graceful shutdown**, and **graceful reboot**
through root-owned privileged helpers. It also provides a secure **Expiration
Registry** with reminders for proxies, devices, subscriptions, domains, servers,
and other dated objects.

It runs as a systemd service on the Proxmox host (not Docker) using Telegram
long polling — no inbound ports or public webhook.

---

## Top-level menu

Production (VM feature enabled):

```text
📊 Server Status
🖥 Virtual Machines
⏳ Expirations
```

Local development with `HERMES_VM_FEATURE_ENABLED=false`:

```text
📊 Server Status
⏳ Expirations
```

### Expirations menu

```text
⚠️ Expiring soon
📂 Records by type
➕ Add record
🔎 Search
⚙️ Reminder settings
```

Records are browsed **by object type**, not as a single mixed “all records” list.

### Supported record types

| Internal | Telegram label |
| --- | --- |
| `proxy` | 🌐 Proxies |
| `device` | 📱 Devices |
| `subscription` | 💳 Subscriptions |
| `domain` | 🌍 Domains |
| `server` | 🖥 Servers |
| `other` | 📦 Other |

Types are a fixed enum in the initial version. New predefined types can be added
later through migrations.

---

## Security model

1. **Telegram shows only VM ID, status, and uptime** — never names, IPs, RDP,
   GOST, or proxy data.
2. **The bot runs as unprivileged `hermes`** and never as root.
3. **`HERMES_VM_ALLOWLIST` is mandatory** — missing/empty/malformed values fail
   startup. There is no “allow all VMs” mode.
4. **A separate root-owned allowlist** at `/etc/hermes-relay/allowed-vms` is
   enforced by both helpers. The helpers never trust the bot.
5. **The bot never invokes `/usr/sbin/qm`, `lvs`, `pvs`, or `vgs`**. It only runs:
   - `sudo -n /usr/local/sbin/hermes-vm-list`
   - `sudo -n /usr/local/sbin/hermes-storage-status`
   - `sudo -n /usr/local/sbin/hermes-vm-control …`
6. **Helpers are self-contained**, use absolute paths, sanitize their
   environment, and do not import project code from `/opt/hermes`.
7. **Confirmations** are opaque, expiring (default 45s), one-time-use.
8. **Rate limits** (per authorized user):
   - **3 privileged VM actions / 60 seconds** (pending-action creation)
   - **10 VM list/details reads / 60 seconds** (helper-backed reads)
   - **10 Server Status reads / 60 seconds** (local `/proc` + storage helper)
   Concurrent list/status callbacks coalesce to one in-flight collection.
9. **Graceful only**: `qm start|shutdown|reboot`. No force stop/reset/destroy
   fallback on timeout or failure. Listing is **JSON-only** via
   `pvesh get /nodes/<node>/qemu` (no text `qm list` fallback).
10. **Broad `qm *` sudo is forbidden.** List helper is zero-argument in sudoers;
    control argv is validated inside the root-owned helper (no fragile wildcards).
11. **Production startup** requires the bot allowlist and
    `/etc/hermes-relay/allowed-vms` to match exactly when VMs are enabled.
12. **Expiration Registry is not a credential vault.** Do not store passwords,
    tokens, private keys, proxy credentials, card numbers, or private
    infrastructure IPs. Practical input validation rejects common secret markers.
13. **Only `ALLOWED_USER_IDS` may use the bot or receive reminders.**
14. Unauthorized users receive only `⛔ Access denied`.

---

## Architecture

```
bot/                        Telegram UI (no subprocesses, no raw SQL)
services/
  proxmox.py                calls hermes-vm-list only
  server_status.py          /proc + disk_usage + hermes-storage-status
  vm_control.py             calls hermes-vm-control only
  pending_actions.py        opaque VM confirmations
  expiration_pending.py     opaque registry confirmations (separate store)
  expiration_service.py     registry business logic
  reminder_service.py       reminder evaluation / snooze
  reminder_scheduler.py     background tick loop
  rate_limit.py             privileged-action rate limiting
database/                   async SQLite + migrations
repositories/               parameterized SQL
deploy/
  hermes-vm-list            root-owned read-only helper
  hermes-storage-status     root-owned LVM thin-pool / PV status helper
  hermes-vm-control         root-owned state-change helper
  backup-hermes-db          safe SQLite backup script
  hermes-db-backup.service  systemd oneshot backup
  hermes-db-backup.timer    daily backup timer
  allowed-vms.example
  verify-allowlists
  sudoers.example
  hermes-relay.service
```

Handlers stay thin. Date arithmetic, migrations, and SQL live outside Telegram
handlers.

---

## Database

Recommended production path:

```text
/var/lib/hermes-relay/hermes.db
```

| Path | Owner | Mode |
| --- | --- | --- |
| `/var/lib/hermes-relay` | `hermes:hermes` | `0750` |
| `hermes.db` | `hermes:hermes` | `0600` (created by the app) |

Schema versioning uses `schema_migrations`. Startup applies pending migrations
idempotently. Soft archive is the default removal path; permanent deletion is
not exposed in the Telegram UI.

Dates are stored as ISO `YYYY-MM-DD`. “Today”, days remaining, and reminder
scheduling use `HERMES_TIMEZONE` (default `UTC`).

---

## Expiration flows

### Add record

FSM steps: type → display name → expiration date → renewal period → reminder
mode → optional notes → confirmation preview. Confirmation uses an opaque
server-side pending action (details are not trusted from callback strings).

Supported date formats: `2026-09-18`, `18.09.2026`, `18/09/2026`. Impossible
dates are rejected.

### Edit / renew / archive

Editable fields: display name, expiration date, renewal period, reminder mode,
notes, pause/resume. Renew offers saved period, fixed offsets, calendar months /
years, or a custom date. Active records renew from the current expiration;
expired records renew from today. Archive requires confirmation. Permanent
delete is not available in Telegram.

### Expiring soon

Filter by type, then group by urgency: expired → today → next 7 days → next
window days. Filtering runs in SQL. Window default: 30 days (`EXPIRING_SOON_DAYS`,
also editable in Reminder settings).

### Search

Case-insensitive search over `display_name` and `notes` with length limits,
pagination, and parameterized SQL only.

---

## Reminders

Daily UTC digest schedule:

```text
Start 7 calendar days before expiration
Then once every UTC day (including overdue)
Until renewed / paused / archived / reminders disabled
Notification time: 07:30 UTC
```

At most one Telegram digest per allowed recipient per UTC day. Multiple records
are batched into that digest (split across messages only if Telegram’s size
limit would be exceeded). If nothing needs attention, nothing is sent.

Reminder settings menu:

```text
🌍 Reminder schedule
🕐 Notification time
📆 Expiring-soon window
```

The async scheduler starts with the bot, checks every
`REMINDER_CHECK_INTERVAL_SECONDS` (default 300), and stops on shutdown.
Polling interval is not notification frequency. Delivery state is
database-backed (`sent_reminders` with kind `daily` and a UTC date key).
Restarts do not resend today’s digest. A missed 07:30 UTC run may catch up later
the same UTC day within `REMINDER_CATCHUP_WINDOW_HOURS`; prior days are never
replayed.

Recipients are exactly `ALLOWED_USER_IDS`. Digests never include notes.
“Remind tomorrow” suppresses that record for the current recipient until the
next UTC day without creating a second message stream.

---

## Configuration

See [`.env.example`](.env.example).

| Variable | Default | Notes |
| --- | --- | --- |
| `HERMES_ENV` | `production` | `development` \| `production` \| `test` |
| `HERMES_VM_FEATURE_ENABLED` | `true` | `false` hides VMs; skips Proxmox helpers |
| `BOT_TOKEN` | — | Required |
| `ALLOWED_USER_IDS` | — | Required |
| `HERMES_VM_ALLOWLIST` | — | **Required when VM feature enabled** |
| `HELPER_COMMAND_PREFIX` | `sudo,-n` | Required when VM feature enabled |
| `HERMES_DATABASE_PATH` | `/var/lib/hermes-relay/hermes.db` | Absolute (or `./.local/...` in development) |
| `HERMES_TIMEZONE` | `UTC` | Validated IANA zone (reminders use UTC) |
| `EXPIRING_SOON_DAYS` | `30` | 1–365 |
| `REMINDER_CHECK_INTERVAL_SECONDS` | `300` | 30–3600 (dev may use 30) |
| `REMINDER_NOTIFICATION_TIME` | `07:30` | `HH:MM` in `HERMES_TIMEZONE` |
| `REMINDER_START_DAYS_BEFORE` | `7` | Daily digest start window |
| `REMINDER_CATCHUP_WINDOW_HOURS` | `36` | Same-UTC-day catch-up only |
| `EXPIRATION_PAGE_SIZE` | `8` | 5–10 |
| `EXPIRATION_NOTES_MAX_LENGTH` | `500` | |
| `RATE_LIMIT_MAX_CALLS` | `3` | Privileged VM pending-action creation |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | |
| `VM_READ_RATE_LIMIT_MAX_CALLS` | `10` | VM list/details helper reads |
| `VM_READ_RATE_LIMIT_WINDOW_SECONDS` | `60` | |

Helper executable paths are fixed in code and not overridable.

### Production `.env` permissions

```bash
sudo chown root:hermes /opt/hermes/.env
sudo chmod 0640 /opt/hermes/.env
```

Never commit `.env`. It must not be world-readable or writable by `hermes`.

---

## Install helpers and allowlist

```bash
sudo install -d -o root -g root -m 0755 /etc/hermes-relay

sudo install -o root -g root -m 0644 \
  deploy/allowed-vms.example \
  /etc/hermes-relay/allowed-vms
sudoedit /etc/hermes-relay/allowed-vms

sudo install -o root -g root -m 0755 \
  deploy/hermes-vm-control \
  /usr/local/sbin/hermes-vm-control

sudo install -o root -g root -m 0755 \
  deploy/hermes-vm-list \
  /usr/local/sbin/hermes-vm-list

sudo install -o root -g root -m 0755 \
  deploy/hermes-storage-status \
  /usr/local/sbin/hermes-storage-status

# Keep bot env and root allowlist in sync (also enforced at production startup):
sudo deploy/verify-allowlists /opt/hermes/.env /etc/hermes-relay/allowed-vms
```

---

## Database directory and backup

```bash
sudo install -d -o hermes -g hermes -m 0750 /var/lib/hermes-relay
sudo install -d -o hermes -g hermes -m 0750 /var/lib/hermes-relay/backups

sudo install -o root -g hermes -m 0750 \
  deploy/backup-hermes-db \
  /opt/hermes/deploy/backup-hermes-db

# Optional daily timer (runs as hermes, no root bot privileges):
sudo cp deploy/hermes-db-backup.service /etc/systemd/system/
sudo cp deploy/hermes-db-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hermes-db-backup.timer
```

Manual backup:

```bash
sudo -u hermes /opt/hermes/deploy/backup-hermes-db
```

Restore (stop the bot first):

```bash
sudo systemctl stop hermes-relay
sudo -u hermes cp /var/lib/hermes-relay/backups/hermes-YYYYMMDDTHHMMSSZ.db \
  /var/lib/hermes-relay/hermes.db
sudo chmod 0600 /var/lib/hermes-relay/hermes.db
sudo systemctl start hermes-relay
```

The bot does **not** expose a Telegram “download database” action.

---

## Sudoers

```bash
sudo cp deploy/sudoers.example /etc/sudoers.d/hermes-relay
sudo chmod 0440 /etc/sudoers.d/hermes-relay
sudo visudo -c -f /etc/sudoers.d/hermes-relay
sudo -l -U hermes
```

Granted to `hermes` only:

```text
/usr/local/sbin/hermes-vm-list ""              # zero arguments
/usr/local/sbin/hermes-storage-status ""       # zero arguments
/usr/local/sbin/hermes-vm-control              # argv validated inside the helper
```

Control helper argument wildcards are **not** used in sudoers: matching dynamic
VMIDs safely is fragile across sudo versions. The root-owned helper remains the
strict boundary for `start|shutdown|reboot <vmid>` plus the root allowlist.

Not granted: `qm *`, `lvs`/`pvs`/`vgs`, shells, `python *`, `ALL`, `SETENV`,
`sudoedit`, backups as root.

---

## systemd

```bash
sudo cp deploy/hermes-relay.service /etc/systemd/system/hermes-relay.service
sudo systemctl daemon-reload
sudo systemctl enable --now hermes-relay
```

`ReadWritePaths` includes `/opt/hermes` and `/var/lib/hermes-relay`.
**`NoNewPrivileges=no`** remains necessary for `sudo -n` VM helpers.
Additional hardening: `RestrictRealtime`, `UMask=0027`,
`RestrictAddressFamilies`, `MemoryDenyWriteExecute`, empty `AmbientCapabilities`.

---

## Sensitive-data policy

The Expiration Registry stores operational metadata only (display name, type,
dates, renewal structure, optional short notes). It must not become a secrets
vault. Creation screens warn:

```text
Do not enter passwords, tokens, credentials, IP addresses, or private keys.
```

Practical validation rejects markers such as `BEGIN PRIVATE KEY`, `BOT_TOKEN=`,
`PASSWORD=`, `SECRET=`, `API_KEY=`, and private IPv4 patterns. Detection is not
perfect — operators must still avoid pasting secrets.

Audit events store only sanitized metadata (user IDs, action types, record IDs,
changed field names, result categories). Notes and exception bodies are not
stored in audit rows.

---

## Operational troubleshooting

| Symptom | Check |
| --- | --- |
| Bot exits at startup | `.env` validation; journalctl for `Configuration error` (no secrets printed) |
| Unable to load records | DB path writable by `hermes`; directory `0750`; migrations in journal |
| Reminders missing | timezone, notification time, `ALLOWED_USER_IDS`, item status active, reminder mode |
| Duplicate reminders after restart | should not happen — inspect `sent_reminders` uniqueness |
| VM actions fail | helpers, sudoers, dual allowlists (`deploy/verify-allowlists`) |

---

## Local development

Hermes can run on a Linux workstation for Expiration Registry testing through the
real Telegram bot **without** Proxmox, sudo, or VM helpers.

### Config precedence

Highest wins:

1. Process environment variables
2. Optional gitignored `.env.development` (non-secret overrides)
3. Gitignored `.env` (`BOT_TOKEN`, `ALLOWED_USER_IDS`, and base config)

Neither file is rewritten by Hermes. Keep secrets only in `.env`.

Copy the non-secret template if useful:

```bash
cp .env.development.example .env.development
```

Typical local values (also in `.env.development.example`):

```env
HERMES_ENV=development
HERMES_VM_FEATURE_ENABLED=false
HERMES_DATABASE_PATH=./.local/hermes-dev.db
REMINDER_CHECK_INTERVAL_SECONDS=30
```

Development mode does **not** disable Telegram authorization, allowlists,
callback checks, SQL parameterization, reminder deduplication, confirmations,
or secret/audit sanitization.

### Setup and run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

mkdir -p .local

# Existing ignored .env already contains BOT_TOKEN and ALLOWED_USER_IDS.
# Add development overrides there or via .env.development (see above).

python scripts/seed_dev_data.py

# Start Hermes (long polling). Stop any other instance using the same bot token first.
make dev
# equivalent: ./scripts/run_dev.sh
# equivalent: python app.py   # with HERMES_ENV=development and VM feature off
```

Other helpers:

```bash
python scripts/seed_dev_data.py --reset   # wipe only the .local DB, then reseed
make seed-dev
make seed-dev-reset
make dev-reset                           # remove .local/ only
```

### Reminder smoke test

Scheduler polling may be every 30 seconds locally. Delivery still follows
`REMINDER_NOTIFICATION_TIME` once per day (business rule unchanged).

1. Set `REMINDER_NOTIFICATION_TIME` to a few minutes ahead in `HERMES_TIMEZONE`.
2. Restart Hermes (`make dev`).
3. Confirm a Telegram reminder arrives for a seeded due record.
4. Restart again and confirm the same reminder is not duplicated.

### Manual Telegram checklist

1. Open the bot.
2. Confirm only `⏳ Expirations` is shown locally.
3. Open `📂 Records by type`.
4. Verify counts.
5. Open Proxies and test pagination.
6. Open Expiring soon and test filters.
7. Add a new test record.
8. Edit it.
9. Renew it.
10. Snooze a reminder.
11. Search for seeded records.
12. Archive a record.
13. Restart the bot and confirm database persistence.
14. Test a real Telegram reminder using a notification time a few minutes ahead.
15. Restart again and confirm the same reminder is not duplicated.

**Limitation:** only one long-polling process may use a given bot token. Do not
start a second local instance while another Hermes process (or production) is
already polling with the same token.

### Tests / lint

```bash
python3 -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
python -m pytest
ruff check .
ruff format --check .
python -m compileall -q app.py bot config database models repositories services utils tests scripts
```

mypy and bandit are not configured in this repository.

---

## Remaining risks / limitations

- Anyone who can run commands as OS user `hermes` can invoke the two VM helpers
  and read the SQLite database.
- VM pending actions and FSM drafts are in-memory (lost on restart).
- Registry confirmations are also in-memory pending actions.
- Bot and helper VM allowlists must match; production startup refuses to start
  when they differ. Still run `deploy/verify-allowlists` after edits.
- Secret-looking input detection is heuristic, not complete.
- Reminder delivery depends on Telegram reachability and users not blocking the bot.
- Audit integrity depends on journald / host access controls.
