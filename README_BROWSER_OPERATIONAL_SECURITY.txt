AI Gateway v1: Browser and operational security
================================================

Upgrade 4 completes the planned application hardening changes. It does not
change the schema, model routing, token accounting, dependencies or port.

Controls
--------
* BrowserSecurity middleware checks Origin and Sec-Fetch-Site on /admin,
  /v1 and /metrics. Cross-origin, same-site but different-origin, opaque,
  duplicate and malformed browser origins are rejected with 403 before
  routing or body intake. Requests without browser-origin metadata still
  require existing bearer authentication. No cross-origin access headers
  are emitted. Finance and PulseWatch should call Gateway from their
  backends, not directly from their browser frontends.
* Production expects the TLS-terminating proxy to preserve the public Host;
  it uses HTTPS as the external origin and does not trust forwarded host
  headers. Confirm actual proxy Host handling at deployment. This is not
  a substitute for authentication, TLS or an edge DDoS service.
* Existing CSP retains self-hosted dashboard scripts/styles and adds
  base-uri 'none', form-action 'self' and object-src 'none'. Existing
  frame denial, nosniff and referrer restrictions remain. New COOP and
  permissions restrictions and no-store on sensitive responses also apply
  to handled early rejections. HSTS max-age=31536000 is production only;
  it takes effect in HTTPS browsers, not plaintext HTTP.
* Interactive Swagger/ReDoc and the OpenAPI JSON schema are disabled in
  production. They remain available in development (their default external
  assets are not used by the dashboards). The admin console link is hidden
  unless the public /health response contains docs_enabled=true. This new
  boolean is additive; consumers should not require an exact health JSON
  shape. API authentication and route documentation in the repository
  remain independent of the interactive docs.
* Both dashboards restrict credentialed fetches to same-origin API paths,
  request no-store, omit cookies, and reject redirects. Admin templates
  escape formerly implicit ID and numeric values; client rendering remains
  DOM text-based. Sign-out/pagehide clear session data and abort requests;
  epoch checks discard late responses even if transport cancellation fails.
  An in-progress server-side mutation may still finish. This is not a
  browser password-manager or operating-system credential guarantee.
  Admin playground clears the application-key field on submit, so the key
  must be supplied for each request; an invalid application key does not
  sign the administrator out. The admin request timeout is 150 seconds.
* Unexpected HTTP exceptions in production return a fixed 500 before
  headers or abort an already-started response with a fixed error. Only
  exception type names are logged for this handler. Cancellation is not
  swallowed. Development preserves original exceptions for debugging.
  Existing gateway telemetry is not replaced; this is not a guarantee
  about every third-party/server log path. Semantic-cache exception logs
  now use type names or allowlisted scopes instead of exception messages.
* scripts/smoke.py accepts only explicit 127.0.0.1 or [::1] HTTP(S) URLs
  with a port and no userinfo, path other than '/', query or fragment.
  It validates the destination before reading a credential, disables
  redirects and inherited proxies, and checks demo mode without auth
  before issuing an admin request. It checks both demo responses, usage
  and revocation. Cleanup errors are reported without masking the primary
  failure. The smoke script creates an application record in the selected
  local Gateway and does not delete it; its key is revoked if available.
  Prefer the isolated pytest fixture over running against your normal DB.
  Do not run this script against a hosted or non-demo gateway.

Verification
------------
Use the isolated development environment, no live API keys or DB/Redis
configuration, and direct pytest (do not run scripts/start.py for tests).

  python -m pytest tests/test_browser_security.py -q

60 tests cover origin checks, headers, early rejection, disabled production
interactive docs, error redaction, partial response interruption,
cancellation, smoke URL validation, mock HTTP failures and real in-process
demo smoke/revocation. Production tests use synthetic configurations and
connection doubles, not real cloud services.

  python -m pytest tests/test_api_boundary.py tests/test_gateway.py tests/test_client_portal.py -q
  python -m pytest tests/test_production_security.py tests/test_api_abuse.py tests/test_startup_schema_policy.py tests/test_lifecycle.py tests/test_database_ipv4.py tests/test_startup_reliability.py -q
  python -m pytest tests/test_db_worker.py tests/test_sql_optimisation.py tests/test_cloud_performance_probe.py tests/test_performance_diagnostics.py tests/test_performance_probe.py -q

Development verification: 60 + 56 + 195 + 36 = 347 passed. Broader core
run incomplete (timed out); do not count it as passed. The exact /health
assertion in test_production_security.py includes the new docs_enabled flag.

  node --check static/app.js
  node --check static/client.js

Both syntax checks passed. Node is not a runtime dependency of Gateway;
no need to install it solely for this upgrade.

Optional browser regression, only if Playwright and Chromium are ALREADY
installed (not required on the user's laptop):

  python -m scripts.verify_browser_security --chromium /path/to/chromium

No download/install occurs. The script uses a temporary SQLite database,
synthetic keys, demo models, an offline Chromium DOM, and a controlled
in-process API bridge. All external browser requests are blocked. Actual
DOM rendering and session logic are checked; the test substitutes browser
storage with traps and fetch with the controlled bridge. It does not test
real browser network transport, actual browser persistence mechanisms,
HTTPS, or live CSP enforcement. Development run: Chromium 144.0.7559.96,
17/17 checks passed. A real loopback HTTP browser navigation was blocked by
the test environment, so that test was not completed. Use real browser
acceptance before deploying.

No new packages, migrations, LLM calls, or external cloud operations are
required. Keep the original .env unchanged. Full Windows regression,
static/dependency/secret rescans, real TLS and distributed limiter checks,
Docker, CI and hosted security/free-tier acceptance remain pending.
