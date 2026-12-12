"""DAASH coordinator HTTP API (docs/DESIGN-0.1.md section 9). JSON throughout.

REST only: no agent work happens here (that is the engine, ``python -m app.engine``).
Process-wide handles (``pool``, ``bus``, ``llm``, ``embedder``, ``settings``) are module
globals created by the lifespan; tests may replace them with fakes before issuing requests.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional

import asyncpg
import httpx
from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from app import api_helpers as H
from app import help as help_pages
from app import help_connect
from app import agent_hosts, connected_api, mcp_server, runner_api
from app import connected_service as CS
from app import remote as R
from app import services
from app.api_state import ModuleState, agent_endpoint_info
from app.bus import DecisionBus, ProposalError
from app.config import Settings
from app.db import create_pool
from app.embeddings import CATALOG, build_embedder, task_text
from app.llm import LLMError
from app.metrics import compute_metrics
from app.models import (
    EmbeddingSetting, FeedbackCreate, GlobalConfig, QualityGenerateRequest, Runner, Swarm, SwarmCreate, SwarmStatus,
    SwarmUpdate, TaskCreate, TaskUpdate, TeamCreate, TeamUpdate,
)
from app.policy import transition as policy_transition
from app.repo import (
    AgentRepo, CallRepo, ConfigRepo, ConnectedAgentRepo, EmbeddingRepo, EventRepo, FeedbackRepo,
    LearningRepo, NoteRepo,
    ProposalRepo, RemoteJobRepo, RunnerRepo, SwarmRepo, TaskRepo, TeamRepo, VerdictRepo,
)
from app.routing import swarm_evidence, validate_config

log = logging.getLogger(__name__)

settings = Settings()
pool: Optional[asyncpg.Pool] = None
bus: DecisionBus = DecisionBus(settings.REDIS_URL, ttl_seconds=settings.BUS_TTL_SECONDS,
                               signals_max=settings.BUS_SIGNALS_MAX)
llm: Any = services.build_llm(settings)
embedder: Any = build_embedder(settings)
#: httpx transport for connected-agent checks and discovery (None = the network; tests fake it)
connector_transport: Any = None
BOOTSTRAP_RUNNER = "local-runner"


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool, bus, llm, embedder
    pool = await create_pool(settings.DATABASE_URL)
    bus = DecisionBus(settings.REDIS_URL, ttl_seconds=settings.BUS_TTL_SECONDS,
                      signals_max=settings.BUS_SIGNALS_MAX)
    llm = services.build_llm(settings)
    embedder = build_embedder(settings)
    if settings.RUNNER_BOOTSTRAP_TOKEN:
        await RunnerRepo(pool).ensure_bootstrap(
            BOOTSTRAP_RUNNER, R.hash_token(settings.RUNNER_BOOTSTRAP_TOKEN))
    if not settings.API_TOKEN:
        log.warning("DAASH_API_TOKEN is not set: the admin API and DAASHboard are OPEN. "
                    "Set it before exposing the coordinator beyond this machine.")
    log.info("Coordinator ready (LLM endpoint %s).", settings.LLM_ENDPOINT)
    try:
        yield
    finally:
        await bus.close()
        await pool.close()
        pool = None


# -- authentication (docs/DESIGN-0.3.md section 4) ------------------------------------------------

_WWW_AUTH = {"WWW-Authenticate": "Bearer"}


async def require_admin(request: Request) -> None:
    """Admin bearer auth for every endpoint except /health, /runner/* (runner tokens) and /mcp
    (DAASH MCP tokens). Open when DAASH_API_TOKEN is empty (local prototype)."""
    expected = settings.API_TOKEN
    if not expected:
        return
    path = request.url.path
    if path == "/health" or path.startswith("/runner/") or path == mcp_server.MCP_PATH:
        return
    if not R.tokens_match(R.bearer_token(request.headers.get("authorization")), expected):
        raise HTTPException(401, "Authentication required", headers=_WWW_AUTH)


app = FastAPI(title="DAASH", lifespan=lifespan, dependencies=[Depends(require_admin)])
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


# -- helpers ------------------------------------------------------------------

def _p() -> asyncpg.Pool:
    if pool is None:
        raise HTTPException(503, "database not ready")
    return pool


def _j(obj: Any) -> Any:
    """JSON-ready form of a model / list of models."""
    if isinstance(obj, list):
        return [_j(o) for o in obj]
    return obj.model_dump(mode="json")


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _swarm_or_404(swarm_id: str) -> Swarm:
    swarm = await SwarmRepo(_p()).get(swarm_id)
    if swarm is None:
        raise HTTPException(404, "swarm not found")
    return swarm


async def _team_or_404(team_id: str):
    team = await TeamRepo(_p()).get(team_id)
    if team is None:
        raise HTTPException(404, "team not found")
    return team


async def _task_or_404(task_id: str):
    task = await TaskRepo(_p()).get(task_id)
    if task is None:
        raise HTTPException(404, "task not found")
    return task


async def _swarm_detail(swarm: Swarm) -> dict:
    teams = await TeamRepo(_p()).list(swarm.id)
    agents = await AgentRepo(_p()).list(swarm.id)
    return {**_j(swarm), "teams": _j(teams), "agents": _j(agents)}


async def _check_config(cfg) -> None:
    connected = None
    if any(d.harness == "connected" for d in cfg.delivery_harnesses):
        connected = {a.id: a for a in await ConnectedAgentRepo(_p()).list()}
    errors = validate_config(cfg, connected)
    if errors:
        raise HTTPException(400, "Invalid swarm config: " + "; ".join(errors))


async def _hard_delete(swarm: Swarm) -> None:
    await SwarmRepo(_p()).delete(swarm.id)
    services.remove_workspace(settings, swarm.id)


# -- health / config / models ------------------------------------------------------

@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "auth_required": bool(settings.API_TOKEN)}


@app.get("/agent-endpoint")
async def agent_endpoint() -> dict:
    """Where agents on other machines reach DAASH's agent-facing port (DAASH_AGENT_PUBLIC_URL,
    docs/DESIGN-0.4.md section 6): for DAASHboard's config snippets, or how to set it."""
    return agent_endpoint_info(settings.AGENT_PUBLIC_URL)


# -- online help (DAASHboard) --------------------------------------------------------------

@app.get("/help")
async def help_topics() -> dict:
    """DAASHboard's Help topics, in menu order (each served at /help/<id>)."""
    return {"topics": [{"id": "prompts", "title": help_pages.TITLE},
                       {"id": "connect", "title": help_connect.TITLE}]}


@app.get("/help/prompts")
async def help_prompts() -> dict:
    """DAASHboard's Help view: how DAASH prompts its agents, rendered from app/prompts.py with
    sample data. `html` is a fragment that DAASHboard styles (dashboard/src/help.css)."""
    return {"title": help_pages.TITLE, "html": help_pages.prompts_html()}


@app.get("/help/connect")
async def help_connect_page() -> dict:
    """DAASHboard's second Help topic: connecting agents that already exist (docs/DESIGN-0.4.md
    section 7), as an HTML fragment like /help/prompts."""
    return {"title": help_connect.TITLE, "html": help_connect.connect_html()}


@app.get("/config")
async def get_config() -> dict:
    return _j(await ConfigRepo(_p()).get_global())


@app.put("/config")
async def put_config(cfg: GlobalConfig) -> dict:
    await _check_config(cfg.default_swarm_config)
    await ConfigRepo(_p()).put_global(cfg)
    return _j(await ConfigRepo(_p()).get_global())


async def _embedder_health() -> Optional[dict]:
    """The embedder service's /health, or None when it does not answer (2 s)."""
    url = (settings.EMBEDDER_URL or "").rstrip("/")
    if not url:
        return None
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            r = await client.get(url + "/health")
        return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


@app.get("/embeddings")
async def get_embeddings() -> dict:
    """The embedding model for search (docs/DESIGN-0.4.1.md section 6): the user's choice, the
    embedder's state, how many tasks, learnings and memories its model has embedded, and the
    catalog DAASHboard offers."""
    repo = EmbeddingRepo(_p())
    setting = await repo.get_setting(settings.EMBEDDING_MODEL)
    status = await repo.status()
    health = await _embedder_health()
    return {
        "setting": setting.model_dump(mode="json"),
        "status": status,
        "counts": await repo.counts(status.get("active_model")),
        "indexes": await repo.vector_indexes(),
        "service": {"configured": bool(settings.EMBEDDER_URL), "reachable": health is not None,
                    "health": health},
        "default_model": settings.EMBEDDING_MODEL,
        "catalog": [dataclasses.asdict(m) for m in CATALOG],
    }


@app.put("/embeddings")
async def put_embeddings(setting: EmbeddingSetting) -> dict:
    """Choose the embedding model. The embedder service loads it (downloading it if needed) and
    re-embeds every task, learning and memory."""
    await EmbeddingRepo(_p()).put_setting(setting)
    return await get_embeddings()


@app.get("/models")
async def get_models() -> dict:
    try:
        models = await asyncio.wait_for(llm.list_models(), timeout=5)
        return {"models": models, "endpoint": settings.LLM_ENDPOINT, "reachable": True}
    except Exception as exc:  # noqa: BLE001 - never a 500
        log.warning("model listing failed: %r", exc)
        return {"models": [], "endpoint": settings.LLM_ENDPOINT, "reachable": False}


@app.get("/availability")
async def get_availability(check: bool = True) -> dict:
    """What swarms can use right now (DAASHboard's Agents & models page): every model in
    escalation order, every agent harness with the runners that offer it, and every connected
    agent (docs/DESIGN-0.4.md section 5.7; direct ones are checked at most once a minute, unless
    `check=false`). Judged against the live swarm's settings, else the defaults for new swarms
    (`scope`)."""
    gateway = await get_models()
    live = await SwarmRepo(_p()).get_live()
    cfg = live.config if live else (await ConfigRepo(_p()).get_global()).default_swarm_config
    runners = (await list_runners())["runners"]
    connected = await CS.availability_rows(_p(), cfg, runners, transport=connector_transport,
                                           check=check)
    return {"gateway": {"endpoint": gateway["endpoint"], "reachable": gateway["reachable"]},
            "scope": {"swarm_id": live.id, "swarm_name": live.name,
                      "lifecycle_state": live.lifecycle_state} if live else None,
            **H.availability(cfg, gateway["models"], gateway["reachable"], runners),
            "connected_agents": connected,
            "agent_endpoint": agent_endpoint_info(settings.AGENT_PUBLIC_URL)}


# -- swarms -----------------------------------------------------------------------------

@app.get("/swarms")
async def list_swarms() -> dict:
    return {"swarms": _j(await SwarmRepo(_p()).list())}


@app.get("/swarms/active")
async def get_active_swarm():
    swarm = await SwarmRepo(_p()).get_live()
    return None if swarm is None else await _swarm_detail(swarm)


@app.post("/swarms", status_code=201)
async def create_swarm(req: SwarmCreate) -> dict:
    repo = SwarmRepo(_p())
    cfg = req.config or (await ConfigRepo(_p()).get_global()).default_swarm_config
    await _check_config(cfg)
    live = await repo.get_live()
    if live is not None:
        raise HTTPException(409, f"A live swarm already exists: '{live.name}' "
                                 f"({live.lifecycle_state}). Archive or delete it first.")
    try:
        swarm = await repo.create(req.name, req.vision_statement, req.definition_of_done, cfg)
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "A live swarm already exists. Archive or delete it first.")
    try:
        services.ensure_workspace(settings, swarm.id)
        for t in req.teams:
            await services.create_team(_p(), swarm, t.name, t.mission_statement)
        await services.ensure_coordinator(_p(), swarm)
        await EventRepo(_p()).add(swarm.id, "swarm", actor="user",
                                  detail=f"Swarm '{swarm.name}' created.")
    except Exception:
        await _hard_delete(swarm)
        raise
    return await _swarm_detail(swarm)


@app.get("/swarms/{swarm_id}")
async def get_swarm(swarm_id: str) -> dict:
    return await _swarm_detail(await _swarm_or_404(swarm_id))


@app.patch("/swarms/{swarm_id}")
async def update_swarm(swarm_id: str, req: SwarmUpdate) -> dict:
    swarm = await _swarm_or_404(swarm_id)
    fields = req.model_dump(exclude_unset=True)
    if fields.get("vision_statement") is not None and \
            swarm.lifecycle_state != SwarmStatus.CREATED.value:
        raise HTTPException(409, "The vision can only be changed while the swarm is CREATED.")
    if fields.get("config") is not None:
        await _check_config(req.config)
    fields = {k: v for k, v in fields.items() if v is not None}
    if "config" in fields:
        fields["config"] = req.config
    if fields:
        swarm = await SwarmRepo(_p()).update(swarm_id, **fields) or swarm
    return await _swarm_detail(swarm)


@app.post("/swarms/{swarm_id}/transitions/{action}")
async def transition_swarm(swarm_id: str, action: str) -> dict:
    swarm = await _swarm_or_404(swarm_id)
    try:
        new_state = policy_transition(swarm.lifecycle_state, action)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if action == "delete":
        await _hard_delete(swarm)
        return {"deleted": True, "id": swarm_id}
    fields = H.transition_fields(action, new_state, swarm.started_at, _now())
    updated = await SwarmRepo(_p()).update(swarm_id, **fields)
    await EventRepo(_p()).add(swarm_id, "swarm", actor="user",
                              detail=H.transition_detail(action, swarm.lifecycle_state, new_state))
    if action == "verify":
        await services.close_open_tasks(_p(), swarm_id, services.VERIFY_CLOSE_REASON)
    return await _swarm_detail(updated or swarm)


@app.post("/swarms/{swarm_id}/feedback", status_code=201)
async def post_feedback(swarm_id: str, req: FeedbackCreate) -> dict:
    swarm = await _swarm_or_404(swarm_id)
    fb = await FeedbackRepo(_p()).add(swarm_id, req.text)
    await EventRepo(_p()).add(swarm_id, "feedback", actor="user",
                              detail=f"User feedback: {req.text}")
    if swarm.lifecycle_state == SwarmStatus.PAUSED.value:
        new_state = policy_transition(swarm.lifecycle_state, "feedback")
        swarm = await SwarmRepo(_p()).update(swarm_id, lifecycle_state=new_state) or swarm
        await EventRepo(_p()).add(swarm_id, "swarm", actor="user",
                                  detail=H.transition_detail("feedback", "PAUSED", new_state))
    return {**_j(fb), "lifecycle_state": swarm.lifecycle_state}


@app.get("/swarms/{swarm_id}/feedback")
async def list_feedback(swarm_id: str) -> dict:
    await _swarm_or_404(swarm_id)
    return {"feedback": _j(await FeedbackRepo(_p()).list(swarm_id))}


@app.delete("/swarms/{swarm_id}")
async def delete_swarm(swarm_id: str) -> dict:
    swarm = await _swarm_or_404(swarm_id)
    if swarm.lifecycle_state not in ("CREATED", "VERIFICATION", "ARCHIVED"):
        raise HTTPException(409, f"Cannot delete a swarm in state {swarm.lifecycle_state}; "
                                 f"only CREATED, VERIFICATION or ARCHIVED swarms can be deleted.")
    await _hard_delete(swarm)
    return {"deleted": True, "id": swarm_id}


@app.get("/swarms/{swarm_id}/board")
async def get_board(swarm_id: str) -> dict:
    swarm = await _swarm_or_404(swarm_id)
    teams = await TeamRepo(_p()).list(swarm_id)
    agents = await AgentRepo(_p()).list(swarm_id)
    tasks = await TaskRepo(_p()).list(swarm_id=swarm_id)
    coordinator = next((a for a in agents if a.team_id is None
                        and a.role == "swarm_coordinator"), None)
    # 0.5 (docs/DESIGN-0.5.md section 4.2): each delivery agent's standing note and the record
    # the evidence builds (Done / Failed / rework), for the roster on the Agents page.
    notes = {n.agent_id: n.note for n in await NoteRepo(_p()).list_for_swarm(swarm_id)}
    evidence = swarm_evidence(agents, tasks)
    return {
        "swarm": _j(swarm),
        "coordinator": _j(coordinator) if coordinator else None,
        "teams": [{"team": _j(t),
                   "agents": _j([a for a in agents if a.team_id == t.id]),
                   "tasks": _j([x for x in tasks if x.team_id == t.id]),
                   "notes": {a.id: notes[a.id] for a in agents if a.id in notes},
                   "evidence": {a.id: {"done": e.done, "failed": e.failed, "reworks": e.reworks}
                                for a in agents if (e := evidence.get(a.id))}}
                  for t in teams],
    }


@app.get("/swarms/{swarm_id}/metrics")
async def get_metrics(swarm_id: str) -> dict:
    swarm = await _swarm_or_404(swarm_id)
    now = _now()
    tasks = await TaskRepo(_p()).list(swarm_id=swarm_id)
    events = await EventRepo(_p()).list_since(swarm_id, None)
    calls = await CallRepo(_p()).list_for_swarm(swarm_id)
    teams = await TeamRepo(_p()).list(swarm_id)
    m = compute_metrics(tasks, events, calls, teams, now, prices=swarm.config.model_prices)
    m["limits"] = H.limits_block(swarm.config.limits, swarm.started_at,
                                 m["tokens"]["total"], m["cost_usd"], now)
    return m


@app.get("/swarms/{swarm_id}/events")
async def list_events(swarm_id: str, limit: int = 100, team_id: Optional[str] = None,
                      task_id: Optional[str] = None) -> dict:
    await _swarm_or_404(swarm_id)
    limit = max(1, min(limit, 1000))
    return {"events": _j(await EventRepo(_p()).list(swarm_id, limit=limit, team_id=team_id,
                                                    task_id=task_id))}


@app.get("/swarms/{swarm_id}/artifacts")
async def list_artifacts(swarm_id: str) -> dict:
    await _swarm_or_404(swarm_id)
    root = services.workspace_dir(settings, swarm_id)
    return {"files": await asyncio.to_thread(H.list_artifacts, root)}


@app.get("/swarms/{swarm_id}/artifacts/{path:path}")
async def read_artifact(swarm_id: str, path: str) -> dict:
    await _swarm_or_404(swarm_id)
    root = services.workspace_dir(settings, swarm_id)
    try:
        return await asyncio.to_thread(H.read_artifact, root, path)
    except FileNotFoundError:
        raise HTTPException(404, "artifact not found")


@app.get("/swarms/{swarm_id}/learnings")
async def list_learnings(swarm_id: str) -> dict:
    await _swarm_or_404(swarm_id)
    return {"learnings": _j(await LearningRepo(_p()).list(swarm_id))}


@app.get("/swarms/{swarm_id}/proposals")
async def list_swarm_proposals(swarm_id: str) -> dict:
    await _swarm_or_404(swarm_id)
    return {"proposals": _j(await ProposalRepo(_p()).list(swarm_id))}


@app.get("/agents/{agent_id}/calls")
async def list_agent_calls(agent_id: str, limit: int = 20) -> dict:
    if await AgentRepo(_p()).get(agent_id) is None:
        raise HTTPException(404, "agent not found")
    return {"calls": _j(await CallRepo(_p()).list_for_agent(agent_id, limit=max(1, min(limit, 200))))}


# -- teams ---------------------------------------------------------------------------------

@app.get("/teams")
async def list_teams(swarm_id: Optional[str] = None) -> dict:
    if swarm_id is None:
        swarm = await SwarmRepo(_p()).get_live()
        if swarm is None:
            return {"teams": []}
        swarm_id = swarm.id
    return {"teams": _j(await TeamRepo(_p()).list(swarm_id))}


@app.post("/teams", status_code=201)
async def create_team(req: TeamCreate) -> dict:
    swarm = await _swarm_or_404(req.swarm_id)
    if swarm.lifecycle_state in SwarmStatus.terminal():
        raise HTTPException(409, f"Cannot add a team to a {swarm.lifecycle_state} swarm.")
    team = await services.create_team(_p(), swarm, req.name, req.mission_statement)
    agents = await AgentRepo(_p()).list(swarm.id, team_id=team.id)
    return {**_j(team), "agents": _j(agents)}


@app.get("/teams/{team_id}")
async def get_team(team_id: str) -> dict:
    team = await _team_or_404(team_id)
    return {**_j(team), "agents": _j(await AgentRepo(_p()).list(team.swarm_id, team_id=team.id))}


@app.patch("/teams/{team_id}")
async def update_team(team_id: str, req: TeamUpdate) -> dict:
    await _team_or_404(team_id)
    fields = {k: (v.value if hasattr(v, "value") else v)
              for k, v in req.model_dump(exclude_unset=True).items() if v is not None}
    team = await TeamRepo(_p()).update(team_id, **fields) if fields else await _team_or_404(team_id)
    return _j(team)


@app.delete("/teams/{team_id}")
async def delete_team(team_id: str) -> dict:
    team = await _team_or_404(team_id)
    await TeamRepo(_p()).delete(team_id)
    await EventRepo(_p()).add(team.swarm_id, "team", actor="user",
                              detail=f"Team '{team.name}' deleted by the user.")
    return {"deleted": True, "id": team_id}


@app.get("/teams/{team_id}/quality")
async def get_team_quality(team_id: str) -> dict:
    team = await _team_or_404(team_id)
    return {"team_id": team.id, "definition_of_ready": team.definition_of_ready,
            "definition_of_done": team.definition_of_done}


@app.post("/teams/{team_id}/quality", status_code=201)
async def generate_team_quality(
        team_id: str, req: Optional[QualityGenerateRequest] = Body(default=None)) -> dict:
    req = req or QualityGenerateRequest()
    team = await _team_or_404(team_id)
    swarm = await _swarm_or_404(team.swarm_id)
    try:
        team = await services.generate_standards(
            _p(), llm, swarm, team, dor_guidance=req.dor_guidance,
            dod_guidance=req.dod_guidance, embedder=embedder)
    except LLMError as exc:
        raise HTTPException(502, f"Quality Judgement could not generate standards: {exc}")
    return {"team_id": team.id, "definition_of_ready": team.definition_of_ready,
            "definition_of_done": team.definition_of_done}


# -- tasks -------------------------------------------------------------------------------------

@app.get("/tasks")
async def list_tasks(swarm_id: Optional[str] = None, team_id: Optional[str] = None,
                     status: Optional[str] = None) -> dict:
    if swarm_id is None and team_id is None:
        live = await SwarmRepo(_p()).get_live()
        if live is None:
            return {"tasks": []}
        swarm_id = live.id
    return {"tasks": _j(await TaskRepo(_p()).list(swarm_id=swarm_id, team_id=team_id,
                                                 status=status))}


@app.post("/tasks", status_code=201)
async def create_task(req: TaskCreate) -> dict:
    team = await _team_or_404(req.team_id)
    problem = H.criteria_error(req.acceptance_criteria)
    if not problem and not req.acceptance_criteria:
        problem = ("A task needs at least one acceptance criterion: the Definition of Ready "
                   "never commits a task without one.")
    if problem:
        raise HTTPException(422, problem)
    emb = await embedder.document(task_text(req.name, req.description))   # never raises
    task = await TaskRepo(_p()).create(team.swarm_id, req, created_by="user", embedding=emb)
    await EventRepo(_p()).add(team.swarm_id, "created", team_id=team.id, task_id=task.id,
                              to_status=task.status, actor="user",
                              detail=f"User created task '{task.name}'.")
    return _j(task)


@app.get("/tasks/{task_id}")
async def get_task(task_id: str) -> dict:
    task = await _task_or_404(task_id)
    verdicts = await VerdictRepo(_p()).list_for_task(task_id)
    events = await EventRepo(_p()).list(task.swarm_id, limit=200, task_id=task_id)
    children = await TaskRepo(_p()).children(task_id)
    return {**_j(task), "verdicts": _j(verdicts), "events": _j(events), "children": _j(children)}


_STATUS_EVENT_KIND = {"Rejected": "rejected", "Done": "done", "Failed": "failed",
                      "Ready": "approved", "In-Progress": "committed", "Review": "submitted",
                      "Pending": "rework"}


@app.patch("/tasks/{task_id}")
async def update_task(task_id: str, req: TaskUpdate) -> dict:
    task = await _task_or_404(task_id)
    fields = H.task_patch_fields(req.model_dump(exclude_unset=True))
    if not fields:
        return _j(task)
    updated = await TaskRepo(_p()).update(task_id, **fields)
    new_status = fields.get("status")
    changed = ", ".join(sorted(k for k in fields if k not in
                               ("assigned_agent_id", "approved_at", "committed_at", "done_at")))
    if new_status and new_status != task.status:
        detail = f"User moved task '{task.name}' from {task.status} to {new_status}."
        if fields.get("rejection_reason"):
            detail += f" Reason: {fields['rejection_reason']}"
        kind = _STATUS_EVENT_KIND.get(new_status, "feedback")
    else:
        detail = f"User edited task '{task.name}' ({changed})."
        kind = "feedback"
    await EventRepo(_p()).add(task.swarm_id, kind, team_id=task.team_id, task_id=task_id,
                              from_status=task.status if new_status else None,
                              to_status=new_status, actor="user", detail=detail)
    return _j(updated)


@app.delete("/tasks/{task_id}", status_code=204)
async def delete_task(task_id: str) -> None:
    task = await _task_or_404(task_id)
    await TaskRepo(_p()).delete(task_id)
    await EventRepo(_p()).add(task.swarm_id, "feedback", team_id=task.team_id, actor="user",
                              detail=f"User deleted task '{task.name}'.")


# -- Decision Bus (unchanged) --------------------------------------------------------------

class SignalPublishRequest(BaseModel):
    kind: str = Field(..., min_length=1, max_length=100)
    team_id: Optional[str] = None
    task_id: Optional[str] = None
    payload: dict = Field(default_factory=dict)


class ProposalCreateRequest(BaseModel):
    team_id: str = Field(..., min_length=1)
    question: str = Field(..., min_length=1)
    quorum: int = Field(1, ge=1)
    task_id: Optional[str] = None


class VoteRequest(BaseModel):
    voter: str = Field(..., min_length=1)
    approve: bool


@app.post("/decisions", status_code=201)
async def publish_decision(req: SignalPublishRequest) -> dict:
    signal = await bus.publish(req.kind, team_id=req.team_id, task_id=req.task_id,
                               payload=req.payload)
    return signal.model_dump()


@app.get("/decisions")
async def list_decisions(limit: int = 50) -> dict:
    signals = await bus.recent_signals(limit=limit)
    return {"signals": [s.model_dump() for s in signals]}


@app.post("/proposals", status_code=201)
async def create_proposal(req: ProposalCreateRequest) -> dict:
    proposal = await bus.create_proposal(req.team_id, req.question, quorum=req.quorum,
                                         task_id=req.task_id)
    return proposal.model_dump()


@app.get("/proposals")
async def list_proposals(team_id: Optional[str] = None) -> dict:
    proposals = await bus.list_proposals(team_id=team_id)
    return {"proposals": [p.model_dump() for p in proposals]}


@app.get("/proposals/{proposal_id}")
async def get_proposal(proposal_id: str) -> dict:
    proposal = await bus.get_proposal(proposal_id)
    if proposal is None:
        raise HTTPException(404, "proposal not found")
    return proposal.model_dump()


@app.post("/proposals/{proposal_id}/votes")
async def cast_vote(proposal_id: str, req: VoteRequest) -> dict:
    try:
        proposal = await bus.cast_vote(proposal_id, voter=req.voter, approve=req.approve)
    except ProposalError as exc:
        status = {"notfound": 404, "resolved": 409, "duplicate": 409}[exc.code]
        raise HTTPException(status, str(exc))
    signal_kind = f"proposal_{proposal.status}" if proposal.status != "pending" else "proposal_vote"
    await bus.publish(signal_kind, team_id=proposal.team_id, task_id=proposal.task_id,
                      payload={"proposal_id": proposal.id, "voter": req.voter,
                               "vote": "approve" if req.approve else "reject",
                               "status": proposal.status})
    return proposal.model_dump()


# -- runners: admin management (docs/DESIGN-0.3.md section 4) ------------------------------------------

class RunnerCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class RunnerPatchRequest(BaseModel):
    enabled: bool


def _runner_json(r: Runner, active: dict[str, int], now: datetime) -> dict:
    online = bool(r.enabled and r.last_seen_at is not None
                  and (now - r.last_seen_at).total_seconds() <= R.ONLINE_SECONDS)
    return {**r.model_dump(mode="json"), "online": online,
            "active_jobs": active.get(r.id, 0)}


async def _runner_view(r: Runner) -> dict:
    return _runner_json(r, await RunnerRepo(_p()).active_job_counts(), _now())


@app.post("/runners", status_code=201)
async def create_runner(req: RunnerCreateRequest) -> dict:
    name = req.name.strip()
    if not name:
        raise HTTPException(422, "name must not be blank")
    token = R.new_runner_token()
    try:
        runner = await RunnerRepo(_p()).create(name, R.hash_token(token))
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, f"A runner named '{name}' already exists.")
    return {"runner": await _runner_view(runner), "token": token}


@app.get("/runners")
async def list_runners() -> dict:
    active = await RunnerRepo(_p()).active_job_counts()
    now = _now()
    return {"runners": [_runner_json(r, active, now) for r in await RunnerRepo(_p()).list()]}


@app.patch("/runners/{runner_id}")
async def patch_runner(runner_id: str, req: RunnerPatchRequest) -> dict:
    runner = await RunnerRepo(_p()).update(runner_id, enabled=req.enabled)
    if runner is None:
        raise HTTPException(404, "runner not found")
    if not req.enabled:     # an agent host's agents cannot be reached any more (DESIGN-0.4 5.9)
        await agent_hosts.AgentHostRepo(_p()).set_runner_agents_offline(
            runner_id, agent_hosts.DISABLED_ERROR)
    return await _runner_view(runner)


@app.delete("/runners/{runner_id}", status_code=204)
async def delete_runner(runner_id: str) -> Response:
    if not await RunnerRepo(_p()).delete(runner_id):
        raise HTTPException(404, "runner not found")
    return Response(status_code=204)


@app.get("/remote-jobs")
async def list_remote_jobs(swarm_id: Optional[str] = None) -> dict:
    """Remote jobs for the dashboard, long prompt bodies clipped; each carries the runner's
    and the task's name."""
    jobs = await RemoteJobRepo(_p()).list(swarm_id)
    runner_names = {r.id: r.name for r in await RunnerRepo(_p()).list()}
    task_ids = list({j.task_id for j in jobs})
    rows = await _p().fetch("SELECT id, name FROM tasks WHERE id = ANY($1::text[])", task_ids)
    task_names = {r["id"]: r["name"] for r in rows}
    out = []
    for j in jobs:
        d = R.clip_for_listing(_j(j))
        d["runner_name"] = runner_names.get(j.runner_id) if j.runner_id else None
        d["task_name"] = task_names.get(j.task_id)
        out.append(d)
    return {"jobs": out}


# -- agent-facing routers (docs/DESIGN-0.4.md section 6) -----------------------------------------
# The runner protocol (/runner/*, runner tokens) and the DAASH MCP server (/mcp, job and
# connected-agent tokens) are shared with the agent-facing app (app.agent_api, port 8001).

_state = ModuleState(__name__)
app.include_router(runner_api.build_router(_state))
app.include_router(mcp_server.build_router(_state))
# agent hosts (docs/DESIGN-0.4.md 5.9): connect codes (admin) and enroll/zipapp/disconnect (/runner/*)
app.include_router(agent_hosts.build_admin_router(_state))
app.include_router(agent_hosts.build_agent_router(_state))
# Connected agents (docs/DESIGN-0.4.md section 5): admin only, never on the agent-facing port.
app.include_router(connected_api.build_router(_state))
