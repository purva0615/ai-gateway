# Architecture
```mermaid
flowchart TD
 F[Finance backend - planned] -->|App key| G[Gateway]
 P[PulseWatch backend - planned] -->|App key| G
 U[Admin and client dashboards] --> G
 G --> A[Bounded admission and authentication]
 A --> Q[Routing and atomic quota admission]
 Q --> C[Public opt-in cache / provider adapters]
 C --> L[Groq and Gemini]
 A --> R[(Redis fixed windows)]
 Q --> D[(PostgreSQL / local SQLite)]
 C --> D
 G --> W[Bounded database workers]
 W --> D
 P -. future health checks .-> G
 P -. future health checks .-> F
```
Each backend owns its own database. PulseWatch's planned core monitoring must operate even if the Gateway is down; AI analysis is optional. No shared DB or cross-app keys.

Authentication checks hashed keys and tenant ownership. ASGI admission rejects excess work before body intake. Body limits, validation, capability/context filtering, explicit model selection and bounded fallback protect upstream calls. Redis provides shared fixed-window auth/management and inference rate limits; concurrency admission is per process. Atomic database UPSERTs reserve estimated input plus maximum output per attempt. Trusted usage can reconcile app budgets; provider budgets remain conservative. Unknown usage and failed attempts retain reservations. No exactly-once provider execution. SSE fallback is allowed only before first output. Database sessions are owned by bounded worker threads for inference paths. Telemetry stores metadata; explicit public cache and templates can store content. pgvector candidates are scoped by app/model/payload and require a near-exact text guard, not generic paraphrase equivalence.

Reports are bounded snapshots, not durable workflow jobs. Scheduled slots are deduplicated; sleeping hosts may miss slots. No production-scale availability claim.

```mermaid
erDiagram
 APPLICATIONS ||--o{ API_KEYS : owns
 APPLICATIONS ||--o{ REQUESTS : sends
 REQUESTS ||--o{ ATTEMPTS : contains
 APPLICATIONS ||--o{ PROMPTS : owns
 APPLICATIONS ||--o{ CACHE_ENTRIES : owns
 CACHE_ENTRIES ||--o| CACHE_VECTORS : optional
```
