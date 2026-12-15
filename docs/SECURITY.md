# Security model and limitations

- Random hashed application keys, admin bearer token, revocation, rotation and tenant predicates. Admin has full access; no public identity/RBAC/MFA.
- Bounded ASGI admission, 128 KiB body limit, 15 s body timeout, JSON depth checks, sanitized errors and strict tool envelope validation. No comprehensive nested tool schema validation or prompt injection prevention.
- Shared Redis rate limits fail closed; local per-peer limits and concurrency are per process. Global auth exhaustion can affect legitimate users; no DDoS or distributed concurrency guarantee.
- Production requires verified PostgreSQL TLS (system or installed Certifi CA), authenticated rediss, explicit approved free model catalog and conservative provider caps; no demo or insecure fallback. HTTP provider requests disable environment proxies and redirects.
- UI credentials memory-only, safe rendering, no-store, CSP, origin checks and production HSTS. External proxy/network security still needs hosted testing.
- Metadata logs by default; public cache/templates may store content. Never send private user data to free LLM APIs. Clients own tool execution, permission checks and domain correctness.
- No exactly-once upstream processing or billing guarantee. Free-tier account settings must be confirmed independently.
- Non-root container, explicit source COPY, pinned Python package versions; image OS vulnerability scan, hash-pinned wheels and independent penetration testing not completed. No claim of security certification.
