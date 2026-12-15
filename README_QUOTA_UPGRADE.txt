AI Gateway - quota accounting upgrade

Copy gateway/main.py, gateway/providers.py, gateway/quota.py and
tests/test_quota_accounting.py into the matching directories in your project.
Back up main.py and providers.py first. No db.py changes or migrations.

Application counters now reconcile successful terminal Groq/Gemini responses
with consistent provider-reported total_tokens. Provider token reservations
are not refunded; provider and application request counters are not refunded.
Validated overages are added to both application and provider token counters.
Uncertain, interrupted and failed attempts retain their reservations.
The original UTC accounting windows are retained. Existing counters are not
retroactively changed. The existing attempts table supplies the atomic
settlement guard. A process crash can leave an unsettled reservation; there is
no automatic crash-recovery refund. Do not manually reset active counters.

RECONCILE_APP_TOKENS=0 disables application token refunds (overage charging
and improved estimates remain active). Default is 1. Restart to change it.

For streams without a trustworthy terminal usage report, estimates count
UTF-8 bytes of generated content, reasoning and tool arguments rather than
entire response chunks. This is not exact provider tokenization. No additional
provider stream options have been enabled. Reported total_tokens may include
categories beyond prompt_tokens + completion_tokens; quota accounting uses
the validated total, while attempt analytics retain the reported breakdown.
The request estimate includes tool and response schemas but is not an exact
upper bound. External provider limits and billing controls remain necessary.
Embedding quota enforcement is not included in this upgrade.

Test offline in a separate CMD terminal with the venv activated. Clear inherited
DATABASE_URL, REDIS_URL, MODELS_JSON and set APP_ENV=development,
SEMANTIC_CACHE=0, SIMULATE_GROQ_FAILURE=0 before running python -m pytest -q.
Do not use this test terminal to start the live service without restoring its
environment; use the original server terminal. The original 14 tests plus 22
new test cases passed in an isolated SQLite environment with mock providers.
No real provider or Neon/Upstash requests were used in these tests.
