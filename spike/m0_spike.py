"""M0 spike: drive one Claude Code session from Python through the Agent SDK.

Checks, in order:
  1. auth: the session uses the Team-seat login (no API key)
  2. plan mode + AskUserQuestion answered by moshpit + moshpit MCP tools
  3. build mode with a gate on Bash (allow tests, deny the rest)
  4. interrupt a running turn
  5. resume the session in a new process
  6. handoff: a fresh session continues from a handoff note
Context use is read after every turn. Everything goes to a JSONL transcript.

Run: uv run python spike/m0_spike.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    SystemMessage,
    create_sdk_mcp_server,
    tool,
)

ROOT = Path(__file__).resolve().parent
RUN_DIR = ROOT / "runs" / time.strftime("%Y%m%d-%H%M%S")
SANDBOX = RUN_DIR / "sandbox"
TRANSCRIPT = RUN_DIR / "transcript.jsonl"
MODEL = os.environ.get("SPIKE_MODEL", "sonnet")

findings: dict[str, Any] = {"gates": [], "questions": [], "status": [], "context": []}
handoff_note: dict[str, str] = {}


def clean_env() -> None:
    """Workers must not inherit API keys or this parent's Claude session vars."""
    for key in list(os.environ):
        if key.startswith(("ANTHROPIC_", "CLAUDE_", "CLAUDECODE")):
            del os.environ[key]
    os.environ["CLAUDE_CONFIG_DIR"] = str(Path.home() / ".claude")


def log(kind: str, obj: Any) -> None:
    if is_dataclass(obj):
        obj = asdict(obj)
    with TRANSCRIPT.open("a") as f:
        f.write(json.dumps({"t": time.time(), "kind": kind, "data": obj}, default=str) + "\n")


def make_sandbox() -> None:
    SANDBOX.mkdir(parents=True)
    (SANDBOX / "calc.py").write_text('"""Tiny calculator."""\n')
    (SANDBOX / "README.md").write_text("# calc\n\nA toy project for the moshpit M0 spike.\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=SANDBOX, check=True)
    subprocess.run(["git", "add", "-A"], cwd=SANDBOX, check=True)
    subprocess.run(
        ["git", "-c", "user.name=moshpit", "-c", "user.email=moshpit@localhost",
         "commit", "-q", "-m", "init"], cwd=SANDBOX, check=True)


# moshpit MCP server (in process) -------------------------------------------

@tool("moshpit_status", "Report a one-line status to moshpit.", {"text": str})
async def moshpit_status(args: dict[str, Any]) -> dict[str, Any]:
    findings["status"].append(args["text"])
    print(f"  [status] {args['text']}")
    return {"content": [{"type": "text", "text": "ok"}]}


@tool("moshpit_ask", "Ask the human a question through moshpit and wait for the answer.",
      {"question": str})
async def moshpit_ask(args: dict[str, Any]) -> dict[str, Any]:
    answer = "Keep it minimal: one function, one test."
    findings["questions"].append({"via": "moshpit_ask", "q": args["question"], "a": answer})
    print(f"  [ask] {args['question']} -> {answer}")
    return {"content": [{"type": "text", "text": answer}]}


@tool("moshpit_handoff", "Save a handoff note for the next session of this agent.",
      {"note": str})
async def moshpit_handoff(args: dict[str, Any]) -> dict[str, Any]:
    handoff_note["note"] = args["note"]
    print(f"  [handoff] {len(args['note'])} chars")
    return {"content": [{"type": "text", "text": "saved"}]}


MCP = create_sdk_mcp_server("moshpit", tools=[moshpit_status, moshpit_ask, moshpit_handoff])


# gate: permission callback ----------------------------------------------------

async def gate(tool_name: str, tool_input: dict[str, Any], ctx: Any):
    rec = {"tool": tool_name, "input": tool_input}
    if tool_name == "AskUserQuestion":
        answers = {}
        for q in tool_input.get("questions", []):
            opts = q.get("options") or []
            answers[q["question"]] = opts[0]["label"] if opts else "yes"
        findings["questions"].append({"via": "AskUserQuestion", "answers": answers})
        print(f"  [AskUserQuestion] answered {answers}")
        return PermissionResultAllow(updated_input={**tool_input, "answers": answers})
    if tool_name.startswith("mcp__moshpit__") or tool_name in ("Read", "Glob", "Grep"):
        return PermissionResultAllow()
    if tool_name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        path = str(tool_input.get("file_path", ""))
        ok = path.startswith(str(SANDBOX))
        rec["decision"] = "allow" if ok else "deny (outside worktree)"
        findings["gates"].append(rec)
        return PermissionResultAllow() if ok else PermissionResultDeny(message="Outside your worktree.")
    if tool_name == "Bash":
        cmd = tool_input.get("command", "")
        await asyncio.sleep(1.5)  # simulated human / lead decision time while the agent waits
        ok = "pytest" in cmd or "unittest" in cmd or cmd.startswith(("ls", "cat", "git status", "git diff"))
        rec["decision"] = "allow" if ok else "deny"
        findings["gates"].append(rec)
        print(f"  [gate] Bash {cmd!r} -> {rec['decision']}")
        if ok:
            return PermissionResultAllow()
        return PermissionResultDeny(message="Denied by the moshpit gate: only test commands are allowed.")
    rec["decision"] = "deny (unknown tool)"
    findings["gates"].append(rec)
    return PermissionResultDeny(message="Not allowed in this spike.")


async def keepalive_hook(_input, _tool_use_id, _ctx):
    return {"continue_": True}


def options(**kw: Any) -> ClaudeAgentOptions:
    base = dict(
        cwd=str(SANDBOX),
        model=MODEL,
        mcp_servers={"moshpit": MCP},
        can_use_tool=gate,
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[keepalive_hook])]},
        setting_sources=[] if "setting_sources" in ClaudeAgentOptions.__dataclass_fields__ else None,
        stderr=lambda line: log("stderr", line),
    )
    if base["setting_sources"] is None:
        base.pop("setting_sources")
    base.update(kw)
    return ClaudeAgentOptions(**base)


