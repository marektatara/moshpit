import asyncio

from moshpit.workers.mcp import build_server, build_tools, tool_names


class Recorder:
    def __init__(self):
        self.calls = []

    async def status(self, text):
        self.calls.append(("status", text))
        return "ok"

    async def ask(self, question, options, recommendation):
        self.calls.append(("ask", question, options, recommendation))
        return "answer"

    async def handoff(self, note):
        if not note.strip():
            raise ValueError("the note is empty")
        self.calls.append(("handoff", note))
        return "saved"

    async def done(self, summary, commits):
        self.calls.append(("done", summary, commits))
        return "done"

    async def decide(self, approval_id, decision, reason):
        self.calls.append(("decide", approval_id, decision, reason))
        return "decided"

    async def escalate(self, approval_id, recommendation):
        self.calls.append(("escalate", approval_id, recommendation))
        return "escalated"

    async def propose_role(self, role):
        self.calls.append(("propose_role", role))
        return "proposed"


def by_name(tools):
    return {t.name: t for t in tools}


def test_worker_gets_four_tools_and_lead_gets_seven():
    assert sorted(by_name(build_tools(Recorder(), lead=False))) == sorted(tool_names(False))
    assert sorted(by_name(build_tools(Recorder(), lead=True))) == sorted(tool_names(True))
    assert "moshpit_decide" not in tool_names(False) and "moshpit_escalate" not in tool_names(False) and "moshpit_propose_role" not in tool_names(False)


def test_tools_call_the_run_and_return_text():
    rec = Recorder()
    t = by_name(build_tools(rec, lead=True))

    async def go():
        out = [
            await t["moshpit_status"].handler({"text": "hi"}),
            await t["moshpit_ask"].handler({"question": "q?"}),
            await t["moshpit_ask"].handler({"question": "q?", "options": ["a"], "recommendation": "a"}),
            await t["moshpit_done"].handler({"summary": "s"}),
            await t["moshpit_done"].handler({"summary": "s", "commits": ["c1"]}),
            await t["moshpit_decide"].handler({"approval_id": "AP-1", "decision": "approve", "reason": "ok"}),
            await t["moshpit_escalate"].handler({"approval_id": "AP-1", "recommendation": "ask"}),
            await t["moshpit_propose_role"].handler({"role": {"id": "x"}}),
            await t["moshpit_handoff"].handler({"note": "n"}),
        ]
        return out

    out = asyncio.run(go())
    assert [o["content"][0]["text"] for o in out] == ["ok", "answer", "answer", "done", "done", "decided",
                                                      "escalated", "proposed", "saved"]
    assert rec.calls[1] == ("ask", "q?", [], None) and rec.calls[2] == ("ask", "q?", ["a"], "a")
    assert rec.calls[4] == ("done", "s", ["c1"])


def test_tool_errors_do_not_raise():
    t = by_name(build_tools(Recorder()))
    out = asyncio.run(t["moshpit_handoff"].handler({"note": " "}))
    assert out["is_error"] is True and "empty" in out["content"][0]["text"]


def test_build_server_is_an_sdk_server_named_moshpit():
    cfg = build_server(Recorder(), lead=False)
    assert cfg["type"] == "sdk" and cfg["name"] == "moshpit"
