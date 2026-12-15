# API guide

All protected routes use `Authorization: Bearer TOKEN`. Admin token is separate from gateway keys. Development only: see `/openapi.json` and `/docs` for schemas; production disables both.

| Endpoint | Auth | Purpose |
|---|---|---|
| GET /health, /ready | none | Health/readiness without LLM calls |
| GET /v1/models | app | Eligible configured models |
| POST /v1/chat/completions | app | Chat completions, auto/explicit alias, text/SSE |
| GET /v1/usage | app | Own month usage |
| POST /v1/optimisation | app | AI suggestion using aggregate telemetry |
| GET /v1/prompts/{name}/{version} | app | Own immutable prompt version |
| GET, POST /admin/apps | admin | List/create apps |
| PATCH /admin/apps/{app_id} | admin | Configure policy, quotas, cache, enable state |
| POST /admin/apps/{app_id}/keys | admin | Issue key once |
| GET /admin/keys | admin | Safe metadata |
| POST /admin/keys/{key_id}/rotate | admin | Revoke and replace |
| POST /admin/keys/{key_id}/revoke | admin | Revoke |
| GET /admin/models | admin | Configured models and cooldown |
| GET /admin/requests | admin | Metadata and attempts |
| GET /admin/summary, /admin/advice | admin | Usage and telemetry advice |
| GET, POST /admin/prompts | admin | Prompt versions |
| GET, POST /admin/evaluations | admin | Demo smoke evaluations |
| GET /admin/audit, /metrics | admin | Audit and metrics |

Chat request: `{"model":"auto","messages":[{"role":"user","content":"Hello"}],"temperature":0.2,"max_tokens":256,"stream":false}`. The gateway accepts a documented subset of OpenAI chat completions, including basic tool definitions and response_format passed to capable models. 401 invalid key, 429 quota, 400 no eligible model/invalid provider request, 503 no healthy provider. Stream errors after HTTP 200 are SSE error events; inspect them rather than interpreting stream closure as success. Use `X-Task-Type: simple` or `complex` with automatic default policy to influence tier choice. For public-only caching use `X-Cache-Public: true`, and `X-Prompt-Version` for cache separation. Do not send private data with that header.

## Client management endpoints
All use the application's own key. Telemetry and analytics do not invoke models.

| Endpoint | Method | Purpose |
|---|---|---|
| /v1/telemetry | GET | Own request records |
| /v1/telemetry/{request_id} | GET | Own request detail |
| /v1/analytics/usage | GET | Bounded UTC date range analytics |
| /v1/recommendations | GET | Deterministic evidence-based advice |
| /v1/notifications/settings | GET, PUT | Daily/monthly budget thresholds |
| /v1/notifications | GET | In-app budget warnings |
| /v1/notifications/{notification_id}/read | PATCH | Mark read |
| /v1/reports/settings | GET, PUT | Schedule configuration |
| /v1/reports/generate | POST | Generate bounded snapshot |
| /v1/reports | GET | List own snapshots |
| /v1/reports/{report_id} | GET, DELETE | Read/delete own snapshot |
| /admin/routing-advice | GET (admin) | Advisory evaluation ranking |

Managed prompt example: add `"prompt":{"name":"runtime-test","version":1,"variables":{"language":"English","currency":"INR"}}` to a chat request after creating the corresponding app-owned template. Exact variables required; competing system/developer instructions rejected. Stream clients must handle error events and require successful `[DONE]` rather than treating HTTP 200 as completed inference. Tools are executed only by client code.
