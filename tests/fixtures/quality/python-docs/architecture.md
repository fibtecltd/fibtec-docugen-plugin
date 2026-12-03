# Architecture

See the [README](README.md) for the index and [the routes](api.md#routes) for the HTTP side.

## Components

The `app/models.py` module defines `Tenant`, `Session` and `Result` (app/models.py:22-47).

The `SessionState` enum has the values `queued`, `running`, `done` and `failed` (app/models.py:15-19).

A new session starts as `SessionState.QUEUED` (app/service.py:18).

The function `reserve_credit` raises `QuotaExceeded` when the amount is over 100 (app/service.py:11-13).

The function `submit` reserves credit, creates the session and calls `enqueue` (app/service.py:16-20).

The route `POST /sessions` answers `202` and calls `service.submit` (app/api.py:9-16).

A refused payment is returned as `402` with the detail "no credit" (app/api.py:14-15).

## Session states

- A session is `queued` when it is created (app/models.py:35).
- The function `enqueue` moves a session to `running` (app/service.py:23-24).
- The function `finish` sets `done` or `failed` (app/service.py:27-28).

| Table | Columns | Source |
|---|---|---|
| `tenants` | `id` and `name`, the name is unique | schema.sql:1-4 |
| `sessions` | `id`, `tenant_id`, `state` and `created_at` | schema.sql:6-11 |
| `results` | `id`, `session_id` and `path` | schema.sql:13-17 |

The container runs `uvicorn` on port 8000 (Dockerfile:5-6).

## Sources

app/api.py
app/models.py
app/service.py
schema.sql
Dockerfile
