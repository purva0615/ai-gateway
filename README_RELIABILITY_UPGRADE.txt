Reliability upgrade — merge folders, do not delete existing files.
Back up gateway/main.py and static/app.js. Stop the server before copying.
New files: gateway/lifecycle.py, tests/test_lifecycle.py.
No schema, dependency or .env changes.
Run python -m pytest -q in the isolated test terminal as previously configured.
Restart using the original server terminal: python scripts/start.py.
Check /ready; stop once with Ctrl+C and check shutdown logs. A cleanup timeout
may still occur, but should be logged as a warning and other resources closed.
Startup Redis ping failures still propagate. Async cleanup has a five-second
wait_for timeout (cooperative cancellation); engine disposal is synchronous.
Playground now clears stale results on submission and displays HTTP errors.
Test with demo-primary and PromptRuntimeTest, valid variables then missing
currency, unexpected variable and finance-advisor. No external inference.
Max tokens and temperature controls use existing backend validation.
No real Redis or browser integration was tested in the build environment.
