"""The moshpit MCP server that every worker gets (in process, one per run).

The tools act on the current run. The run manager implements `RunTools`.
decide, escalate and propose_role exist only for the lead role.
"""

from typing import Any, Protocol

from claude_agent_sdk import create_sdk_mcp_server, tool


class RunTools(Protocol):
    async def status(self, text: str) -> str: ...
    async def ask(self, question: str, options: list[str], recommendation: str | None) -> str: ...
    async def handoff(self, note: str) -> str: ...
    async def done(self, summary: str, commits: list[str]) -> str: ...
    async def decide(self, approval_id: str, decision: str, reason: str) -> str: ...
    async def escalate(self, approval_id: str, recommendation: str) -> str: ...
    async def propose_role(self, role: dict) -> str: ...
    async def brief_update(self, section: str, text: str | None, complete: bool | None) -> str: ...
    async def design_write(self, screen: str, html: str, title: str | None) -> str: ...
    async def plan_write(self, plan: dict) -> str: ...
    async def review_report(self, verdict: str, summary: str, findings: list[dict]) -> str: ...


def _text(text: str, is_error: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        out["is_error"] = True
    return out


# Flow tools, only for the role that needs them (the project flow: Intake, Design, Build).
ROLE_TOOLS = {"analyst": ["brief_update"], "designer": ["design_write"], "planner": ["plan_write"],
              "reviewer": ["review_report"]}
ALL_NAMES = ["status", "ask", "handoff", "done", "decide", "escalate", "propose_role",
             "brief_update", "design_write", "plan_write", "review_report"]


def tool_names(lead: bool, role_id: str | None = None) -> list[str]:
    names = ["status", "ask", "handoff", "done"] + (["decide", "escalate", "propose_role"] if lead else [])
    return [f"moshpit_{n}" for n in names + ROLE_TOOLS.get(role_id or "", [])]


def build_server(tools: RunTools, lead: bool = False, role_id: str | None = None):
    """Return an SDK MCP server config named `moshpit`. Tools show up as mcp__moshpit__<name>."""
    return create_sdk_mcp_server("moshpit", tools=build_tools(tools, lead, role_id))


def build_tools(tools: RunTools, lead: bool = False, role_id: str | None = None) -> list:

    async def guarded(fn, *args) -> dict[str, Any]:
        try:
            return _text(await fn(*args))
        except Exception as e:  # a failing tool must not kill the session
            return _text(f"{type(e).__name__}: {e}", is_error=True)

    @tool("moshpit_status", "Report a short progress note. Shown as your current step.",
          {"text": str})
    async def status(args):
        return await guarded(tools.status, args["text"])

    @tool("moshpit_ask",
          "Ask the human or the lead a question and wait for the answer. If it returns 'still "
          "waiting', continue with other work or call again with the same question.",
          {"type": "object", "properties": {
              "question": {"type": "string"},
              "options": {"type": "array", "items": {"type": "string"}},
              "recommendation": {"type": "string"}}, "required": ["question"]})
    async def ask(args):
        return await guarded(tools.ask, args["question"], args.get("options") or [],
                             args.get("recommendation"))

    @tool("moshpit_handoff",
          "Save a handoff note for your next fresh session: goal, what is done, state of code and "
          "tests, decisions and why, open problems, next steps, files touched, commands to run.",
          {"note": str})
    async def handoff(args):
        return await guarded(tools.handoff, args["note"])

    @tool("moshpit_done", "Mark the task ready for review. Give a short summary and the commits.",
          {"type": "object", "properties": {
              "summary": {"type": "string"},
              "commits": {"type": "array", "items": {"type": "string"}}},
           "required": ["summary"]})
    async def done(args):
        return await guarded(tools.done, args["summary"], args.get("commits") or [])

    all_tools = [status, ask, handoff, done]

    if lead:
        @tool("moshpit_decide", "Lead only: decide an open approval. decision is approve or reject.",
              {"approval_id": str, "decision": str, "reason": str})
        async def decide(args):
            return await guarded(tools.decide, args["approval_id"], args["decision"], args["reason"])

        @tool("moshpit_escalate",
              "Lead only: hand an open approval to the human, with your recommendation.",
              {"approval_id": str, "recommendation": str})
        async def escalate(args):
            return await guarded(tools.escalate, args["approval_id"], args["recommendation"])

        @tool("moshpit_propose_role",
              "Lead only: propose a new or changed role. Raises the role gate.",
              {"type": "object", "properties": {"role": {"type": "object"}}, "required": ["role"]})
        async def propose_role(args):
            return await guarded(tools.propose_role, args["role"])

        all_tools += [decide, escalate, propose_role]

    wanted = ROLE_TOOLS.get(role_id or "", [])

    if "brief_update" in wanted:
        @tool("moshpit_brief_update",
              "Write or update one section of the brief, and set whether it is complete. section is one of "
              "vision, users, scope, non_goals, constraints, acceptance, open_questions. Give text (the full new "
              "text of the section, Markdown), complete, or both.",
              {"type": "object", "properties": {
                  "section": {"type": "string"}, "text": {"type": "string"}, "complete": {"type": "boolean"}},
               "required": ["section"]})
        async def brief_update(args):
            return await guarded(tools.brief_update, args["section"], args.get("text"), args.get("complete"))

        all_tools.append(brief_update)

    if "design_write" in wanted:
        @tool("moshpit_design_write",
              "Save one screen of the mockup as a single self-contained HTML page (inline CSS, no external "
              "resources). moshpit renders a desktop and a phone screenshot. Call again with the same screen to replace it.",
              {"type": "object", "properties": {
                  "screen": {"type": "string"}, "html": {"type": "string"}, "title": {"type": "string"}},
               "required": ["screen", "html"]})
        async def design_write(args):
            return await guarded(tools.design_write, args["screen"], args["html"], args.get("title"))

        all_tools.append(design_write)

    if "plan_write" in wanted:
        @tool("moshpit_plan_write",
              "Write the roadmap, specs and tasks. plan = {milestones: [{id, name, items: [{id, title, spec "
              "(Markdown with a numbered list of testable acceptance criteria), tasks: [{title, description, "
              "role}]}]}]}. role is a builder role id; use agentic-engineer for AI-feature tasks (LLM calls, "
              "prompts, agents, RAG, evals), otherwise backend-dev or frontend-dev. Each new task gets a spec gate.",
              {"type": "object", "properties": {"plan": {"type": "object"}}, "required": ["plan"]})
        async def plan_write(args):
            return await guarded(tools.plan_write, args["plan"])

        all_tools.append(plan_write)

    if "review_report" in wanted:
        @tool("moshpit_review_report",
              "Report the review of the task branch. verdict is approve or changes. findings is a list of "
              "{severity (blocking or advisory), file, line, text}. Any blocking finding means verdict changes.",
              {"type": "object", "properties": {
                  "verdict": {"type": "string"}, "summary": {"type": "string"},
                  "findings": {"type": "array", "items": {"type": "object"}}}, "required": ["verdict", "summary"]})
        async def review_report(args):
            return await guarded(tools.review_report, args["verdict"], args["summary"], args.get("findings") or [])

        all_tools.append(review_report)

    return all_tools
