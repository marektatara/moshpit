"""API routes for gates: approvals, gate preview, autonomy switch and task transitions."""

import sqlite3
from typing import Iterator, Literal

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from moshpit import db
from moshpit.gates import approvals, tasks
from moshpit.gates.autonomy import set_autonomy
from moshpit.gates.engine import load_policy, preview
from moshpit.gates.errors import GateError


class RaiseGate(BaseModel):
    gate: str
    title: str = Field(min_length=1)
    role: str | None = None
    action: str | None = None
    task_id: str | None = None
    agent_id: str | None = None
    run_id: str | None = None
    request_id: str | None = None
    payload: dict = {}
    expires_at: str | None = None


class Decide(BaseModel):
    outcome: Literal["approve", "reject", "answer"]
    decider_kind: Literal["human", "lead"] = "human"
    decider_id: str | None = None  # required for the lead; defaults to the local user for a human
    note: str | None = None
    answer: dict | str | list | None = None


class Note(BaseModel):
    note: str | None = None


class Escalate(BaseModel):
    decider_id: str
    note: str = Field(min_length=1)


class SetAutonomy(BaseModel):
    autonomy: Literal["supervised", "autonomous"]


class Transition(BaseModel):
    to: str
    note: str | None = None


router = APIRouter(prefix="/v1/projects/{pid}")


def _conn(request: Request) -> Iterator[sqlite3.Connection]:
    conn = db.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


Conn = Depends(_conn)


def _check_project(conn, pid: str) -> None:
    if not conn.execute("SELECT 1 FROM project WHERE id = ?", (pid,)).fetchone():
        raise GateError(404, "PROJECT_NOT_FOUND", f"project '{pid}' not found")


@router.post("/approvals", status_code=201)
def raise_gate(pid: str, body: RaiseGate, request: Request, conn: sqlite3.Connection = Conn):
    _check_project(conn, pid)
    res = approvals.raise_gate(conn, request.app.state.bus, pid, **body.model_dump())
    return {"outcome": res.outcome, "approval": res.approval, "decision": res.decision.to_dict()}


@router.get("/approvals/{aid}")
def get_approval(pid: str, aid: str, conn: sqlite3.Connection = Conn):
    _check_project(conn, pid)
    return approvals.get(conn, pid, aid)


@router.post("/approvals/{aid}/decide")
def decide(pid: str, aid: str, body: Decide, request: Request, conn: sqlite3.Connection = Conn):
    _check_project(conn, pid)
    who = body.decider_id or (request.app.state.actor if body.decider_kind == "human" else None)
    if not who:
        raise GateError(422, "DECIDER_REQUIRED", "decider_id is required for the lead agent")
    return approvals.decide(conn, request.app.state.bus, pid, aid, body.outcome, decider_kind=body.decider_kind,
                            decider_id=who, note=body.note, answer=body.answer)


@router.post("/approvals/{aid}/reverse")
def reverse(pid: str, aid: str, body: Note, request: Request, conn: sqlite3.Connection = Conn):
    _check_project(conn, pid)
    return approvals.reverse(conn, request.app.state.bus, pid, aid, decider_id=request.app.state.actor,
                             note=body.note)


@router.post("/approvals/{aid}/take-over")
def take_over(pid: str, aid: str, request: Request, conn: sqlite3.Connection = Conn):
    _check_project(conn, pid)
    return approvals.take_over(conn, request.app.state.bus, pid, aid, decider_id=request.app.state.actor)


@router.post("/approvals/{aid}/escalate")
def escalate(pid: str, aid: str, body: Escalate, request: Request, conn: sqlite3.Connection = Conn):
    _check_project(conn, pid)
    return approvals.escalate(conn, request.app.state.bus, pid, aid, decider_id=body.decider_id, note=body.note)


@router.get("/gates/preview")
def gate_preview(pid: str, gate: str, role: str | None = None, action: str | None = None,
                 autonomy: Literal["supervised", "autonomous"] | None = None,
                 usd_per_task: float | None = Query(None), gpu_hours_per_task: float | None = Query(None),
                 conn: sqlite3.Connection = Conn):
    """Who decides for `role` doing `action` at `gate`. `autonomy` defaults to the project's."""
    _check_project(conn, pid)
    if gate not in approvals.GATES:
        raise GateError(422, "UNKNOWN_GATE", f"unknown gate '{gate}'")
    policy, current = load_policy(conn, pid)
    amount = {k: v for k, v in (("usd_per_task", usd_per_task),
                                ("gpu_hours_per_task", gpu_hours_per_task)) if v is not None}
    return preview(policy, gate=gate, role=role, action=action, autonomy=autonomy or current,
                   amount=amount or None) | {"autonomy": autonomy or current}


@router.get("/autonomy")
def get_autonomy(pid: str, conn: sqlite3.Connection = Conn):
    _check_project(conn, pid)
    return {"autonomy": conn.execute("SELECT autonomy FROM project WHERE id = ?", (pid,)).fetchone()[0]}


@router.put("/autonomy")
def put_autonomy(pid: str, body: SetAutonomy, request: Request, conn: sqlite3.Connection = Conn):
    return set_autonomy(conn, request.app.state.bus, pid, body.autonomy, actor_id=request.app.state.actor)


@router.post("/tasks/{tid}/transition")
def task_transition(pid: str, tid: str, body: Transition, request: Request, conn: sqlite3.Connection = Conn):
    _check_project(conn, pid)
    return tasks.transition(conn, request.app.state.bus, pid, tid, body.to, actor_id=request.app.state.actor,
                            note=body.note)


def install(app: FastAPI) -> None:
    """Add the gate routes and the GateError handler to the app."""

    @app.exception_handler(GateError)
    async def _gate_error(_: Request, e: GateError):
        return JSONResponse({"error": {"code": e.code, "message": e.message, "details": []}},
                            status_code=e.status)

    app.include_router(router)
