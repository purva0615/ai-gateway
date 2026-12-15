AI Gateway v1 — bounded offline performance probe

Installation: merge scripts/performance_probe.py and tests/test_performance_probe.py into the existing project. No existing source files are replaced. No migrations or new dependencies. Run from the project root using the existing virtual environment. Stop the normal Gateway first to reduce measurement interference.

  python -m pytest -q tests/test_performance_probe.py
  python -m pytest -q
  python -m scripts.performance_probe

Expected 4 probe unit tests and 271 total tests on the supplied source baseline. The probe starts a separate Uvicorn instance on an ephemeral loopback port, creates temporary SQLite WAL databases and synthetic app credentials, and shuts down afterward. It never reads .env and overrides inherited live database/model settings before importing gateway.main. Redis, semantic cache and report scheduler are disabled; only a demo adapter is registered. No external model calls, no production data writes. Run in a fresh Python process. It uses the installed uvicorn, httpx, sqlalchemy and standard library only.

Default: 12 measured sequential requests, then 12 measured requests with four client threads, 50 ms artificial adapter delay, plus warmup, quota rejection, streaming, real TCP client disconnect, recovery, and telemetry checks. Successful HTTP 200 demo responses only contribute to latency/throughput. Samples per phase: 4–40; concurrency: 1–8; artificial delay: 0–250 ms. No automatic retries. Optional higher bounded run:

  python -m scripts.performance_probe --samples 40 --concurrency 8 --output performance_report_8.json

Default output performance_report.json is overwritten on a subsequent run; use --output to retain separate runs. The JSON includes an overall passed flag, status counts, nearest-rank P50/P95/P99, phase elapsed time and process CPU seconds, successful requests/sec, whole-process peak RSS or Windows peak working set (null if unavailable), SQLite pool checkout count/peak outstanding checkouts across the whole probe, normal SSE completion, quota rejection, client cancellation and retained reservation. It exits 1 for failed measured checks. Unexpected startup/runtime failures may abort before a report is written. The normal Gateway files and database are not used for test requests. No secrets are included in the JSON. The report is a local engineering benchmark, not a production capacity estimate.

Limits: a single process hosts the server and load generator, so CPU and memory are combined and peak memory includes startup. Pool checkouts are not connection wait times; peak and active counts include setup and verification. Client first-SSE timing is not first user-visible answer-token latency. The delayed demo is not a real model. Small-sample tail percentiles are noisy; with 12 samples p95/p99 equal the observed maximum. The probe uses local SQLite only; it does not measure Neon or Upstash latency/pool performance. Use the existing isolated PostgreSQL+Redis concurrency verifier separately if required; do not direct this load runner at cloud services. No sustained load, soak test, or production SLA is established.

Example outputs in this archive are from the Linux test environment, not your Windows laptop. Actual timing varies with machine and load.
