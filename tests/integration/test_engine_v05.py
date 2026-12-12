"""0.5 self-organizing teams (docs/DESIGN-0.5.md) against the real engine and database:
least-loaded commits, rework handed to a different agent on harness evidence, standing
notes in the roster and the next work prompt.

Most swarms here run both delivery agents on the built-in "daash" harness so the engine
plans, commits and works end to end with no runner; the evidence keys on the harness
*identity*, not on whether it is native. The rework test needs two different harnesses, so
it uses a "codex" row and ages its queued runner job (the test_engine_remote pattern) for
an instant fallback to the built-in harness."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from app.models import HarnessSpec
from app.repo import NoteRepo
from tests.integration.helpers import swarm_config

VISION = "Write a short guide to compost."


async def start_two_swarm(h):
    """A started swarm whose team has two built-in-harness delivery agents."""
    await h.create_swarm(VISION, config=swarm_config(delivery_agents=2))
    await h.transition("start")


@asynccontextmanager
async def instant_fallback(h):
    """No runner exists in these tests: age every queued runner job the moment it appears, so
    the (valid) 1-minute fallback fires on the next poll instead of after 10 minutes."""
    h.engine.jobs.remote_poll_seconds = 0.02
    stop = asyncio.Event()

    async def age() -> None:
        while not stop.is_set():
            await h.pool.execute("UPDATE remote_jobs SET created_at = "
                                 "now() - interval '5 minutes' WHERE status = 'queued'")
            await asyncio.sleep(0.02)

    t = asyncio.create_task(age())
    try:
        yield
    finally:
        stop.set()
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)


async def _committed(h, n):
    by = await h.by_status()
    return len(by.get("In-Progress", [])) + len(by.get("Done", [])) >= n


async def _has_tasks(h):
    return bool(await h.task_list())


async def _has_status(h, status):
    return bool((await h.by_status()).get(status))


async def _is_assigned(h, task_id):
    t = await h.tasks.get(task_id)
    return t is not None and t.assigned_agent_id is not None and t.status == "In-Progress"


async def _real_tasks(h):
    return [t for t in await h.task_list() if not t.name.startswith("Seeded")]


async def _all_real_done(h):
    real = await _real_tasks(h)
    return bool(real) and all(t.status == "Done" for t in real)


async def test_commit_gives_each_agent_its_own_task(h, fake):
    """Two idle delivery agents, two planned tasks: the two commits go to different agents
    (load first), and every work prompt carries the teammates block."""
    fake.configure({"tasks_per_plan": 2, "record_prompts": True})
    await start_two_swarm(h)
    await h.run_until(lambda: _committed(h, 2), label="two tasks committed")
    in_progress = (await h.by_status()).get("In-Progress", [])
    owners = [t.assigned_agent_id for t in in_progress]
    assert len(owners) == len(set(owners))            # nobody is loaded twice
    # work runs on a later tick; then every prompt carries the teammates block
    await h.run_until(lambda: bool(fake.calls_for("work")), label="the first work call")
    works = fake.calls_for("work")
    assert all("Your teammates:" in c["user"] for c in works)


async def test_commit_prefers_the_unloaded_agent_when_one_is_busy(h, fake):
    """One agent holds an In-Progress task while another is idle: the Ready task goes to the
    idle one (load beats rotation, docs/DESIGN-0.5.md section 3)."""
    fake.configure({"tasks_per_plan": 1, "plan_rounds": 3})
    await start_two_swarm(h)
    # let the coordinator bootstrap, define the team and plan the first task
    await h.run_until(lambda: _has_tasks(h), label="the first plan")
    team = (await h.team_list())[0]
    await h.run_until(lambda: _has_status(h, "In-Progress"), label="first commit")
    busy = next(t for t in await h.task_list() if t.status == "In-Progress")
    assert busy.assigned_agent_id
    second = await h.add_task(team, "Second job")
    await h.run_until(lambda: _is_assigned(h, second.id), label="second commit")
    second = await h.tasks.get(second.id)
    assert second.assigned_agent_id != busy.assigned_agent_id


async def _seed_outcomes(h, harness: str, outcomes: list) -> None:
    """Done/Failed tasks attributed to `harness` (for the routing evidence), created directly.
    Unassigned, so they add harness statistics without touching any agent's record."""
    from app.models import TaskCreate
    team = (await h.team_list())[0]
    swarm = await h.swarm()
    for i, ok in enumerate(outcomes):
        art = f"seeded-{harness}-{i}.md"
        t = await h.tasks.create(
            swarm.id,
            TaskCreate(team_id=team.id, name=f"Seeded {harness} {i}", artifact=art,
                       acceptance_criteria=[{"text": "exists", "check_kind": "file_exists",
                                             "check_path": art}]),
            created_by="user")
        await h.tasks.update(t.id, status="Done" if ok else "Failed", attempts=1,
                             complexity="simple",
                             deliverable={"summary": "seed", "files": [], "model": "fast",
                                          "harness": harness})


