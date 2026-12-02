# Systemd tools: which one to use

These inspect systemd units, timers, and journald logs read-only as the current user. Prefer them to proposing `systemctl status`, `systemctl --failed`, or `journalctl` in the user's shell.

- **What is broken right now?** Start with `failed`, then `status` on the failing unit, then `journal_unit` with a small line count (e.g. 50) for more detail.
- **Broad system errors:** Use `journal_errors` (50–100 lines) to spot recent errors across units.
- **Listing units or timers:** Use `list_units` filtered by type and state, or `timers` for scheduled jobs.

Note: `systemctl status` exits with code 3 when a unit is inactive (normal) and 4 when a unit does not exist. Depending on user permissions, `journalctl` may only show logs readable by the current user.
