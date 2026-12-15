AI Gateway optional IPv4 PostgreSQL connection policy

Replace gateway/db.py and tests/test_startup_schema_policy.py; add tests/test_database_ipv4.py. The schema policy test includes the synthetic production admin token fix. No migrations or new dependencies.

Set DATABASE_PREFER_IPV4=1 in .env on affected Windows network. Default (unset or 0) preserves normal address selection. Clear CMD overrides before startup. Keep original DATABASE_URL, SSL and authentication options unchanged. Do not append a fixed hostaddr. AUTO_CREATE_SCHEMA=0 remains recommended with scripts/start.py.

SQLAlchemy do_connect resolves IPv4 for each new physical psycopg connection (not each pool checkout). It deduplicates DNS addresses and passes parallel host, hostaddr and port lists to psycopg for native failover. Original hostname remains available for SNI and certificate validation. DNS failure or absence of IPv4 fails closed with a sanitized OperationalError; disable the policy to use normal dual-stack resolution. Explicit hostaddr, service, multi-host, Unix sockets and positional DSNs are preserved. Existing per-address timeout and migration subprocess bounds remain; DNS and whole runtime startup are not subject to one hard deadline. Multiple IPv4 addresses can still cause delays if unreachable. No global network changes.

Verification: 45 focused tests passed locally using reconstructed project, mocked PostgreSQL connection parameters and real SQLite; no psycopg installation in this test environment, so native failover/TLS handshake and Windows live behavior are not verified by these tests. Run focused suite on actual Windows project then normal startup and repeat readiness. Do not claim live failover verified. No live provider calls needed.