async def test_rework_leaves_a_failing_harness_for_a_different_one(h, fake):
    """docs/DESIGN-0.5.md section 3.1: with >= 5 recorded outcomes and a success rate below
    50%, rework of a task goes to an idle agent of a different harness instead of retrying
    on the failing one.

    One task is planned at a time; whichever agent commits it first owns it. The evidence
    says its harness has 1 Done + 4 Failed (rate 0.2) while the other harness has 2 Done
    (rate 1.0); the judges block the first attempt, so the rework must leave the failing
    harness for an idle agent of a different one."""
    fake.configure({"tasks_per_plan": 1, "plan_rounds": 3, "review_fail_attempts": 1})
    cfg = swarm_config(delivery_agents=2)
    cfg.allowed_harnesses = ["daash", "codex"]
    cfg.delivery_harnesses = [HarnessSpec(harness="daash", model=""),
                              HarnessSpec(harness="codex", model="")]
    cfg.remote_fallback_minutes = 1
    await h.create_swarm(VISION, config=cfg)
    await h.transition("start")
    async with instant_fallback(h):
        await h.run_until(lambda: _committed(h, 1), label="the first commit")
        (first,) = await h.task_list()
        assert first.assigned_agent_id
        d1 = next(a for a in await h.agent_list() if a.name == "Delivery-1")
        d2 = next(a for a in await h.agent_list() if a.name == "Delivery-2")
        current = d1 if first.assigned_agent_id == d1.id else d2
        other = d2 if current is d1 else d1
        assert current.harness != other.harness
        # the evidence: the current agent's harness fails, the other one is healthy
        await _seed_outcomes(h, current.harness, [True] + [False] * 4)
        await _seed_outcomes(h, other.harness, [True, True])
        await h.run_until(lambda: _all_real_done(h), label="the task Done")
    (task,) = await _real_tasks(h)
    assert task.status == "Done" and task.attempts == 2
    # the reassignment event names the failing harness and the new owner
    infos = [e for e in await h.event_list("info") if "has been failing tasks" in e.detail]
    assert infos, "no reassignment event: " + str(
        [e.detail for e in await h.event_list("info")])
    assert current.harness in infos[0].detail and "success rate below 50%" in infos[0].detail
    # the rework ran on the healthy harness
    assert task.assigned_agent_id == other.id


async def test_standing_note_reaches_the_next_work_prompt_and_the_roster(h, fake):
    """docs/DESIGN-0.5.md section 4.2: an agent's leave_note shows up in its own next work
    prompt ("Your note to them") and next to it in the roster the teammates see."""
    fake.configure({"tasks_per_plan": 3, "work_leave_note": "tests run headless",
                    "record_prompts": True})
    await start_two_swarm(h)
    await h.run_until(lambda: _all_real_done(h), label="all tasks Done")
    notes = await NoteRepo(h.pool).list_for_swarm(h.swarm_id)
    assert notes and all(n.note == "tests run headless" for n in notes)
    works = [c for c in fake.calls_for("work") if c.get("user")]
    assert works
    # the note is in some agent's own prompt
    assert any('Your note to them: "tests run headless"' in c["user"] for c in works)
    # and in the roster its teammates are shown
    assert any('note: "tests run headless"' in c["user"] for c in works)


async def test_no_teammates_block_for_a_solo_team_without_notes(h, fake):
    """A one-agent team with no notes gets no teammates section (the 0.4 prompt shape)."""
    fake.configure({"tasks_per_plan": 1, "record_prompts": True})
    await h.create_swarm(VISION, config=swarm_config(delivery_agents=1))
    await h.transition("start")
    await h.run_to_state("VERIFICATION")
    works = fake.calls_for("work")
    assert works and all("Your teammates:" not in c["user"] for c in works)