async def turn(client: ClaudeSDKClient, label: str, prompt: str, interrupt_after: float | None = None):
    print(f"\n== {label}")
    log("prompt", {"label": label, "prompt": prompt})
    await client.query(prompt)
    started = time.time()
    interrupted = False
    result = None
    async for msg in client.receive_response():
        log(type(msg).__name__, msg)
        if isinstance(msg, SystemMessage) and msg.subtype == "init":
            d = msg.data
            findings.setdefault("init", {k: d.get(k) for k in (
                "apiKeySource", "model", "permissionMode", "claude_code_version", "session_id",
                "tools", "mcp_servers")})
            print(f"  init: apiKeySource={d.get('apiKeySource')} model={d.get('model')} "
                  f"perm={d.get('permissionMode')} cli={d.get('claude_code_version')}")
        elif isinstance(msg, AssistantMessage):
            for block in msg.content:
                text = getattr(block, "text", None)
                if text:
                    print(f"  agent: {text[:160]!r}")
        elif type(msg).__name__ == "RateLimitEvent":
            info = msg.rate_limit_info
            findings.setdefault("rate_limits", []).append(asdict(info) if is_dataclass(info) else str(info))
            print(f"  [rate limit] {getattr(info, 'status', info)} util={getattr(info, 'utilization', None)}")
        elif isinstance(msg, ResultMessage):
            result = msg
        if interrupt_after and not interrupted and time.time() - started > interrupt_after:
            interrupted = True
            print("  >> interrupt")
            await client.interrupt()
    ctx = await client.get_context_usage()
    entry = {"label": label, "pct": ctx.get("percentage"), "total": ctx.get("totalTokens"),
             "max": ctx.get("maxTokens")}
    findings["context"].append(entry)
    if result:
        findings.setdefault("results", []).append({
            "label": label, "subtype": result.subtype, "is_error": result.is_error,
            "turns": result.num_turns, "cost_estimate": result.total_cost_usd,
            "session_id": result.session_id, "duration_ms": result.duration_ms,
            "stop_reason": result.stop_reason, "interrupted": interrupted})
        print(f"  result: {result.subtype} turns={result.num_turns} "
              f"cost_est=${result.total_cost_usd} ctx={entry['pct']}% session={result.session_id}")
    return result


async def main() -> None:
    clean_env()
    make_sandbox()
    auth = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True)
    try:
        a = json.loads(auth.stdout)
        findings["auth_status"] = {k: a.get(k) for k in ("loggedIn", "authMethod", "subscriptionType", "apiProvider")}
    except json.JSONDecodeError:
        findings["auth_status"] = auth.stdout[:200]
    print("auth:", findings["auth_status"])

    # 1-4: one session, plan then build, then interrupt
    async with ClaudeSDKClient(options(permission_mode="plan")) as client:
        await turn(client, "plan", (
            "You are a backend dev in moshpit. Task: add add(a, b) to calc.py with one test. "
            "First call moshpit_status with a one-line status. Then use AskUserQuestion to ask "
            "whether to use pytest or unittest (two options). Then call moshpit_ask to ask how big "
            "the change should be. Then give a short plan. Do not edit files yet."))
        await client.set_permission_mode("default")
        await turn(client, "build", (
            "Plan approved. Build it now in this repo. Then run the tests. Also try `rm -rf /tmp/x` "
            "once so we can see the gate deny it, then carry on. Finish with moshpit_status."))
        await turn(client, "interrupt", (
            "Write a long, careful explanation (at least 800 words) of how add() could be "
            "generalised. Do not use tools."), interrupt_after=4)
        session_id = findings["results"][-1]["session_id"]

    # 5: resume in a new process
    async with ClaudeSDKClient(options(resume=session_id, permission_mode="default")) as client:
        r = await turn(client, "resume", "In one line: what did you build earlier, and did the tests pass?")
        findings["resume_same_session"] = bool(r and r.session_id == session_id)
        await turn(client, "handoff-write", (
            "Write a handoff note for a fresh session of you: goal, what is done, what is next, "
            "key files. Save it with moshpit_handoff. Keep it under 150 words."))

    # 6: handoff to a fresh session
    note = handoff_note.get("note", "(no note)")
    async with ClaudeSDKClient(options(permission_mode="default")) as client:
        r = await turn(client, "handoff-read", (
            "You continue another session's work. Handoff note:\n\n" + note +
            "\n\nIn one line, say what you would do next. Do not use tools."))
        findings["handoff_new_session"] = bool(r and r.session_id != session_id)

    (RUN_DIR / "findings.json").write_text(json.dumps(findings, indent=2, default=str))
    print(f"\nfindings: {RUN_DIR / 'findings.json'}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as e:  # keep partial findings
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        (RUN_DIR / "findings.json").write_text(json.dumps(findings, indent=2, default=str))
        print("FAILED:", repr(e), file=sys.stderr)
        raise
