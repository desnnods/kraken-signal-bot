# A.T.L.A.S. separate paper-system integration

## PR 1 — independent Telegram health monitor

Manual, read-only watchdog checks the latest committed scanner inputs,
including missing/future/stale inputs, empty observed markets, partial
sources, learning errors and missed explicitly expected scan deadlines.
Zero candidates in a valid market scan is not an error. When scanner is
paused/manual, omit expected slot. Staleness can still be inspected.
Notifications are dry-run unless explicitly opted in. The previous health
artifact is used to deduplicate/retry alerts and report recovery.
The manual workflow is independent of the scanner and has read-only
repository permissions. No production schedule is changed. To detect a
miss when Actions itself is unavailable, use an independently scheduled
watchdog once its expected cadence and external execution are approved.
