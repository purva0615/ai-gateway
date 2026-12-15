AI Gateway v1 — Upgrade 1: API boundary security

Files:
  gateway/main.py (replacement, based on manual_security_review.zip)
  gateway/api_boundary.py (new module)
  tests/test_api_boundary.py (40 offline tests)
  README_API_BOUNDARY_SECURITY.txt

Baseline gateway/main.py SHA-256 (LF line endings):
48fc8b3e279aca30df6aadacd22e2e6b443905bd33d7584d181ed335dfdab462

Do not overwrite unrelated local changes. Back up main.py outside the project
before installing. No database migration, new dependencies, provider calls,
or cloud infrastructure changes are needed.

Changes:
- Pure ASGI middleware reads incoming HTTP bodies incrementally, retaining at
  most 128 KiB of body data before routing. Rejects oversized bodies with 413,
  malformed/duplicate/mismatched Content-Length with 400, slow body intake
  with 408 (15-second total intake deadline). ASGI server/proxy buffering is
  outside this limit. Client disconnect during intake stops routing.
- JSON requests must contain valid UTF-8 and finite values, with nesting depth
  at most 40. JSON is pre-validated and then parsed by FastAPI as usual.
- Existing security headers and request-ID telemetry retained, including on
  handled early rejections. Unexpected outer-server 500 responses are not
  covered by a blanket guarantee.
- Bearer credentials must be a single header, printable ASCII with no
  whitespace in the token, at most 512 characters. Scheme is case-insensitive.
  Admin token comparison is constant-time over bytes; malformed tokens get 401.
- RequestValidationError returns a generic 422 error without rejected inputs,
  validation context or attacker-controlled field names. Clients expecting the
  former FastAPI detail list must adapt to the existing Gateway error envelope.
- Function tools/tool calls limited to 32 per list. Function names must use
  1–64 ASCII letters, digits, underscore or hyphen. Validate type, identity,
  core field types, named choice membership and message roles. Support text,
  json_object and json_schema response-format envelopes. Reject malformed
  structures (including an empty response_format object).
- Tool argument strings and provider-specific extra metadata are preserved.
  This is structural validation, not full JSON Schema validation or tool
  execution authorization. Applications still validate and allowlist tools.

Verification in isolated Linux/Python 3.13.5 with the supplied source:
- 97 passed / 2 deselected (new boundary, Gateway, prompt runtime and quota
  accounting; migration tests excluded because archive lacks migrations).
- 32 fault-tolerance tests passed separately, including cancellation/deadline.
- After a final small adjustment to send oversized-body rejection outside
  the intake timeout scope, all 40 new boundary tests passed again.
- A broader combined run timed out before completion; not a passing result.
- Earlier collection errors were missing migrations and scripts/cleanup.py.
  Full Windows regression against actual project/dependencies is required.
- No live LLM, Redis, PostgreSQL, or hosted service exercised.

Limits selected for v1; no guarantee against aggregate connection exhaustion,
unauthenticated flooding or application-level abuse. Management API limits,
authentication throttling and bounded inference admission are Upgrade 2.
Production configuration and browser/operational review remain outstanding.
