Production PostgreSQL CA compatibility patch

Production DATABASE_URL accepts sslrootcert=certifi or sslrootcert=system.
The certifi selector is Gateway-specific and must not be passed directly to
libpq. gateway.db.connect resolves it to the installed certifi bundle using
SQLAlchemy connect_args; both runtime and Alembic use this shared function.
Full certificate and hostname verification and gssencmode=disable remain required.
Development URLs are unchanged. Redis configuration is unchanged.
No new dependencies or migrations. Missing/empty certifi bundle fails closed.
11 focused offline tests passed with mocked engine construction and SQLite;
actual production driver connection and full regression must be run on Windows.
