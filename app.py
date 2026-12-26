"""Ninety North: climb 180° from the South Pole to the North Pole by naming niche things
(at most 5 answers).

Run locally:  uv run uvicorn app:app --port 8800
"""
from __future__ import annotations

import json
import random
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import judge

HERE = Path(__file__).resolve().parent
ROUNDS = 5             # at most this many questions
GOAL_DEG = 180.0       # degrees of latitude from 90°S to 90°N
# Each answer's niche score (0-100) becomes degrees climbed, in direct proportion:
# degrees = MAX_ANSWER_DEG * niche / 100, the same in every round of every run.
# The most one answer can earn is 72°, so it takes at least 3 answers to reach the pole.
MAX_ANSWER_DEG = 72.0
MAX_ANSWER = 80
PROMPT_SECONDS = 30    # each prompt expires this long after it is shown; a late answer scores 0
GRACE_SECONDS = 1.5    # allowance for network delay on an answer sent just before the buzzer
PRESENCE_TTL = 30.0    # an open page this many seconds silent is shown as asleep on /admin
PRESENCE_MAX_SILENCE = 12 * 3600.0  # a page that never said goodbye (crash, dead battery) is dropped after this


def degrees_for(niche: float) -> float:
    """Convert a 0-100 niche score to degrees climbed (0 for invalid/zero)."""
    niche = max(0.0, min(100.0, float(niche)))
    return MAX_ANSWER_DEG * niche / 100.0


PROMPTS: list[str] = json.loads((HERE / "prompts.json").read_text())

app = FastAPI(title="Ninety North")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

# run_id -> {"prompts", "opened": [float | None] * ROUNDS, "scores": [dict | None] * ROUNDS,
#            "started", "finished"}. In memory: a restart clears runs.
RUNS: dict[str, dict] = {}
CLIENTS: dict[str, dict] = {}  # client_id -> live presence reported by a connected page
LEFT_PAGES: dict[str, float] = {}  # page_id -> when that page load closed, so a late report can't bring it back
PENDING: dict[str, dict[int, dict]] = {}  # run_id -> {round: pending answer awaiting the judge}
LOCK = threading.Lock()
PRESENCE_LOCK = threading.Lock()
SERVER_STARTED = time.time()


class AnswerRequest(BaseModel):
    round: int = Field(ge=0, lt=ROUNDS)
    answer: str = ""
    timed_out: bool = False  # the page's countdown hit zero


class PresenceAnswer(BaseModel):
    round: int = Field(default=0, ge=0, le=ROUNDS)
    prompt: str = Field(default="", max_length=200)
    answer: str = Field(default="", max_length=120)
    valid: bool = False
    expired: bool = False
    niche: int = Field(default=0, ge=0, le=100)
    degrees: float = Field(default=0.0, ge=0.0, le=GOAL_DEG)
    matched: str = Field(default="", max_length=200)
    source: str = Field(default="", max_length=40)
    comment: str = Field(default="", max_length=300)
    llm_provider: str = Field(default="", max_length=60)
    llm_model: str = Field(default="", max_length=120)
    llm_session_id: str = Field(default="", max_length=120)
    llm_reasoning: str = Field(default="", max_length=4000)
    llm_response: str = Field(default="", max_length=2000)


class PresenceRequest(BaseModel):
    client_id: str = Field(min_length=1, max_length=80)
    page_id: str = Field(default="", max_length=80)  # one page load; a refresh keeps client_id only
    phase: str = Field(default="loading", max_length=40)
    round: int = Field(default=0, ge=0, le=ROUNDS)
    prompt: str = Field(default="", max_length=200)
    typed: str = Field(default="", max_length=MAX_ANSWER)
    history: list[PresenceAnswer] = Field(default_factory=list)
    box_lat: float = Field(default=-90.0, ge=-90.0, le=90.0)
    climbed: float = Field(default=0.0, ge=0.0, le=GOAL_DEG)
    tier: str = Field(default="", max_length=40)
    run_id: str = Field(default="", max_length=80)
    seconds_left: float | None = Field(default=None, ge=0.0, le=PROMPT_SECONDS)


class LeaveRequest(BaseModel):
    client_id: str = Field(min_length=1, max_length=80)
    page_id: str = Field(default="", max_length=80)


TIMES_UP = {"valid": False, "niche": 0, "comment": "Time's up! The prompt expired.", "expired": True,
            "matched": None, "source": "timeout"}


def _run(run_id: str) -> dict:
    run = RUNS.get(run_id)
    if not run:
        raise HTTPException(404, "That challenge has expired. Start again.")
    return run


def _climbed(run: dict) -> float:
    """Degrees climbed so far, capped at the pole."""
    total = sum(degrees_for(s["niche"]) for s in run["scores"] if s)
    return min(GOAL_DEG, round(total, 1))


def _answered(run: dict) -> int:
    return sum(1 for s in run["scores"] if s)


