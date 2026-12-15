# Interview preparation — AI Gateway

## 60-second explanation
I built a FastAPI gateway to centralize LLM access for two planned independent applications. It routes approved models, enforces per-app and provider quotas, records metadata, exposes client analytics and supports streaming and tool-call passthrough. PostgreSQL provides atomic durable budget admission and Redis shared rate limits. I measured a bottleneck in blocking database calls, moved inference DB operations to bounded workers and reduced SQL operations. I validated a non-root Linux container with live Neon/Upstash and 603 passing Windows tests. Hosting and client integrations are separate milestones.

## Questions to practice (explain in your own words)
| Question | Key reasoning |
|---|---|
| Why gateway instead of direct API calls? | Central policy, keys, telemetry and provider abstraction; extra hop and failure domain. |
| How does tenant isolation work? | Key hash maps to app; ownership predicates; app counters shared across keys; not full RBAC. |
| How prevent quota races? | Conditional UPSERT RETURNING, transaction rollback on cap rejection; reservations precede provider call. |
| Why not refund every failure? | Timeout may still consume upstream tokens; unknown usage stays conservative. |
| Why Redis and PostgreSQL? | Redis expiring shared windows; PostgreSQL durable counters and metadata; fail closed. |
| How handle partial SSE failure? | No fallback after output; error event, no success DONE, retain uncertain reservation. |
| What was the performance bottleneck? | Synchronous SQL on event loop; measured loop lag, bounded workers, reduced SQL round trips. Small samples, sequential target missed. |
| Is semantic caching safe? | Opt-in public scope, app/model/prompt separation, strict near-exact guard plus similarity; not a general equivalence detector. |
| Why not auto-select winner of evals? | Tiny datasets and provider token differences; advisory only until stronger evidence. |
| How does tool calling work? | Gateway forwards schemas/calls; client validates allowlist and arguments, executes tools, returns tool result. |
| What if Gateway goes down? | Planned PulseWatch core checks and incidents remain independent; AI explanation optional. |
| What would you change at scale? | Durable job queue, coordinated leases, DB aggregation, independent security review, load tests and reliable paid infrastructure if budget permits. |

Study order: trace a chat request in gateway/main.py; read quota.py and db_worker.py; inspect providers.py and abuse.py; review migrations and tenant tests; explain prompt/cache and telemetry; demonstrate dashboards and Docker startup. Reproduce a demo fallback and revocation. Do not claim implementation of Finance/PulseWatch until built. Resume claims should match measured evidence and your own contribution.
