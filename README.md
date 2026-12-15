# AI Gateway v1

A multi-tenant LLM infrastructure portfolio project for independently deployed Finance and PulseWatch backends. A FastAPI gateway centralizes provider routing, quota admission, prompt versioning, public-only caching and observability. Admin and client dashboards use bundled HTML/CSS/JavaScript (not React).

## Highlights
- OpenAI-compatible subset: Groq and Gemini, SSE, tool definitions and JSON output; explicit aliases or automatic fallback.
- Hashed application keys, rotation/revocation, tenant-scoped telemetry and management, atomic quota reservations in PostgreSQL, Redis fixed-window limits and bounded admission.
- Versioned runtime prompts, exact cache and optional conservative pgvector near-exact reuse; public synthetic data only.
- Usage analytics, deterministic recommendations, in-app budget notifications and scheduled report snapshots.
- Separate evaluation runner and advisory model comparisons; no automatic learning or model training.
- Non-root Docker runtime, verified TLS, migrations and production configuration preflight.

## Quick start (Windows CMD)
```cmd
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements-dev.lock.txt
copy .env.example .env
python scripts/start.py
```
Copy the example only on a fresh checkout; never overwrite an existing secret configuration. On Linux/macOS use `source .venv/bin/activate` and `cp` instead. Open http://127.0.0.1:8000, retrieve `data/admin-token` privately (unless ADMIN_TOKEN was set), register an app and issue its key. `/client` accepts an app key. Demo models are deterministic simulations. For demo fallback use `[simulate-503]` with a demo-only auto policy. Development API schema is `/openapi.json`; production docs are disabled.

```sh
python -m pytest -q
```
Run tests in an isolated environment without live credentials or database URLs. Local Compose is optional and uses its own PostgreSQL/Redis and demo configuration, not your cloud .env; full Compose stack not yet verified.

## Evidence (15 December 2026)
| Check | Observed result |
|---|---|
| Windows full regression | 603 passed, 20 warnings, 122.22 s |
| Linux production image | Python 3.13.12, 25 pinned packages, UID 10001, 269.61 MB reported size |
| Production container with live Neon/Upstash | 7 endpoint checks, 11.562 s readiness, graceful exit 0 |
| Distributed limiter | Two instances, six attempts, shared limit three, three admitted/three rejected |
| Cloud-backed synthetic benchmark | 4 concurrent clients: 0.37 to 0.95 requests/s; p95 13.36 to 4.84 s; 20 to 13 SQL statements/request |

Benchmarks use tiny bounded synthetic samples, not production capacity or SLAs. See [verification](docs/VERIFICATION.md) for scope and caveats.

## Documentation
[Architecture](docs/ARCHITECTURE.md) · [API](docs/API_GUIDE.md) · [Deployment](docs/DEPLOYMENT.md) · [Security](docs/SECURITY.md) · [Interview guide](docs/INTERVIEW_GUIDE.md)

Hosted deployment and GitHub CI execution are not yet verified. This is a controlled portfolio demo, not a certified production SaaS. No paid fallback. Free tiers can change or sleep; never enable billing for this demo. Keep provider credentials server-side and never send private finance or incident data to free LLM tiers.
