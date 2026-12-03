# Sessions service

The sessions service lets a tenant submit a repository and read the state of that session (app/api.py:9-22).

| Document | Read it for |
|---|---|
| [architecture.md](architecture.md) | How a session is created and how it ends |
| [api.md](api.md) | The two HTTP routes |
| [the route table](api.md#routes) | Method, path and handler of each route |
| [the states](architecture.md#session-states) | The four states of a session |
| [the route module](../app/api.py) | The source of the routes |
| [the schema](../schema.sql) | The three tables |

## Sources

app/api.py
