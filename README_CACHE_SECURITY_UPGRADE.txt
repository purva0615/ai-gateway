AI Gateway - public text cache security upgrade

Installation: stop server; back up gateway/main.py, tests/test_embedding_quota.py,
and scripts/cleanup.py. Merge the included gateway, tests and scripts folders
into the existing project. Keep all other files and original READMEs.

Add/update in .env (no duplicate keys):
SEMANTIC_CACHE_REUSE=0
CACHE_EPOCH=1
Keep EMBEDDING_FREE_CONFIRMED=0 until provider billing/free-tier eligibility is
verified. Existing SEMANTIC_CACHE and embedding budgets remain unchanged.

Exact cache requires app permission and X-Cache-Public: true. Only a single
plain user message and complete plain text primary-model response are cached.
Cache identity includes app, full payload, configured model identities/order,
client prompt label, embedding model, cache schema and operator epoch. Old
entries are no longer readable through the new key format; normal expiry applies.
The X-Prompt-Version header is a client label, not proof of a registered prompt
version. Bump CACHE_EPOCH when upstream model versions change under the same alias.
Fallback responses, truncated responses and tool/structured/streaming requests
are excluded. Cached responses return a minimal standard text completion, not
provider reasoning or extra metadata; usage reflects the original completion,
not a fresh provider request. Public marking is trusted, not a privacy classifier.
Leave caching disabled for private applications such as Finance and PulseWatch.

Experimental near-exact vector reuse requires SEMANTIC_CACHE=1,
SEMANTIC_CACHE_REUSE=1, EMBEDDING_FREE_CONFIRMED=1, configured quotas, and both
X-Cache-Public: true and X-Cache-Semantic: true. Only simple case-sensitive ASCII
word sequences differing by leading/trailing ASCII spaces are candidates;
cosine similarity must also be >=0.995. Arbitrary paraphrases are deliberately
not reused. This is a restrictive experimental feature, not proof of semantic
equivalence or a useful alternative to exact caching for most applications.
Do not enable it for sensitive or correctness-critical requests. No live provider
calls are needed to validate the upgrade.

Run from project root in isolated testing CMD:
python -m py_compile gateway/main.py gateway/cache_security.py scripts/cleanup.py tests/test_cache_security.py tests/test_embedding_quota.py
python -m pytest -q
Original reconstructed suite: 56 cases; added 29 cases; 85 passed offline.
Existing embedding tests now opt in explicitly and test safe near-exact matching;
UTF-8 quota calculation remains tested directly. Actual Windows collection may
include additional tests. PostgreSQL concurrency and real pgvector are untested.

Cleanup (optional, separate from installation):
python -m scripts.cleanup
Defaults to PREVIEW and loads DATABASE_URL from environment or .env; refuses
implicit database selection. No credentials printed. Reports expired entries,
expired/orphaned vectors (if table exists), and recognized fixed-window counters
older than 40 days. Does not delete live cache entries, monthly counters, usage
logs, prompts, keys, or evaluations. Review counts before any change.
To actually delete, stop all Gateway instances/writers and then explicitly run
python -m scripts.cleanup --apply
The transaction deletes vectors first, then expired cache entries and old
counters. No migrations or automatic cleanup are installed. PostgreSQL cleanup
was not exercised against Neon; preview first. Foreign key migration is separate.
Disabling application cache prevents future eligible requests but is not an
instantaneous revocation barrier for already-running requests or a data purge.
