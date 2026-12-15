# Verification record — 15 December 2026

| Test | Evidence |
|---|---|
| Full Windows regression | 603 passed, 20 deprecation warnings, 122.22 s, exit 0 |
| Prior dependency audit | 33 installed packages, 0 reported vulnerabilities/skipped; before CA patch (no dependency change) |
| Prior staged Gitleaks | 0 findings before release configuration changes |
| Prior Bandit | 26 findings, 0 high; reviewed categories; refresh before publication |
| Live Neon TLS | verify-full with Certifi succeeded; system CA failed on Windows; Gateway connection + query 2.679 s |
| Upstash TLS | PING, certificate required and hostname check true, 0.62 s |
| Distributed abuse | six concurrent calls, two limiter instances, three accepted and three rejected; TTL and natural expiry verified; missing Redis simulated |
| Production in-process lifecycle | five endpoint checks, 2.95 s |
| Linux image | 25 pinned packages, pip check clean, UID 10001, 269609993 bytes reported; .env/.git/tests absent |
| Isolated container | four endpoints 200; SQLite migrations and shutdown exit 0 |
| Production container | readiness 11.562 s; migration check 3.74 s; seven endpoint checks; HSTS present; exit 0, no OOM, removed |

## Performance and AI evidence
Cloud-backed benchmark uses local loopback Uvicorn, isolated Neon schema/Redis keys and deterministic demo delay, not live LLM. Six samples per concurrency phase. At concurrency four: baseline 0.37 rps, p95 13357.32 ms; optimized 0.95 rps, p95 4842.52 ms. SQL statements/request 20 to 13; sequential latency target missed (final mean 2967.44 ms). Event-loop SQL moved to bounded workers; SQLite local results regressed in some runs. Not a capacity guarantee.

General model evals 5/5 each and tool calls 2/2 each for Groq and Gemini on small synthetic datasets. Reported token counts differ, not measured monetary savings or general model superiority. Advisor is evidence-limited and not automatic routing. Real managed prompt and streaming calls verified locally; Gemini streaming usage absent in one case, estimated accounting retained. Semantic cache demonstrated with real embeddings and demo generation for near-exact whitespace variation, not general paraphrase reuse.

## Remaining evidence
Final staged scan after release changes, GitHub CI, public HTTPS/proxy, real hosted inference, complete Compose stack, image OS vulnerability scan and continuous monitoring not yet verified. Tests are not code coverage. Production container test used fixture provider credentials, no generation. No paid operations intended; account billing status must be checked by owner.
