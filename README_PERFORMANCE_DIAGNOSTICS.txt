AI Gateway — cloud performance diagnostics upgrade

Replace scripts/cloud_performance_probe.py. Add scripts/performance_diagnostics.py
and tests/test_performance_diagnostics.py. No Gateway backend, schema, timeout,
quota, provider or dependency changes. Keep normal server stopped.

Test offline first (same offline environment settings as previous test):
  python -m py_compile scripts\cloud_performance_probe.py scripts\performance_diagnostics.py tests\test_performance_diagnostics.py
  python -m pytest -q tests/test_cloud_performance_probe.py tests/test_performance_diagnostics.py
  python -m scripts.cloud_performance_probe --offline --samples 4 --output cloud_diagnostic_offline.json
Expected: 19 targeted tests, offline passed:true. Full regression: 290 tests.

After confirming Neon and Upstash free allowance and no paid fallback, in CMD:
  set /p "CONCURRENCY_DATABASE_URL=Paste direct Neon connection string: "
Paste raw direct Neon TLS URL (no quotes/psql wrapper). Existing .env REDIS_URL
is read by the runner. Validate as before if necessary. Then run ONCE:
  python -m scripts.cloud_performance_probe --cloud --confirm-free --samples 6 --output cloud_diagnostic_report.json
  set CONCURRENCY_DATABASE_URL=
  set CLOUD_PERFORMANCE_REDIS_URL=
Upload cloud_diagnostic_report.json even if passed:false; do not auto retry.
No extra cloud commands are added by the diagnostic instrumentation. The
existing bounds remain: 18 measured requests by default, 23 submissions
including checks, max 32 logical Redis EVAL calls, max 4 concurrent clients.
No external LLM inference. Temporary schema and exact Redis key cleanup as before.
Cloud execution and Windows timing not verified in the upgrade environment.

Schema version 2 additions (per measured phase):
- failure_categories: fixed HTTP error categories or allowlisted exception class;
  unknown errors are generic. No raw bodies, credentials or exception strings.
- all_response_latency_ms: includes failed requests; original latency_ms remains
  successful requests only.
- components.event_loop_lag_ms: periodic 25 ms scheduling-delay samples. Values
  measure lateness of a running loop task, not network latency; severe blocking
  can reduce sample count. Sampling may overlap phase boundaries slightly.
- SQL cursor execution, pool acquisition, driver commit and rollback timings
  split into event_loop and other_thread. Pool acquisition includes pre-ping;
  timings overlap and must not be added to derive request latency. Cursor timing
  counts completed statements; failed cursor operations are counted separately.
- diagnostic_counts: Redis exception classes, SQL driver exception classes,
  completed SQL operations by fixed leading keyword (no statements/parameters).
  SQL errors include driver errors observed by SQLAlchemy handle_error, not all
  application exceptions. Redis latency includes scheduling, client and network;
  no measurement of standalone Upstash server execution or causal attribution.
  Counts are aggregated per phase, not correlated with individual request IDs.

This is a diagnostic-only upgrade. It is not a performance fix and cannot prove
that event-loop blocking caused the prior 503. Failed phases still stop the
benchmark and cleanup runs. No retries, rate limit bypass or timeout changes.
