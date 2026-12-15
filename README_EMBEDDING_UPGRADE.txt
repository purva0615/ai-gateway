Embedding quota upgrade
Merge gateway/ and tests/ into the existing project; do not delete existing folders.
Back up gateway/main.py first. Stop server before replacing files.
Run python -m pytest -q in an isolated test terminal without cloud environment variables.
No migration or dependency change is needed.
Embeddings are disabled unless SEMANTIC_CACHE=1 and EMBEDDING_FREE_CONFIRMED=1.
Only enable after independently confirming the Google project/model is free-only and billing is disabled.
Optional .env settings (defaults shown, not Google quota guarantees):
EMBEDDING_RPM=2
EMBEDDING_DAILY_REQUEST_LIMIT=20
EMBEDDING_DAILY_TOKEN_LIMIT=5000
EMBEDDING_MAX_INPUT_CHARS=4000
The token limit is implemented as a UTF-8 input byte budget, not actual provider tokens.
Global UTC fixed-window counters share the existing database; failed calls retain reservations.
Exact cache is unaffected. Semantic cache bypass does not bypass generation quotas.
Previous embedding calls are not counted retroactively. PostgreSQL concurrency and upstream limits are unverified.
