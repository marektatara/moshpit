# moshpit

A local control room that runs Claude Code worker sessions through a project flow
(Intake, Design, Build) with gates. Python 3.12, FastAPI, SQLite, uv.

Design docs live in the docs repo (`docs/concept.md`, `docs/plan-v0.md`, `docs/spec/`).

## Status: M1 (core)

Done in M1:

- SQLite schema (`src/moshpit/schema.sql`), applied at startup, with a schema version table.
- Loader for a project's `.moshpit/` folder (`project.yaml`, `roles/`, `agents/`, `rules/`,
  `gates.yaml`) with clear per-file errors, synced into the DB cache (`synced_commit`).
- Default project template (phases intake, design, build; 8 roles, one agent each; rule sets
  `process` and `security`; gates with human defaults and deny rules for `rm -rf`).
- Worktree manager: one git worktree per task on branch `task/<T-id>`, optional setup command.
- REST API under `/v1`, server-sent events for run events, an audit event for every change.
- CLI: `moshpit serve`, `moshpit init <repo>`.

Not in M1: Claude workers, gate engine logic, lead agent, UI.

## Run

```
uv sync
uv run pytest
uv run moshpit serve              # http://127.0.0.1:8765, local only
uv run moshpit init /path/to/repo # write .moshpit/ and register the project
```

The database is `~/.moshpit/moshpit.db`. Override with `MOSHPIT_DB` or `--db`.

## API

```
curl -X POST localhost:8765/v1/projects -H 'content-type: application/json' \
  -d '{"name": "Demo", "repo_path": "/path/to/git/repo"}'
curl localhost:8765/v1/projects/demo
```

| Endpoint | Purpose |
|---|---|
| `POST /v1/projects` | Create from the template (or adopt an existing `.moshpit/`) |
| `GET /v1/projects`, `GET /v1/projects/{id}` | List, or get with phases, roles, agents, rules, gate rules |
| `POST /v1/projects/{id}/sync` | Reload `.moshpit/` into the DB |
| `GET`, `POST /v1/projects/{id}/tasks` | List, create tasks |
| `POST /v1/projects/{id}/tasks/{tid}/worktree` | Create the task worktree |
| `GET /v1/projects/{id}/approvals` | List approvals (`?status=open`) |
| `GET /v1/projects/{id}/audit` | Audit log, newest first, cursor paging |
| `GET /v1/projects/{id}/events` | Server-sent run events (`?run_id=`) |

Errors use `{"error": {"code", "message", "details"}}`.
