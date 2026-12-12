# DAASH 0.5 "Self-organizing teams" — Design Contract

PLAN.md "After 0.4" item 1: *"Self-organizing teams: routing becomes dynamic, with team members aware of
each other (0.4 adds messaging and the roster tool, and hands a connected agent's failed task to another
member instead of escalating a model)."*

0.4 left the machinery in place but not the behaviour: `team_roster`, `send_message`/`read_messages` and the
swarm roster already exist, but work assignment is still static (least-recently-active rotation over a fixed
Delivery-1..n list) and routing only ever climbs a fixed model ladder. 0.5 makes routing dynamic (which agent,
which model — chosen from observed evidence) and makes agents aware of each other (the roster carries live
strengths, load and results; a member's failure is routed around).

Same binding contract style as DESIGN-0.1: `app/models.py` is the shared domain contract; pure logic lives in
`app/policy.py` / `app/routing.py` and is unit-tested; everything runs in Docker (AGENTS.md); README.md and
PLAN.md are updated in the same commit.

## 1. What changes from 0.4.1

| Area | 0.4.1 behaviour | 0.5 behaviour |
|---|---|---|
| Work assignment (`policy.idle_delivery_agents`) | rotation only: never-active first, then least recently active, then name | capability first (already true), then **load** (fewest In-Progress/Review), then learned per-harness success, then least recently active, then name. Deterministic, pure |
| Model choice (`routing.choose_model`) | stats keyed `(model, complexity)`, no harness awareness | stats keyed `(harness, model, complexity)`; an agent's *own* harness is part of the evidence |
| Awareness of each other | `team_roster` shows role/type/capabilities/state | roster adds per-agent **load**, **results** (Done/Failed/rework counts from the swarm), and a one-line **note** the agent left for teammates; connected agents additionally show the task kinds they did well |
| Peer notes | — | new engine tool `leave_note(text)`: the agent's way to tell teammates what it learned about the work ("the tests need a display", "Fitz is slow but thorough"). Stored per agent; last note wins; included in `team_roster` and the agent's own next prompt |
| Escalation on failure | rework reassigns only when the agent *lacks a capability*; connected-agent failure hands over (`policy.handover_target`) | every rework/Failed attempt reconsiders the agent: the pure scorer in §3 picks a different team member when the evidence says the current one is not succeeding (its harness row is failing, or it failed this very task), falling back to the existing rotation. Model escalation stays for native agents; handover stays for connected agents; both now trigger off the *evidence*, not just missing capabilities |
| Swarms with one capable agent | degraded take (`can_take`) | unchanged |

Not in scope (deferred): cross-team work stealing (still Proposal → vote → materialize), dynamic *team*
membership, changing `delivery_harnesses` rows mid-swarm, SSE (PLAN item 5).

## 2. Evidence: the per-agent outcome record

Everything below is derived at runtime from data that already exists (`tasks.assigned_agent_id`, `tasks.status`,
`tasks.attempts`, `agent_calls`, `verdicts`). No new tables for evidence.

```python
# app/routing.py (pure)
@dataclass
class AgentEvidence:
    agent_id: str
    harness: str
    done: int            # tasks this agent committed that reached Done
    failed: int          # tasks this agent committed that reached Failed
    reworks: int         # tasks where the final attempt was not its first (attempts > 1)
    current_task: Optional[str]   # the task id it holds In-Progress/Review, else None
    busy: bool           # holds In-Progress or Review work
    last_active_at: Optional[datetime]

def routing_stats_v2(outcomes: Iterable[tuple[str, str, Optional[str], bool]]
                     ) -> dict[tuple[str, str, str], tuple[int, int]]:
    """(harness, model, complexity) -> (successes, total). Replaces routing_stats (kept as a shim
    for one release of tests, then removed)."""
```

`swarm_evidence(agents, tasks) -> list[AgentEvidence]` builds the list from a snapshot. The engine snapshot
already loads agents and tasks, so this is free.

## 3. Dynamic assignment (pure; `app/policy.py`)

`idle_delivery_agents` becomes:

```python
def idle_delivery_agents(team_agents, team_tasks, evidence: Optional[dict[str, AgentEvidence]] = None
                         ) -> list[Agent]:
    """Idle delivery agents, best-fit first.
    Order: (1) not busy with another task [already filtered],
           (2) load: fewest In-Progress/Review tasks anywhere on the team (from evidence),
           (3) learned weakness on the harness row: agents whose harness has a recorded success
               rate < MIN_SUCCESS_RATE (>= MIN_STATS_SAMPLES) sort after those without,
           (4) least recently active, never-active first,
           (5) name."""
```

The `evidence` argument is optional: `None` keeps the exact 0.4.1 ordering, so existing unit tests of the
rotation stay valid and the behaviour change is opt-in per call site (the engine passes it; nothing else
does). `dor_check`, `idle_agents_for`, `can_take`, `pool_for_agent` keep their signatures and semantics —
they only see the new order.

`commit_task` (jobs.py) and the e2e-visible behaviour are unchanged apart from picking the head of the new
order. `handover_target` gains the same evidence ordering (it already excludes the current agent and
same-connected-agent rows).

### 3.1 Rework reassignment (jobs.py `_reassign_if_incapable` → `_reassign_on_evidence`)

Today: on rework, reassign only when the assigned agent lacks a required capability. 0.5:

```python
def rework_target(current: Agent, task: Task, team_agents, team_tasks,
                  evidence: dict[str, AgentEvidence]) -> Optional[Agent]:
    """A different team member to retry this task, or None to keep the current one.
    Returns an agent when ALL of:
      - it is idle and not busy (idle_delivery_agents order, excluding current and
        same-connected-agent rows), and
      - it has every capability the task needs (or the task has no capable agent, impossible here), and
      - evidence says switching is warranted: the current agent's harness row success rate is
        below MIN_SUCCESS_RATE with >= MIN_STATS_SAMPLES samples, OR the current agent failed
        this very task on a previous attempt (it is the assigned agent of a prior Failed
        attempt — tracked via task_events, or simply: attempts >= 2 and the last verdict
        came from the current agent's review... keep it simple: harness-row evidence only
        in 0.5; the per-task memory already lives in the prompt via judge feedback).
    """
```

Decision: **harness-row evidence only** for 0.5. Per-task "this agent failed this task" is already visible
to the agent itself through judge feedback in the rework prompt, and the model ladder handles per-task
difficulty. Capability-based reassignment (0.4.1) is kept and composes: a lacking agent is replaced
whenever a capable one exists, regardless of stats.

The reassignment writes the same event as today ("… was reassigned to … for the rework"), with the reason
("its harness has been failing" vs "it lacks …").

## 4. Awareness in prompts and tools

### 4.1 `team_roster` (agent_tools.py)

Each line gains load and results:

```
- Jane (connected OpenClaw, model: its own) — Mission Delivery; can edit_files, web_research;
  idle; 1 task in flight; record: 3 Done, 1 Failed, 0 rework; note: "prefers small tasks"
```

`roster_text` takes the evidence list and a `notes` mapping. Connected-agent lines additionally keep the
existing "who that row really is" label.

### 4.2 `leave_note` tool (agent_tools.py, mcp_server.py + agent_tools.py shared)

```
Tool("leave_note", "Leave a short note (at most 1000 characters) for your teammates: what they
should know about the work, the tooling or your part of it. Visible in team_roster and in your own
next prompts.")
```

Storage: new table.

```sql
-- migration <id>_agent_notes
CREATE TABLE agent_notes (
    agent_id text PRIMARY KEY REFERENCES agents(id) ON DELETE CASCADE,
    swarm_id text NOT NULL REFERENCES swarms(id) ON DELETE CASCADE,
    note text NOT NULL CHECK (char_length(note) <= 1000),
    updated_at timestamptz NOT NULL DEFAULT now()
);
```

One note per agent (last wins); a note is the agent's standing contribution, not a message — no inbox, no
read state. Notes appear in the activity feed? No — keep the feed for real events; the note change is not an
event.

### 4.3 Work prompts (prompts.py)

The work-job user message gains, after the task block:

```
## Your teammates
<roster_text output>            (the same lines team_roster would return)
Your last note: "<note>"        (only if the agent has one)
```

Judges, the coordinator and planning jobs do not get teammate notes (they see the swarm, not the team's
social state). Message flow is unchanged: `send_message` is still the channel for direct talk.

### 4.4 Help (help.py / DAASHboard)

The live-rendered prompt guide (`#/help`) automatically shows the new "Your teammates" block because it
renders from `prompts.py`. Add a short paragraph to the team section explaining notes and the load-aware
rotation.

## 5. Routing v2 (`app/routing.py`)

`choose_model` signature is unchanged. Internally, delivery model choice now consults
`routing_stats_v2` keyed `(harness, model, complexity)`:

- The learned bump (§6.6 of DESIGN-0.1) applies when the agent's harness + candidate model + complexity has
  >= 5 samples and < 50% success — same numbers, harness-aware key.
- Rework outcomes are recorded by the engine into a small table so stats survive restarts and are not
  re-derived from full snapshots every tick:

```sql
-- migration <id>_routing_outcomes
CREATE TABLE routing_outcomes (
    id bigserial PRIMARY KEY,
    swarm_id text NOT NULL REFERENCES swarms(id) ON DELETE CASCADE,
    harness text NOT NULL,
    model text NOT NULL,
    complexity text,
    success boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_routing_outcomes_swarm ON routing_outcomes (swarm_id, created_at);
```

  REVIEW_TASK already records the routing outcome on Done (0.1 §7.2); it now records on Failed too, and the
  row carries the harness. `choose_model` stats come from a repository read (`repo.py routing_outcome_stats`),
  replacing the snapshot-derived `routing_stats(tasks, verdict_models)` call in jobs.py. (0.4.1 does not
  derive per-tick stats today; verify at implementation time and keep whichever path is cheaper — the table
  is the contract either way.)

## 6. Engine and API surface

- `SwarmSnapshot` gains `evidence: list[AgentEvidence]` (computed in `repo.load_snapshot` or by the engine
  executor before `decide`; pure derivation either way).
- `decide()` is unchanged structurally; commit still picks the head of the idle order.
- No new REST endpoints, except: `GET /swarms/{id}/agents/{agent_id}/note` is unnecessary — the note rides
  along in the existing agent payloads if cheap, otherwise is only visible via the roster tool and DAASHboard
  Agents page. **DAASHboard**: the Agents & models page shows each delivery agent's note and record (Done /
  Failed / rework) — one column each in the roster card, no new page.
