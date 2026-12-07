# moshpit

A local control room that runs Claude Code worker sessions through a project flow
(Discovery, Design, Build) with gates. Python 3.12, FastAPI, SQLite, uv.

Design docs live in the docs repo (`docs/concept.md`, `docs/plan-v0.md`, `docs/spec/`).

## Status: M3 (project flow)

Done in M1:

- SQLite schema (`src/moshpit/schema.sql`), applied at startup, with a schema version table.
- Loader for a project's `.moshpit/` folder (`project.yaml`, `roles/`, `agents/`, `rules/`,
  `gates.yaml`) with clear per-file errors, synced into the DB cache (`synced_commit`).
- Default project template (phases discovery, design, build; 12 roles, one agent each; rule sets
  `process` and `security`; gates with human defaults and deny rules for `rm -rf`).
- Worktree manager: one git worktree per task on branch `task/<T-id>`, optional setup command.
- REST API under `/v1`, server-sent events for run events, an audit event for every change.
- CLI: `moshpit serve`, `moshpit init <repo>`.

Not yet: UI (M4).

M2 part A (`src/moshpit/gates/`): pure gate engine (`engine.py`), approvals with audit and bus
events plus `wait_for_decision` for workers (`approvals.py`), task transitions (`tasks.py`),
phase exit (`phases.py`), autonomy switch (`autonomy.py`), routes (`routes.py`). Approval, task
and autonomy changes are sent on the project event stream as `approval`, `task` and `project` events.

M2 part B (`src/moshpit/workers/`, `src/moshpit/runs/`): the worker adapter interface
(`workers/base.py`), the Claude Code adapter on the Agent SDK (`workers/claude.py`: clean env,
strict MCP config, permission callback to gate requests, cost delta, rate limits), the moshpit
MCP server for workers (`workers/mcp.py`) and the run manager (`runs/manager.py`): queue
(`max_parallel_agents`, `queue_at`), rate-limit pause with backoff and jitter, context meter and
handoff to a fresh session, interrupt, stop, resume. Extra MCP servers of a role are read by name from `.moshpit/mcp.json`
(`{"servers": {"name": {...}}}`); a role with none gets only the moshpit server.

M2 part C: the real gate engine behind the workers and the lead agent.

- `gates/client.py` (`EngineGate`) is the `GateClient` the app installs by default. A risky tool call,
  `ExitPlanMode` (spec gate), a question (stuck gate) or a role proposal raises the gate with the
  agent's role and action, then waits for the decision. Approve allows, reject denies with the note,
  an answer goes in `updated_input["answer"]`, auto allows at once, a deny rule refuses with no approval.
  `UnwiredGate` (refuses everything) is only a fallback for tests.
- Lead identity: the lead decides only through `moshpit_decide` and `moshpit_escalate` in its own
  running session (the run knows its agent). The HTTP API decides as the human only: `decider_kind: lead`
  and `/escalate` return 403 `LEAD_SESSION_ONLY`. A human uses take-over.
- Lead agent (`lead.py`, `digest.py`): `POST /v1/projects/{id}/lead` starts a long-lived run with no task whose
  first prompt is the project digest (`build_digest`: phase, approvals waiting for the lead, tasks by
  state, stuck runs, recent decisions and audit). When an approval goes to mode `lead`, the running lead
  gets a short message with its context. `moshpit serve` also starts the lead on demand; the library default
  does not. The lead is handed to a fresh session (new digest plus its note) at `handoff_at` and once a day.
  `GET /v1/projects/{id}/lead/digest` shows the digest.

M3 (`src/moshpit/flow/`): the project flow Discovery (was Intake), Design, Build, driven from the API.

- Discovery (M4): `POST /discovery/messages` (`to`: analyst, architect or both) starts the business analyst and the
  architect in parallel; one chat (`GET /discovery/messages`) shows both, tagged with role and agent. They write the
  brief and the architecture with `moshpit_brief_update` and `moshpit_architecture_update` into
  `.moshpit/discovery/brief.md` and `architecture.md` (table `brief_section`, column `doc`), the architect writes
  `estimate.yaml` with `moshpit_estimate_write` (totals per role and priority, overhead from `discovery:` in
  project.yaml). Each calls `moshpit_discovery_ready`; when both are ready they challenge each other
  (`moshpit_challenge_write`, `challenge.md`), the lead writes a verdict (`moshpit_verdict_write`, `verdict.md`) and
  the stage is `ready`. `GET /discovery/checks` lists the ten checks; `POST /discovery/sign` raises the gate
  "Sign the brief and architecture" (payload: checks, verdict, skipped steps). Rejecting sends the note to both agents.
  The question bank per project type is `.moshpit/discovery/question-bank.yaml`. Attachments go to
  `.moshpit/discovery/material/` (base name only, safe characters, 10 MB limit, never overwrites).
  After a design version is saved the architect writes a feasibility note (`moshpit_feasibility_write`, shown in
  `GET /design`). `GET /next` returns the one next action ("your move") with the phase bar.
