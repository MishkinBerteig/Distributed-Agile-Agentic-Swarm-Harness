"""0.5 self-organizing teams end to end (docs/DESIGN-0.5.md section 7), against the real
containers. The evidence-driven rework needs routing outcomes (>= 5 Done/Failed tasks with a
recorded harness) that no REST endpoint can produce, so it seeds them straight into the
coordinator's database (the e2e image already carries asyncpg)."""
from __future__ import annotations

import json
import os

import asyncpg
import pytest

from tests.e2e.helpers import poll

DB_URL = os.environ.get("E2E_DATABASE_URL", "postgresql://daash:daash@db:5432/daash")

TWO_HARNESS = {"allowed_harnesses": ["daash", "codex"], "delivery_agents_per_team": 2,
               "delivery_harnesses": [{"harness": "daash", "model": ""},
                                      {"harness": "codex", "model": ""}],
               # no runner has the codex CLI in this project: the remote job falls back to the
               # built-in harness after 1 minute (the default 10 would outlast the test)
               "remote_fallback_minutes": 1}


@pytest.fixture
async def db():
    """A pool to the e2e coordinator's database (the runner's outcomes are not REST-writable)."""
    pool = await asyncpg.create_pool(DB_URL)
    yield pool
    await pool.close()


async def _seed_outcomes(pool, swarm_id: str, team_id: str, harness: str, outcomes: list) -> None:
    """Done/Failed tasks attributed to `harness` so the routing evidence sees a real success
    rate for it (docs/DESIGN-0.5.md section 5). Unassigned: they are pure statistics."""
    for i, ok in enumerate(outcomes):
        await pool.execute(
            "INSERT INTO tasks (id, swarm_id, team_id, name, artifact, status, complexity, "
            "attempts, deliverable, embedding_text) "
            "VALUES ($6::text, $1::text, $2::text, $7::text, $8::text, $3::text, 'simple', 1, "
            "$4::jsonb, $5::text)",
            swarm_id, team_id, "Done" if ok else "Failed",
            json.dumps({"summary": "seed", "files": [], "model": "fast", "harness": harness}),
            "seed evidence",
            f"seed-{harness}-{i}", f"Seeded {harness} {i}", f"seeded-{harness}-{i}.md")


def test_leave_note_reaches_the_next_work_prompt_and_the_teammates_block(api, fake):
    """docs/DESIGN-0.5.md section 4.2/4.3: a two-agent team's work prompts carry the teammates
    block; an agent's leave_note lands in its own next prompt and in the roster its teammates
    see (both read back from the recorded prompts)."""
    fake.configure(tasks_per_plan=3, work_leave_note="tests run headless", record_prompts=True)
    sid = api.create_swarm(config={"delivery_agents_per_team": 2})["id"]
    api.transition(sid, "start")
    api.wait_verification(sid, timeout=150)

    works = [c for c in fake.calls() if c["job"] == "work" and c.get("user")]
    assert works
    # every work prompt shows the team, with both delivery agents and their record
    assert all("Your teammates:" in c["user"] for c in works)
    assert all("Delivery-1" in c["user"] and "Delivery-2" in c["user"] for c in works)
    # the note is in some agent's own prompt ...
    assert any('Your note to them: "tests run headless"' in c["user"] for c in works)
    # ... and in the roster its teammates are shown
    assert any('note: "tests run headless"' in c["user"] for c in works)


async def test_rework_leaves_a_failing_harness_for_a_different_one(api, fake, db):
    """docs/DESIGN-0.5.md section 3.1: with >= 5 recorded outcomes and a success rate below
    50%, rework of a task goes to an idle agent of a different harness. The evidence is seeded
    (a codex agent's harness is failing, the built-in one healthy); the judges block the first
    attempt, so the rework must leave the failing harness for the healthy one, and an event
    says why."""
    fake.configure(tasks_per_plan=1, plan_rounds=1, review_fail_attempts=1)
    sid = api.create_swarm(config=TWO_HARNESS)["id"]
    api.transition(sid, "start")
    # the Swarm Coordinator forms the team a moment after start
    poll(lambda: next(iter(api.swarm(sid)["teams"]), None), timeout=90, desc="the team")
    (team,) = api.swarm(sid)["teams"]
    # the evidence: whichever agent commits the single planned task, its harness is failing
    # and the other harness is healthy
    poll(lambda: next(iter(api.tasks(sid, status="In-Progress")), None), timeout=90,
         desc="the first commit")
    (task,) = api.tasks(sid)
    task_id = task["id"]
    assert task["assigned_agent_id"]
    agents = {a["id"]: a for a in api.get(f"/swarms/{sid}/board")["teams"][0]["agents"]
              if a["role"] == "mission_delivery"}
    current = agents[task["assigned_agent_id"]]
    other = next(a for a in agents.values() if a["id"] != current["id"])
    assert current["harness"] != other["harness"]
    await _seed_outcomes(db, sid, team["id"], current["harness"],
                         [True] + [False] * 4)          # 1/5 Done -> rate 0.2
    await _seed_outcomes(db, sid, team["id"], other["harness"], [True, True])  # 2/2

    api.wait_verification(sid, timeout=150)
    (task,) = [t for t in api.tasks(sid) if t["id"] == task_id]   # not the seeded evidence
    assert task["status"] == "Done" and task["attempts"] == 2
    assert task["assigned_agent_id"] == other["id"]          # the rework left the failing one
    infos = [e for e in api.events(sid) if e["kind"] == "info"]
    reassign = [e for e in infos if "has been failing tasks" in e["detail"]]
    assert reassign, "no reassignment event: " + str([e["detail"] for e in infos])
    assert current["harness"] in reassign[0]["detail"] and "success rate below 50%" in \
        reassign[0]["detail"]