def _done(run: dict) -> bool:
    return _climbed(run) >= GOAL_DEG or _answered(run) == ROUNDS


def _check_order(run: dict, rnd: int) -> None:
    if _done(run):
        raise HTTPException(409, "This climb is already over.")
    if run["scores"][rnd] is not None:
        raise HTTPException(409, "That round is already scored.")
    if any(s is None for s in run["scores"][:rnd]):
        raise HTTPException(409, "Answer the rounds in order.")


def _record(run: dict, rnd: int, text: str, verdict: dict) -> dict:
    with LOCK:
        if run["scores"][rnd] is None:
            run["scores"][rnd] = {"answer": text, "expired": False, **verdict,
                                  "degrees": round(degrees_for(verdict["niche"]), 1),
                                  "secs": round(min(time.time() - run["opened"][rnd], PROMPT_SECONDS), 1)}
            if _done(run) and not run["finished"]:
                run["finished"] = time.time()
        return run["scores"][rnd]


def _elapsed(run: dict) -> float:
    return round((run["finished"] or time.time()) - run["started"], 1)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(HERE / "static" / "index.html")


@app.get("/admin")
def admin() -> FileResponse:
    return FileResponse(HERE / "static" / "admin.html")


@app.get("/api/config")
def config() -> dict:
    return {"rounds": ROUNDS, "goal_deg": GOAL_DEG,
            "max_answer_deg": MAX_ANSWER_DEG,
            "max_answer": MAX_ANSWER, "prompt_seconds": PROMPT_SECONDS}


def _client_ip(request: Request) -> str:
    """The visitor's IP, preferring the proxy headers Caddy sets in production."""
    for header in ("x-forwarded-for", "x-real-ip"):
        value = request.headers.get(header, "")
        if value.strip():
            return value.split(",")[0].strip()[:64]
    return request.client.host[:64] if request.client else "unknown"


def _device_label(user_agent: str) -> str:
    """A short friendly label like 'iPhone · Safari' from the User-Agent header."""
    ua = user_agent or ""
    if "iPhone" in ua:
        device = "iPhone"
    elif "iPad" in ua:
        device = "iPad"
    elif "Android" in ua:
        device = "Android"
    elif "Windows" in ua:
        device = "Windows"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        device = "Mac"
    elif "CrOS" in ua:
        device = "Chromebook"
    elif "Linux" in ua:
        device = "Linux"
    else:
        device = "Unknown device"
    if "Edg/" in ua or "EdgA/" in ua or "EdgiOS/" in ua:
        browser = "Edge"
    elif "OPR/" in ua or "Opera" in ua:
        browser = "Opera"
    elif "SamsungBrowser/" in ua:
        browser = "Samsung Internet"
    elif "Firefox/" in ua or "FxiOS/" in ua:
        browser = "Firefox"
    elif "Chrome/" in ua or "CriOS/" in ua:
        browser = "Chrome"
    elif "Safari/" in ua:
        browser = "Safari"
    else:
        browser = "Unknown browser"
    return f"{device} · {browser}"


@app.post("/api/presence")
def presence(req: PresenceRequest, request: Request) -> dict:
    """Record what a connected page is doing, for the live /admin view."""
    now = time.time()
    history = [h.model_dump() for h in req.history[-ROUNDS:]]
    scored = {h["round"] for h in history}
    with PRESENCE_LOCK:
        if req.page_id in LEFT_PAGES:
            return {"ok": True}
        prev = CLIENTS.get(req.client_id)
        # Show an answer as pending on /admin while the judge is still working on it.
        if req.run_id:
            pend = PENDING.get(req.run_id)
            if pend:
                for rnd, item in list(pend.items()):
                    if item["round"] in scored:
                        pend.pop(rnd, None)
                    else:
                        history.append(item)
                if not pend:
                    PENDING.pop(req.run_id, None)
        CLIENTS[req.client_id] = {
            "client_id": req.client_id,
            "page_id": req.page_id,
            "ip": _client_ip(request),
            "device": _device_label(request.headers.get("user-agent", "")),
            "connected_since": prev["connected_since"] if prev else now,
            "last_seen": now,
            "phase": req.phase,
            "round": req.round,
            "prompt": req.prompt,
            "typed": req.typed,
            "history": history,
            "box_lat": round(req.box_lat, 1),
            "climbed": round(req.climbed, 1),
            "tier": req.tier,
            "run_id": req.run_id,
            "seconds_left": round(req.seconds_left, 1) if req.seconds_left is not None else None,
        }
    return {"ok": True}


@app.post("/api/presence/leave")
def presence_leave(req: LeaveRequest) -> dict:
    """Remove a page immediately when it closes or navigates away."""
    with PRESENCE_LOCK:
        now = time.time()
        for pid in [p for p, t in LEFT_PAGES.items() if now - t > 300]:
            LEFT_PAGES.pop(pid)
        if req.page_id:
            LEFT_PAGES[req.page_id] = now
            current = CLIENTS.get(req.client_id)
            if current and current["page_id"] != req.page_id:
                return {"ok": True}  # the tab was refreshed and its new page already reported in
        prev = CLIENTS.pop(req.client_id, None)
        if prev and prev.get("run_id"):
            PENDING.pop(prev["run_id"], None)
    return {"ok": True}


