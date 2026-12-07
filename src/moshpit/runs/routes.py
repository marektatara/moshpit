"""Run API under /v1. Handlers are async so they run in the same loop as the run manager."""

from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from moshpit.runs.manager import RunError, RunManager
from moshpit.workers.base import UnwiredGate
from moshpit.workers.claude import ClaudeAdapter

router = APIRouter(prefix="/v1")


class StartRun(BaseModel):
    agent_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    prompt: str | None = None


class Message(BaseModel):
    text: str = Field(min_length=1)


class ResumeRun(BaseModel):
    prompt: str | None = None


def _mgr(request: Request) -> RunManager:
    return request.app.state.runs


@router.post("/projects/{pid}/runs", status_code=201)
async def start_run(pid: str, body: StartRun, request: Request):
    return await _mgr(request).start_run(pid, body.agent_id, body.task_id, body.prompt,
                                         actor_id=request.app.state.actor)


@router.get("/projects/{pid}/runs/{rid}")
async def get_run(pid: str, rid: str, request: Request, after_seq: int = 0):
    return _mgr(request).get_run(pid, rid, after_seq)


@router.post("/projects/{pid}/runs/{rid}/messages", status_code=202)
async def send_message(pid: str, rid: str, body: Message, request: Request):
    await _mgr(request).send_message(pid, rid, body.text)
    return {"run_id": rid, "accepted": True}


@router.post("/projects/{pid}/runs/{rid}/interrupt", status_code=202)
async def interrupt(pid: str, rid: str, request: Request):
    await _mgr(request).interrupt(pid, rid)
    return {"run_id": rid, "accepted": True}


@router.post("/projects/{pid}/runs/{rid}/stop", status_code=202)
async def stop(pid: str, rid: str, request: Request):
    await _mgr(request).stop(pid, rid)
    return {"run_id": rid, "accepted": True}


@router.post("/projects/{pid}/runs/{rid}/resume", status_code=201)
async def resume(pid: str, rid: str, request: Request, body: ResumeRun | None = None):
    return await _mgr(request).resume_run(pid, rid, body.prompt if body else None)


@router.get("/projects/{pid}/queue")
async def queue(pid: str, request: Request):
    return {"items": _mgr(request).queued()}


@router.get("/usage/meter")
async def meter(request: Request):
    """Latest 5-hour and weekly plan utilization per seat."""
    return {"seats": _mgr(request).meter()}


def install(app: FastAPI, adapter=None, gate=None, data_dir: Path | None = None, **manager_kw) -> RunManager:
    """Add the run routes. Wiring point for the gate engine: pass `gate` (a GateClient)."""
    mgr = RunManager(app.state.db_path, app.state.bus, adapter or ClaudeAdapter(),
                     gate or getattr(app.state, "gate_client", None) or UnwiredGate(),
                     data_dir or Path.home() / ".moshpit", **manager_kw)
    app.state.runs = mgr
    mgr.recover()

    @app.exception_handler(RunError)
    async def _run_error(_: Request, e: RunError):
        return JSONResponse({"error": {"code": e.code, "message": e.message, "details": []}},
                            status_code=e.status)

    @app.on_event("shutdown")
    async def _stop_runs():
        await mgr.stop_all()

    app.include_router(router)
    return mgr
