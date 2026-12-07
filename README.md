# moshpit

A local control room that runs Claude Code worker sessions through a project flow
(Intake, Design, Build) with gates. Python 3.12, FastAPI, SQLite, uv.

Design docs live in the docs repo (`docs/concept.md`, `docs/plan-v0.md`, `docs/spec/`).

## Status: M1 (core)

Done in M1:

- SQLite schema (`src/moshpit/schema.sql`), applied at startup, with a schema version table.
- Loader for a project's `.moshpit/` folder (`project.yaml`, `roles/`, `agents/`, `rules/`,
  `gates.yaml`) with clear per-file errors, synced into the DB cache (`synced_commit`).
- Default project template (phases intake, design, build; 11 roles, one agent each; rule sets
  `process` and `security`; gates with human defaults and deny rules for `rm -rf`).
- Worktree manager: one git worktree per task on branch `task/<T-id>`, optional setup command.
- REST API under `/v1`, server-sent events for run events, an audit event for every change.
- CLI: `moshpit serve`, `moshpit init <repo>`.

Not in M1: Claude workers, lead agent, UI (workers came in M2 part B).

M2 part A (`src/moshpit/gates/`): pure gate engine (`engine.py`), approvals with audit and bus
events plus `wait_for_decision` for workers (`approvals.py`), task transitions (`tasks.py`),
phase exit (`phases.py`), autonomy switch (`autonomy.py`), routes (`routes.py`). Approval, task
and autonomy changes are sent on the project event stream as `approval`, `task` and `project` events.

M2 part B (`src/moshpit/workers/`, `src/moshpit/runs/`): the worker adapter interface
(`workers/base.py`), the Claude Code adapter on the Agent SDK (`workers/claude.py`: clean env,
strict MCP config, permission callback to gate requests, cost delta, rate limits), the moshpit
MCP server for workers (`workers/mcp.py`) and the run manager (`runs/manager.py`): queue
(`max_parallel_agents`, `queue_at`), rate-limit pause with backoff and jitter, context meter and
handoff to a fresh session, interrupt, stop, resume. Gate wiring: pass a `GateClient`
(`workers/base.py`) to `install_run_routes(app, gate=...)` in `api.py`; until then every gate
request is refused. Extra MCP servers of a role are read by name from `.moshpit/mcp.json`
(`{"servers": {"name": {...}}}`); a role with none gets only the moshpit server.

Run endpoints: `POST /v1/projects/{id}/runs`, `GET .../runs/{rid}` (with events, `?after_seq=`),
`POST .../runs/{rid}/messages|interrupt|stop|resume`, `GET .../queue`, `GET /v1/usage/meter`.

Live smoke test (uses the seat, model haiku, tiny): `MOSHPIT_LIVE=1 uv run pytest tests/test_live_smoke.py -s`.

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
| `POST /v1/projects/{id}/approvals` | Raise a gate (body: `gate`, `title`, `role`/`agent_id`, `action`, `task_id`, `payload`). Returns `outcome` pending, approved (auto) or denied (no approval) |
| `GET /v1/projects/{id}/approvals/{aid}` | One approval |
| `POST /v1/projects/{id}/approvals/{aid}/decide` | `outcome` approve, reject or answer; `decider_kind` human (default) or lead (needs `decider_id` and `note`) |
| `POST /v1/projects/{id}/approvals/{aid}/reverse` | Human reverses a lead, reviewer or auto decision |
| `POST /v1/projects/{id}/approvals/{aid}/take-over` | Human takes an open lead approval |
| `POST /v1/projects/{id}/approvals/{aid}/escalate` | Lead agent hands an open approval to the human, with a note |
| `GET /v1/projects/{id}/gates/preview` | Who decides: `?gate=risky&role=backend-dev&action=Bash(git push*)` (optional `autonomy`) |
| `GET`, `PUT /v1/projects/{id}/autonomy` | Read or set `supervised` / `autonomous` (audited, written to `gates.yaml` and committed) |
| `POST /v1/projects/{id}/tasks/{tid}/transition` | Move a task (`{"to": "spec"}`); `spec -> ready` and `review -> done` need an approved spec or merge gate |
| `GET /v1/projects/{id}/audit` | Audit log, newest first, cursor paging |
| `GET /v1/projects/{id}/events` | Server-sent run events (`?run_id=`) |

Errors use `{"error": {"code", "message", "details"}}`.