- Design: the designer saves screens with `moshpit_design_write` into `.moshpit/design/v<n>/<screen>.html`
  (no external resources). moshpit renders `<screen>.png` (1440x900) and `<screen>.phone.png` (390x844) with
  headless Chrome (file only, network blocked; set `MOSHPIT_CHROME` to pick a binary). Pins are stored in
  `design_comment` (API uses percent 0 to 100). `request-changes` sends the open comments to the designer and starts
  v(n+1) as a copy. `approve` raises the Design phase gate; approval marks the accepted version.
- Build: the planner calls `moshpit_plan_write` (milestones, items, specs, tasks with a role; AI-feature tasks get
  `agentic-engineer`). It writes `roadmap.yaml` and `specs/<item>.md`, creates tasks in `spec` and raises one
  spec gate per task. `dispatch` / `assign` start ready tasks on a free agent of the task role. When a builder calls
  `moshpit_done`, moshpit runs `test_command` (project.yaml) and the role's `eval_command` in the worktree, stores
  `test_result`, then starts the reviewer on the task branch (`moshpit_review_report`). Failed tests or a review with
  changes send the task back to the builder (stuck after 3 failed test runs). `merge-request` raises the merge gate
  (needs passing tests and eval on the current commit). When it is approved, moshpit runs a local
  `git merge --no-ff task/<id>` in the project repo (no push), marks the task done and removes the worktree.
  A conflict aborts the merge, moves the task to stuck and lists the files.
- Analyst, architect, designer and planner run without a task, in plan mode, in the project repo; they change files only through
  the moshpit tools, which commit to `main`.

M3 exit check: `uv run pytest tests/test_flow_e2e.py -s` (toy project, Discovery to one merged task, fake SDK).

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

## Control MCP

Other agents (a Claude Code session, an orchestrator) can drive moshpit through MCP. This is the control
server in `src/moshpit/control_mcp.py`. It is not the worker MCP that runs get in their own session.

- Streamable HTTP at `/mcp` on the moshpit server, so local only (127.0.0.1).
- Every request needs `Authorization: Bearer <token>`. Without it, or with a wrong token, the answer is 401.
- The token is `MOSHPIT_MCP_TOKEN`, or the file `mcp.token` next to the database (`~/.moshpit/mcp.token`). The file
  is made on the first start with 32 random bytes as hex and mode 600. Show it with `cat ~/.moshpit/mcp.token`.
- Send `X-Moshpit-Caller: <your name>` (80 characters at most, default `mcp`). Your changes are audited with
  actor type `mcp` and that name.

Add it to Claude Code:

```
claude mcp add --transport http moshpit http://127.0.0.1:8765/mcp --header "Authorization: Bearer <token>" --header "X-Moshpit-Caller: <your name>"
```

Tools. Read: `list_projects`, `get_project`, `status`, `queue`, `usage`, `list_runs`, `run_log`, `list_approvals`,
`get_approval`, `inbox`, `decisions`, `proposals`, `brief`, `roadmap`, `discovery_chat`, `audit`. Change something:
`create_project`, `discovery_post`, `add_sources`, `draft_answer`, `decide`, `stop_run`, `resume_run`,
`kill_the_amps` (stops every live run and drops the queue; REST: `POST /v1/stop-all`). Each change writes an audit
event `mcp <tool>` with the arguments (long text cut). Reads are not audited.

Deciding is off by default. `decide` is refused (`MCP_DECIDE_OFF`) until a human turns on `mcp_can_decide` for the
project with `PUT /v1/projects/{id}/mcp-can-decide` (`{"mcp_can_decide": true}`; REST or UI only, there is no MCP tool
for it). When it is on, `decide` needs a `reason`, and the audit event has your name and the reason. Without it, use
`draft_answer`: it stores a suggested answer on the approval (`approval.draft_answer`, with the caller and time) and
leaves the approval open for the human.

## Integrations (push and Plane)

Settings live in `<data dir>/integrations.yaml` (the folder of the database file, `~/.moshpit` by default),
not in the project repo. Agents can change repo files through merged work, so they must not control where
code goes. The file is read each time it is used, so no restart is needed. A missing file, project or key
means the feature is off.

```yaml
mockingbird:
  push:
    remote: git@github.com:marektatara/mockingbird.git
    key: ~/.ssh/mockingbird_deploy      # moshpit gives this path to ssh; it never reads the key
    branches: [main]
  plane:
    mcp_config: ~/.claude.json          # where the "plane" MCP server is defined
    server: plane
    project_id: 3d32f4f9-84a6-4e56-9424-06fd9a66da38
    stuck_label_id: <optional label id>  # added to stuck tasks
```

**Push.** After a successful merge (the merge gate is already enforced), moshpit runs
`git push origin refs/heads/<branch>:refs/heads/<branch>` with
`GIT_SSH_COMMAND="ssh -i <key> -o IdentitiesOnly=yes"`. Guards, all in code and tested:

