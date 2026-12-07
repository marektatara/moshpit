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


def _text(text: str, is_error: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if is_error:
        out["is_error"] = True
    return out


def tool_names(lead: bool) -> list[str]:
    names = ["status", "ask", "handoff", "done"] + (["decide", "escalate", "propose_role"] if lead else [])
    return [f"moshpit_{n}" for n in names]


def build_server(tools: RunTools, lead: bool = False):
    """Return an SDK MCP server config named `moshpit`. Tools show up as mcp__moshpit__<name>."""
    return create_sdk_mcp_server("moshpit", tools=build_tools(tools, lead))


def build_tools(tools: RunTools, lead: bool = False) -> list:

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

    return all_tools
