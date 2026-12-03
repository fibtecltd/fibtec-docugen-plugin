# API

Back to the [README](README.md) or on to the [architecture](architecture.md#components).

## Routes

| Method and path | Handler | Source |
|---|---|---|
| `POST /sessions` | `create_session` submits a repository | app/api.py:9-16 |
| `GET /sessions/{session_id}` | `get_session` reads the state | app/api.py:19-22 |

The router uses the prefix `/v1` (app/api.py:6).

## Errors

A repository the tenant cannot pay for is refused with `402` (app/api.py:14-15).

## Sources

app/api.py