- the `origin` URL must equal `remote`, else the push is refused;
- the branch must be in `branches`, else refused;
- the command never has `--force`, `-f`, `--force-with-lease` or a `+` refspec;
- a rejected push (for example not a fast-forward) is not retried. The task stays done.

Every attempt is audited as `pushed`, `push refused` or `push failed`, with remote, ref, `old..new` commits
and the person who approved the merge. A refusal or failure also sends a `push` event on the project
stream so the UI can show it, and the merge response has a `push` field.

**Plane.** A one-way sync (moshpit to Plane, never back). moshpit's own process, never an agent, starts the
stdio MCP server `plane` from `mcp_config` when it syncs, and calls only these tools: `state` list;
`module` list, create, update, manage_workitems; `workitem` list, create, update, manage_label. Each call
must carry the configured `project_id`. Anything else is refused and audited as `plane write refused`.
The server's env values (the token) are passed to the child process and never copied or logged.
`~/.claude.json` is on the deny list for agent runs.

- Milestone is a module, roadmap item is a work item, task is a sub work item (external source `moshpit`).
- Status: ready and backlog are Todo, building is In Progress, review is In Review (or In Progress if that
  state does not exist), done is Done, cancelled is Cancelled, stuck is In Progress (plus the label if set).
- The sync runs when a plan is written and when a task changes (debounced per task). Failures are retried
  with backoff in the background and never block the flow. Each write is audited as `plane write`.
- No `plane` server in the config, or it cannot start: sync is off and moshpit logs
  `plane sync disabled: no plane MCP server` once.
- Table `plane_link` (schema 6) keeps the link between local and Plane ids, so a second run creates nothing new.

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
| `POST /v1/projects/{id}/approvals/{aid}/decide` | `outcome` approve, reject or answer, as the human. `decider_kind: lead` is refused (403) |
| `POST /v1/projects/{id}/approvals/{aid}/reverse` | Human reverses a lead, reviewer or auto decision |
| `POST /v1/projects/{id}/approvals/{aid}/take-over` | Human takes an open lead approval |
| `POST /v1/projects/{id}/approvals/{aid}/escalate` | Always 403: the lead escalates with `moshpit_escalate` in its own session |
| `GET /v1/projects/{id}/gates/preview` | Who decides: `?gate=risky&role=backend-dev&action=Bash(git push*)` (optional `autonomy`) |
| `GET`, `PUT /v1/projects/{id}/mcp-can-decide` | Whether agents on the control MCP may decide approvals (default off) |
| `GET`, `PUT /v1/projects/{id}/autonomy` | Read or set `supervised` / `autonomous` (audited, written to `gates.yaml` and committed) |
| `POST /v1/projects/{id}/tasks/{tid}/transition` | Move a task (`{"to": "spec"}`); `spec -> ready` and `review -> done` need an approved spec or merge gate |
| `GET /v1/projects/{id}/audit` | Audit log, newest first, cursor paging |
| `GET /v1/projects/{id}/events` | Server-sent run events (`?run_id=`) |

Flow endpoints, all under `/v1/projects/{id}`:

| Endpoint | Purpose |
|---|---|
| `GET /discovery` | Stage, brief and architecture sections, estimate, challenge, verdict, material, live runs |
| `PUT /discovery/sections/{key}` | Human edit or override of a section of either document |
| `POST /discovery/material?filename=` | Attach a file (raw body) |
| `GET`, `POST /discovery/messages` | Discovery chat history; send a message (`to`: analyst, architect, both) |
| `GET /discovery/checks`, `POST /discovery/sign` | The check list; raise the Discovery exit gate |
| `GET /next` | Your move: phase bar, progress and one next action |
| `POST /design/start`, `GET /design` | Start the designer; versions, screens, comment counts, accepted version |
| `GET /design/v{n}/{file}`, `POST /design/v{n}/render` | Serve a mockup (sandboxed) or PNG; render again |
| `GET`, `POST /design/comments`, `PATCH /design/comments/{uid}` | Pins; set `open`, `done`, `wontfix` |
| `POST /design/request-changes`, `POST /design/approve` | Next version; raise the Design exit gate |
| `POST /planning/start`, `GET /roadmap`, `GET /specs/{item}` | Start the planner; roadmap with derived status; spec |
| `POST /build/dispatch`, `POST /tasks/{tid}/assign` | Start ready tasks on agents by role |
| `GET /tasks/{tid}/checks`, `POST /tasks/{tid}/checks/run` | Test, eval results and reviews; run now |
| `POST /tasks/{tid}/review/start` | Start the reviewer by hand |
| `POST /tasks/{tid}/merge-request`, `POST /tasks/{tid}/merge` | Raise the merge gate; retry a merge |

Deciding an approval (`/approvals/{aid}/decide`) returns `effects` when the flow did something (the merge result).
Project events on `/events`: `approval`, `task`, `agent`, `brief`, `design`, `plan`, `tests`, `review`, `merge`.

Errors use `{"error": {"code", "message", "details"}}`.