- `agent_api`/`mcp_server` expose `leave_note` with the same per-job/per-agent tokens as the other tools.

## 7. Tests

- **unit** (the bulk): evidence building; the new `idle_delivery_agents` order (load, learned weakness,
  rotation fallback, `evidence=None` compatibility); `rework_target` (capability + evidence paths, connected
  exclusion); `routing_stats_v2`; `choose_model` harness-aware bump; `leave_note` tool surface (argument
  validation, 1000-char cap); `roster_text` with load/record/note.
- **integration**: migration up/down; note write/read through the repo; routing_outcomes recorded on Done and
  Failed; commit picks the least-loaded capable agent with a fake-LLM swarm.
- **e2e**: extend the mixed-swarm scenario — two delivery agents with different harnesses, force one to
  fail a task (fake LLM scenario), assert the rework goes to the other agent and an event says why; assert
  `leave_note` output appears in the other agent's next prompt (call recording).
- Live (manual, per milestone habit): a two-team swarm on the dev stack where one delivery agent leaves a
  note and the rework lands elsewhere; evidence in `agents-workspace/v0.5-live/`.

## 8. Docs to update in the same commits

- README.md: limitations ("native agents can only edit…" etc. — routing paragraph), and the Agents & models
  description.
- PLAN.md: move backlog item 1 into the milestone section as done; new "Completed increments" entry.
- docs/AGENT-HOSTS.md only if connected-agent behaviour changes (it does not, beyond ordering).