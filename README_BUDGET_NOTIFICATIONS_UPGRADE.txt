Budget notifications v1

Stop Gateway, back up changed files, merge this archive into project root.
No new dependencies or environment settings. New migration 0005_budget_notifications.
Run offline pytest and scripts.verify_concurrency --sqlite first. Then preview
python -m scripts.migrate_budget_notifications
Only after checking backup/restore availability and preview, run with --apply.
Repeat preview; expect revision 0005_budget_notifications and both tables plus
window uniqueness constraint. Then repeat live isolated concurrency verifier.

Application-key endpoints:
GET /v1/notifications/settings
PUT /v1/notifications/settings (full replacement, strict JSON)
  {"enabled":true,"daily_threshold":25,"monthly_threshold":80}
GET /v1/notifications?limit=20&unread_only=false
PATCH /v1/notifications/{notification_id}/read (no body, idempotent)
All application keys for a given app can manage these settings/history. No
admin hard-limit changes allowed via these endpoints. Defaults disabled,
80 percent daily and monthly. Thresholds are integers 1..100. UTC windows.

Warnings generated on successful reservation transaction, on settlement
when trusted usage exceeds reservation, on settings save, and on admin
hard-limit changes. A warning records the accounted usage and threshold at
that time, including in-flight/conservative reservations. Later refunds do
not remove warnings. One per app/window type/window key, even if the threshold
is changed, disabled, enabled or notification marked read. Warnings never
increase limits. Rejected reservations roll back warning writes. Database
failure may fail admission/settlement; warning writes are not out-of-band.
No background polling, email, webhook, Slack or push delivery. Client polls
API; future dashboard can show unread warnings. Changes made outside normal
API paths are not observed until next evaluation. A concurrent settings
change and reservation may miss an immediate crossing until next evaluation;
no guarantee of instantaneous delivery. History listing bounded to 100 most
recent records; no pagination or retention cleanup added in this release.
Old windows are not retroactively notified. No extra LLM calls.
