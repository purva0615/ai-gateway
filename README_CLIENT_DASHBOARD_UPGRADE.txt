AI Gateway v1 — Client dashboard upgrade

Replace gateway/main.py and static/index.html. Add static/client.html,
static/client.css, static/client.js and tests/test_client_portal.py.
No schema migration, package installation, or provider request required.

Stop the server, back up the two replaced files, merge the ZIP at project root.
With DATABASE_URL, REDIS_URL and MODELS_JSON cleared in the test CMD and demo
configuration enabled, run python -m pytest -q tests/test_client_portal.py,
then python -m pytest -q. Expected 2 new and 267 total tests.
Restart using python scripts/start.py from the usual server CMD.
Open http://127.0.0.1:8000/client and enter a dedicated application API key.
The administrator console remains at /.

Manual browser acceptance (use PromptRuntimeTest, not production clients):
1. Invalid key should be rejected; valid key opens Overview. Confirm app ID.
2. Analytics: last seven UTC days, custom start inclusive/end exclusive;
   check tokens by evidence type, latency, accounting coverage and quota.
3. Recommendations and Budget warnings: inspect the stored warnings; mark
   the monthly test warning read if desired.
4. Reports: view the preserved manual report; export JSON, inspect it locally.
   Generation for an existing date range returns the stored immutable snapshot.
   Do not delete the preserved report unless intentionally testing deletion.
5. Settings: verify disabled defaults. Save the same settings to verify PUT
   endpoints. Do not enable a recurring schedule unless intentionally testing.
6. Sign out and log in with Finance's key; only Finance data should appear.
   Check browser developer console for JS/CSP errors and mobile layout.

Credentials are held in tab memory; no local/session storage, no cookies used
by the portal, no external scripts or services, no periodic refresh. API keys
are powerful application credentials: use HTTPS on hosted deployments, trusted
devices and do not paste them into screenshots or logs. Exported JSON contains
application telemetry and should be kept private. Existing API authorization
remains the security boundary; the HTML shell itself is public. A sign-out does
not revoke the underlying key or undo an already submitted server mutation.
The UI uses modern browsers with AbortSignal.timeout/any support.

Verification: JavaScript syntax check passed; 267 Python tests passed in the
reconstructed project. Browser end-to-end execution was blocked by the
container's browser localhost navigation policy; perform the checks above on
Windows. No live Neon/Redis or provider calls were made for this upgrade.