@app.get("/api/admin/live")
def admin_live() -> dict:
    now = time.time()
    with PRESENCE_LOCK:
        stale = [cid for cid, c in CLIENTS.items() if now - c["last_seen"] > PRESENCE_MAX_SILENCE]
        for cid in stale:
            gone = CLIENTS.pop(cid, None)
            if gone and gone.get("run_id"):
                PENDING.pop(gone["run_id"], None)
        for run_id in list(PENDING):
            for rnd, item in list(PENDING[run_id].items()):
                if now - item["pending_since"] > PRESENCE_TTL:
                    PENDING[run_id].pop(rnd, None)
            if not PENDING[run_id]:
                PENDING.pop(run_id, None)
        clients = sorted(CLIENTS.values(), key=lambda c: (
            {"playing": 0, "rules": 1, "finished": 2, "won": 3}.get(c["phase"], 4),
            c["connected_since"]))
        clients = [{**c, "asleep": now - c["last_seen"] > PRESENCE_TTL} for c in clients]
    return {"now": now, "server_started": SERVER_STARTED,
            "rounds": ROUNDS, "goal_deg": GOAL_DEG,
            "prompt_seconds": PROMPT_SECONDS, "clients": clients}


@app.post("/api/challenge/start")
def start() -> dict:
    run_id = uuid.uuid4().hex
    with LOCK:
        RUNS[run_id] = {"prompts": random.sample(PROMPTS, ROUNDS), "opened": [None] * ROUNDS,
                        "scores": [None] * ROUNDS, "started": time.time(), "finished": None}
    return {"run_id": run_id}  # prompts are revealed by /open


@app.post("/api/challenge/{run_id}/round/{rnd}/open")
def open_round(run_id: str, rnd: int) -> dict:
    """Show a prompt and start its countdown. Opening again (e.g. after a refresh) does not reset it."""
    run = _run(run_id)
    if not 0 <= rnd < ROUNDS:
        raise HTTPException(404, "No such round.")
    _check_order(run, rnd)
    with LOCK:
        if run["opened"][rnd] is None:
            run["opened"][rnd] = time.time()
    remaining = max(0.0, run["opened"][rnd] + PROMPT_SECONDS - time.time())
    return {"round": rnd, "prompt": run["prompts"][rnd], "seconds": PROMPT_SECONDS,
            "remaining": round(remaining, 2)}


@app.post("/api/challenge/{run_id}/answer")
def answer(run_id: str, req: AnswerRequest) -> dict:
    run = _run(run_id)
    _check_order(run, req.round)
    opened = run["opened"][req.round]
    if opened is None:
        raise HTTPException(409, "That prompt hasn't been shown yet.")
    text = " ".join(req.answer.split())[:MAX_ANSWER]
    late = time.time() - opened  # measured on arrival, before the judge runs
    if late > PROMPT_SECONDS + GRACE_SECONDS or (req.timed_out and late >= PROMPT_SECONDS - GRACE_SECONDS):
        verdict = _record(run, req.round, text, TIMES_UP)
    else:
        if req.timed_out:
            raise HTTPException(409, "There's still time on the clock.")
        if not text:
            raise HTTPException(400, "Type an answer first.")
        # Record the answer as pending before the judge runs so /admin can show it immediately.
        pending_item = {
            "round": req.round + 1,
            "prompt": run["prompts"][req.round], "answer": text,
            "valid": False, "expired": False, "niche": 0, "degrees": 0.0,
            "matched": "", "source": "pending", "comment": "",
            "llm_provider": "", "llm_model": "", "llm_session_id": "",
            "llm_reasoning": "", "llm_response": "",
            "pending": True, "pending_since": time.time(),
        }
        with PRESENCE_LOCK:
            PENDING.setdefault(run_id, {})[req.round] = pending_item
        try:
            verdict = judge.score(run["prompts"][req.round], text)
        except judge.JudgeError as e:
            with PRESENCE_LOCK:
                PENDING.get(run_id, {}).pop(req.round, None)
            print(f"[judge] {e}")
            raise HTTPException(503, "The judge is unavailable. Try again.")
        verdict = _record(run, req.round, text, verdict)
    return {**verdict, "climbed": _climbed(run), "done": _done(run), "elapsed": _elapsed(run)}


@app.get("/api/challenge/{run_id}/result")
def result(run_id: str) -> dict:
    run = _run(run_id)
    if not _done(run):
        raise HTTPException(409, "Keep climbing first.")
    climbed = _climbed(run)
    return {"passed": climbed >= GOAL_DEG, "climbed": climbed, "goal_deg": GOAL_DEG,
            "answers_used": _answered(run), "elapsed": _elapsed(run)}
