# Implementation Plan: Distributed Agile Agentic Swarm Harness (DAASH)

## 1. System Overview
DAASH is a containerized harness for running a swarm of AI-agent teams toward a long-running Vision.
Alignment comes from a deterministic prompt hierarchy (Vision → Values & Principles → Mission → Definitions of
Done/Ready → Role). Commitment and completion are gated by a deterministic Definition of Ready and a two-level
Definition of Done judged by Mission Judgement and Quality Judgement agents. Progress is visible in a single
human-readable task database with p90 cycle time, error rates and team failure rates.

### Core Constraints
- **Containerization**: Docker (and Podman-compatible compose).
- **Persistence**: Full system state survives container shutdown/restart (PostgreSQL is the source of record).
- **Scale**: High token volume (10M+ context, 100M+ thinking tokens) — budgets and limits are first-class.
- **Visibility**: Human-readable task database, event log and metrics (DAASHboard).

## 2. Technology Stack
- **Python 3.11**: FastAPI coordinator API + async engine; Pydantic models; asyncpg.
- **PostgreSQL 17 + pgvector**: all durable state; hand-written Alembic migrations.
- **Redis**: Decision Bus (ephemeral signals, quorum voting).
- **LLMs**: any OpenAI-compatible endpoint. Default is the m3u512gb private gateway (aliases `instant`, `fast`,
  `great`, `amazing`; reasoning models with tool calling), reached at `m3u512gb.tail391a32.ts.net:12345`
  because `m3u512gb.local` (mDNS) does not resolve inside containers. Key lives in the gitignored `.env`.
- **Harness**: native `daash` harness (OpenAI-compatible tool-calling loop in `app/llm.py`). External CLI harnesses
  (OpenClaude, Claude Code, Codex…) via the pull-based runner (`daash_runner/`) are deferred to after 0.1.
- **DAASHboard**: Vite + React.

## 3. Architecture
The binding design for the 0.1 prototype is **docs/DESIGN-0.1.md** (modules, schema, domain rules, engine
algorithm, API, dashboard, testing policy). Summary:
- `coordinator` (FastAPI :8000) — REST API, runs migrations.
- `engine` (`python -m app.engine`) — ticks every 3s: loads a snapshot of the live swarm, a pure `decide()` picks
  actions, an executor runs them (LLM jobs bounded by `max_simultaneous_agents`).
- Agents per team: Mission Judgement, Quality Judgement, N × Mission Delivery; one Swarm Coordinator per swarm.
- Artifacts are files in `/workspaces/<swarm_id>/` (named volume), checked by deterministic acceptance criteria.

## 4. Execution Model (XP)
Small slices, continuous integration, everything built and run in Docker
(`docker compose up --build -d`; unit tests `docker compose --profile test run --rm --build test`).

**Testing policy until the 0.1 prototype is accepted:** only fast, isolated unit tests (pure logic, parsers,
sandboxed tools, mocked HTTP) in `tests/unit/`. The earlier DB/Redis tests live in `tests/integration/`
(not run by default). E2E, resilience, security and performance testing resume after 0.1.

## 5. Backlog

### Completed (pre-0.1 slices)
Slices 1–5.0: durable task state, first DAASHboard, Decision Bus with atomic quorum voting, harness adapter
interface, Vision/Mission prompt composition, LLM-generated team DoR/DoD. Slice 5.1 (host runner + OpenClaude
sessions) was built but never ran end to end; it is superseded by the native harness for 0.1.

### Milestone 0.1 — Prototype (ready for user testing)
Corrects earlier misreadings of the README (see DESIGN-0.1 §1): agentic (not embedding-based) Mission Judgement,
deterministic DoR gate and thresholded two-level DoD, Swarm Coordinator + swarm configuration + global Values &
Principles, multi-criterion green/red tasks, cycle-time/error/failure metrics, team spin-out by majority vote,
learning mechanisms, budgets.
- [x] Data layer: new schema migration, repositories, snapshot loader (verified against real PostgreSQL)
- [x] Domain logic: lifecycle/task transitions, DoR gate, DoD evaluation, voting, limits, routing, metrics, checks
- [x] Native harness: LLM client + tool loop, sandboxed workspace tools, prompts + parsers (verified on the gateway)
- [x] Engine: pure `decide()` + executor jobs (bootstrap, standards, plan, prioritize, commit, work, review, assess,
      vote/expire proposals, materialize team, fail team, complete swarm, retrospective), cooldowns, model escalation
- [x] API per DESIGN-0.1 §9; compose `engine` service + workspace volume
- [x] DAASHboard rewrite per DESIGN-0.1 §10
- [x] Hardening pass (dead-dependency stalls, user overrides vs running jobs, reopen semantics, duplicate proposals)
- [x] Live runs against the m3u512gb gateway: a seeded one-team swarm driven to VERIFICATION + retrospective; a
      coordinator-bootstrapped two-team swarm ("Backyard Birds") run through the API/dashboard, including a mid-run
      engine rebuild/restart and a user-added task

### Milestone 0.2 — Test harness + throughput (done; tagged `v0.2`)
Design: docs/DESIGN-0.2.md. (`v0.1` is tagged at f1e5526.)
- [x] Scripted fake LLM (in-process and as a container) with scenarios and call recording
- [x] Integration tier: real PostgreSQL/Redis, API in-process, engine in-process driven to VERIFICATION
- [x] E2E tier: real containers + fake-LLM container, incl. engine restart mid-run, pause stops spending
- [x] Batch approval (Ready buffer = delivery agents), judges run concurrently, per-model LLM concurrency
- [x] Leaving ACTIVE cancels running jobs; verification closes open tasks
- Verified: unit 384 passed (~1 s); integration 99 passed (~45 s); e2e 8 passed (~2 min). Live on the gateway, a
  2-delivery-agent swarm had two tasks approved in one call and both agents committing in the same second; 4/4
  tasks Done on the first attempt, p90 cycle time 4.7 min (v0.1 runs: 11–13 min).
- [x] B.6 deferral (after the tag): Mission Judgement can approve nothing when a task needs another team's work;
  the task stays Pending and the engine re-asks when more work is Done (no rejection churn, no hot loop).
  Deferral is offered only while other work is in flight, so it cannot wait forever. unit 398, integration 103,
  e2e 8. Live: the First Garden re-run finished 9/9 tasks Done on the first attempt, 3 teams accomplished,
  0 failed, 55 min, 516k tokens.

- [x] Post-run fixes: tasks rejected before anyone started them no longer use the team's task budget (bounded by
  the same limit as a runaway guard); Quality Judgement's Definition of Ready may not forbid a file from
  existing (it blocked the team's own refinement tasks).

### Milestone 0.3 — Distributed, heterogeneous harnesses (done; tagged `v0.3` with a GitHub release, 2026-11-11)
Design: docs/DESIGN-0.3.md. Runner guide: docs/RUNNER.md.
- [x] Pull-based runner `daash_runner/` (stdlib only; any device): hello, long-poll lease, heartbeat, workspace
  sync, result upload; adapters for **OpenClaude**, **Claude Code**, **Codex** (all verified on the local gateway,
  with private config dirs so the user's own accounts are never used) and a scripted `fake`
- [x] Runner container (`Dockerfile.runner`, compose profile `runner`): agent CLIs execute code inside it, not on the host
- [x] Coordinator: `runners` + `remote_jobs`, runner tokens, optional admin token (`DAASH_API_TOKEN`), bootstrap
  runner, `/runner/*` protocol; delivery agents cycle through `delivery_harnesses`; remote work re-attaches after
  an engine restart, requeues on lease expiry, falls back to native after `remote_fallback_minutes`
- [x] DAASHboard: sign-in when auth is on, Runners panel (add/disable/delete, token shown once), delivery-harness
  mix in the create form, harness badges, remote jobs list
- [x] Vision review (§10): the Swarm Coordinator checks the vision-level DoD before verification and reopens teams
  with a focus when there are gaps (max 3 reviews)
- [x] Fixes found in the live runs: deferral of not-yet-startable tasks (and only while other work can finish;
  never over a task's own wording; reason shown); rejected-before-start tasks don't use the task budget; DoR rules
  apply per task and may not forbid existing files; binary build junk never becomes a deliverable
- [x] Agent capabilities (§11, user request): `edit_files` / `run_code` / `web_research` per harness (native:
  edit only; OpenClaude/Claude Code/Codex: edit + run code); tasks carry `needs`; capability-aware commit,
  rework reassignment and runner leasing; agents and judges are told what the delivering agent can do
- [x] Work rotates across a team's delivery agents (least recently active first); prioritize tolerates a
  mistyped task id; the mission assessment sees every workspace file
- [x] Runner scenarios in e2e (runner containers + fake CLI): mixed swarm, runner death, auth, pause
- [x] Command checks (§12): `command` acceptance criteria (e.g. `python3 -m unittest`) run by the runner after
  the agent finishes; exit 0 = green, with the real output shown to the judges as DAASH-produced evidence
- [x] Work prompts keep each agent inside its own task (external agents had been writing other tasks' files)
- [x] Prompt review with the user (2026-11-09): wording fixes (command criteria shown without `path=None`; judges
  told exactly what the author could not do; no-rubric reviews ask for an empty `criteria`; `delete_file` listed);
  a planned check that cannot run goes back to the planner once with the reason, then becomes a judged criterion
  with an event saying so
- [x] DAASHboard online help: "How DAASH prompts its agents", the Help page inside DAASHboard (`#/help`,
  sections linkable as `#/help/<id>`). The coordinator renders it from `app/prompts.py` with sample data so it
  cannot drift (`app/help.py`, `GET /help/prompts`, signed in like the rest of the API); DAASHboard styles it
  (`dashboard/src/help.css`). No separate published copy
- [x] DAASHboard navigation (user smoke test, 2026-11-11: "no menu or anything else that allows for
  navigation"): a top-bar menu (a Menu button on narrow screens) with Swarm (carries the live swarm's state),
  Past swarms, Agents & models, Settings and Help, addressed by URL hash (`#/agents`, ...) so Back works
  - Swarm lifecycle diagram in the swarm header: every state and move from `SWARM_ACTIONS`, the current state
    highlighted, the moves open now in the accent colour, automatic moves noted, and a sentence on what to do next
  - Agents & models (`GET /availability`, `api_helpers.availability`): every agent type with its status
    (available / runner offline / runner disabled / no runner / gateway unreachable), where it runs, what it can do,
    its models and how this swarm uses it; models in escalation order with the roles that start on each; warns when
    an allowed agent type cannot run; the Runners panel lives here. "Available now" summary beside Create a swarm
  - Settings: Values & Principles and an editor for the defaults of new swarms (shared with Create a swarm's
    Advanced configuration), now including the models allowed and their escalation order; each editor re-reads the
    config before saving so neither undoes the other
  - The Docker runner no longer offers the test suite's `fake` agent; tables scroll inside their cards on phones
- [x] Tests: unit 580 (~6 s), integration 178, e2e 12
- Live on the local gateway, all agent CLIs in the runner container (logs in `agents-workspace/coordinator/live-run/`):
  - *Tempconv* (OpenClaude): 3/3 tasks Done first attempt, vision review passed, 36 min; its suite (8 tests) passes.
  - *Textkit* (OpenClaude + Claude Code + Codex + native, rotation): 6 utilities/tests/README Done first attempt;
    47 tests pass. Exposed the native agent being asked to run tests (led to capabilities and command checks).
  - *Primes II* (native + Claude Code + Codex, capabilities + command checks + scope rule): 3/3 Done first
    attempt, every task proven by a runner-executed command (`Ran 15 tests ... OK`), each agent touched only its
    own file, vision review passed, ~16 min, p90 5.3 min.

### Milestone 0.4 — DAASH tools for every agent, OpenClaw and Hermes Agent, connected agents (done; tagged `v0.4` with a GitHub release, 2026-11-16)
Design: docs/DESIGN-0.4.md. Started 2026-11-11 at the user's direction: "make sure that OpenClaw and Hermes Agent
can be used in this next version ... it's important to allow DAASH to connect to already-existing agents", with
their OpenClaw agents Jane (`janes-mac-mini`) and Fitz (`m3u512gb`) as the test.
- [x] DAASH MCP server (`/mcp`, streamable HTTP; `app/mcp_server.py`, hand-rolled JSON-RPC, checked with the
  official Python and TypeScript MCP clients). Its tools: memory, subtasks, proposals and votes, team roster,
  messages, and the current task. Runner-launched CLIs get per-job tokens (`djt_`) that die with the job; connected
  agents get a per-agent token (`dca_`). The tool module (`app/agent_tools.py`) is shared with the built-in agent
- [x] Team messages (`send_message` / `read_messages`) for every agent. Unread messages go into the next prompt.
  Messages to `coordinator` reach the Swarm Coordinator's bootstrap and vision review
- [x] Runner: `openclaw` (`openclaw agent exec`, OpenClaw 2026.11.3) and `hermes` (`hermes chat --query-file -`,
  Hermes Agent v0.23.1, a private `HERMES_HOME` per job) run in the runner container on the local gateway. Every
  runner-launched CLI gets the DAASH MCP server for its job. All five CLIs called `remember` over MCP for real
- [x] Connected agents, with automatic discovery and one approval step by the agent's owner (the user's direction,
  2026-11-11). The code is in `app/connectors.py`, `approval.py`, `connected_*.py` and `agent_hosts.py`; the
  owner's guide is docs/AGENT-HOSTS.md.
  - **Direct.** A2A 1.0, through OpenClaw's `a2a` channel or any A2A agent, or Hermes's API server.
    - Discovery probes `DAASH_DISCOVERY_HOSTS`. `scripts/tailnet-hosts.sh` writes that list, because Docker Desktop
      cannot reach LAN addresses but can reach Tailscale names.
    - The approval step is one `openclaw config patch --stdin` command with no restart, or a message the owner
      sends their agent. For Hermes it is `hermes config set ...` plus `hermes gateway restart`.
    - DAASH notices the approval within about 10 s.
    - The agent works on the live workspace through DAASH's MCP file tools, or replies with `<<<FILE>>>` blocks.
  - **Agent hosts,** for agents behind a firewall such as Fitz.
    - The owner runs one command: `curl ... daash-runner.pyz && python3 daash-runner.pyz connect URL CODE`. It
      installs a per-user service and needs no admin rights.
    - The runner finds the machine's OpenClaw agents and Hermes profiles, gives them DAASH's tools, and relays
      work through the agents' own CLIs and models.
    - `disconnect` undoes all of it.
  - Escalation for connected agents hands the task to another team member instead of changing the model.
  - Verified live against throwaway OpenClaw 2026.10.9/2026.11.3 and Hermes v0.23.1 containers:
    - Direct OpenClaw and Hermes agents connected through the generated approval step.
    - A mixed OpenClaw and Hermes swarm finished both tasks on the first attempt, using `remember` and
      `send_message`.
    - A swarm whose only delivery agent ran on an agent host reached Done.
- [x] Agent-facing port (`agent-api`, 8001: `/health`, `/mcp` and `/runner/*` only), so other machines never reach
  the admin API
- [x] DAASHboard, on the Agents & models page:
  - Connected agents: one card per agent, with status explained in plain words, and Test, Enable or Disable,
    Edit, Reset tokens and Remove.
  - Found on your network, with Look again and Add by address.
  - The Connect dialog shows the owner's one step (a command and a message, each with a Copy button). It turns
    into "Connected ✓" by itself.
  - Connect agents on another machine: the install command, then the machine and the agents it found, also by
    itself.

  Elsewhere:
  - Delivery rows can pick a connected agent; its model reads "its own model".
  - Roster badges.
  - Team messages and grouped DAASH tool calls in the activity feed.
  - A second Help topic, "Connecting agents" (`#/help/connect`).
  - Every page fits a 390px phone screen.
- [x] Tests:
  - unit 742;
  - integration 220;
  - e2e 13, including a fake A2A agent that DAASH discovers, connects, approves and uses.
- [x] Live on the dev stack with DAASH's own OpenClaw and Hermes agents (DESIGN-0.4 §9 step 1, 2026-11-13).
  - The "Wordstats" swarm reached VERIFICATION 44 minutes after Start. All 3 tasks are Done, and its command
    check ran the agents' 22 tests on the runner.
  - Hermes called `remember` twice and messaged the team twice with API notes for the other tasks. OpenClaw
    built its tests from those notes and replied.
  - Fixes from the run:
    - A doubly escaped `file_contains` regex (`def f\\(x\\)`) now matches as meant, and planners are asked for
      plain patterns.
    - A model that thinks until max_tokens without answering now steps up a model at once; `fast` did this
      three times on one plan.
    - `send_message` accepts `message=` for `text=`, and a missing `to` means the team.
  - Evidence is in `agents-workspace/v0.4-live-runner/`.
- [x] Live with the user's own agents (2026-11-16):
  - **Jane** (OpenClaw 2026.10.5) was connected directly. The user pasted DAASH's one `openclaw config patch`
    command on janes-mac-mini; there was no restart, and DAASH noticed the approval by itself.
  - **Fitz** (OpenClaw 2026.10.9, model `instant`) was connected through an agent host on m3u512gb. The user
    pasted the one install command there. He reported his own name, and DAASH's tools were added.
  - **The "Tipcalc" swarm** reached VERIFICATION 21 minutes after Start, with no errors and no rework. All 5
    tasks were Done on the first attempt.
    - Its team: the built-in agent, Hermes in the runner, Jane and Fitz.
    - Hermes wrote the module, the README and the final check. Fitz wrote the unit tests, and their command
      check ran on m3u512gb. Jane wrote the plain-language guide on DAASH's files through DAASH's MCP file tools.
    - Hermes messaged the team and the Swarm Coordinator, and saved 3 memories.
    - The built-in agent was on the team but got no task: the work suited the others.
  - Fixes from preparing the steps: the Connect dialog suggested "main" as Jane's name, and an agent host
    would have named an agent with no identity name "main".
  - Evidence is in `agents-workspace/v0.4-live-mixed/`.
- Found during discovery (2026-11-11): Jane and Fitz already talk to each other over A2A. Jane's card is public at
  `http://janes-mac-mini:18789/.well-known/agent-card.json`. On 2026-11-11 Fitz's gateway answered only on
  127.0.0.1. By 2026-11-16 it answered DAASH over Tailscale, with no change by us; the user still chose the
  agent host for Fitz. Hermes Agent runs only in DAASH's runner so far.

### Milestone 0.4.1 — Real embeddings for search (done; tagged `v0.4.1` with a GitHub release, 2026-11-16)
Design: docs/DESIGN-0.4.1.md. On 2026-11-16 the user asked for the embedding model in the image, a DAASHboard choice of
model, the PostgreSQL vector store set up for it, and search that really uses the embeddings, as a point release.
Until then the images had no model and `DAASH_EMBEDDING_USE_MODEL=true` fell back silently to word hashes.
- [x] `embedder` service (`app/embedder_api.py`, image target `embedder`, internal port 8002). It is the only process
  with a model. The built-in `Alibaba-NLP/gte-base-en-v1.5` is saved into the image as a plain folder with its own
  code, so it loads offline in about 2 s.
  - The image pins `torch==2.15.0` (CPU), `transformers==4.57.6` and `sentence-transformers==5.7.0`.
    transformers 5.x breaks gte-base's own code: a trial got garbage rotary position ids.
  - Other models download from Hugging Face into the `daash-models` volume; `HF_TOKEN` is passed through for gated
    ones.
  - Queries and documents get each model's own prompts (`encode_query` / `encode_document`).
- [x] The other processes call it (`EmbedderClient`, `DAASH_EMBEDDER_URL`) and never fail on it: with no vector, a row
  keeps its text and the embedder's indexer embeds it later, and a search goes by recency.
- [x] Schema (`f0a3c0d0e007`):
  - `embedding` becomes an untyped `vector`, plus `embedding_model` and `embedding_text` on tasks, learnings and
    memories;
  - the old word-hash vectors are cleared, with their text kept;
  - `embedding_status`.
  The indexer keeps one partial HNSW index per table for the model in use and drops the others.
- [x] Search (`app/repo.py` `_nearest`) compares a query only with rows of its own model, through that model's HNSW
  index with pgvector iterative scans, then tops up by recency. It serves every job's learnings and memories and
  the `recall` tool.
- [x] DAASHboard Settings › **Search embeddings**:
  - the embedder's state in words, including load errors in plain words;
  - a model catalog (GTE base built in, BGE small/base, MiniLM, mxbai large, word hashes);
  - another Hugging Face model, with an opt-in for its own code;
  - backed by `GET`/`PUT /embeddings`.
  The prompts guide in Help explains it.
- [x] Tests:
  - unit 779;
  - integration 229, including several models and dimensions in one table, a model swap that rebuilds the HNSW
    indexes, an `EXPLAIN` showing the index in use, and the migration both ways;
  - e2e 15: the real embedder with its built-in model, on a network with no way out.
- [x] Live on the dev stack (2026-11-16):
  - the migration, then all 112 existing items embedded in a few seconds;
  - searches ranked by meaning, e.g. "How should money be rounded?" found the Decimal-rounding memory;
  - a live switch to `BAAI/bge-small-en-v1.5` (384 dimensions, downloaded in about 3 s) re-embedded everything and
    swapped the indexes;
  - a non-existent model showed its error while the model in use stayed;
  - a switch back to the built-in model.
  - Evidence is in `agents-workspace/v0.4.1-embeddings/`.

### Milestone 0.5 — Self-organizing teams: evidence-based routing + team awareness (done; tagged `v0.5`, GitHub release pending)
Design: docs/DESIGN-0.5.md. Backlog item 1 from "After 0.4": routing becomes dynamic (which agent, which model —
chosen from observed evidence), and team members become aware of each other (the roster carries live load,
results and a standing note; a member's failure is routed around).
- [x] **Evidence** (`app/routing.py`, pure): `AgentEvidence` (done / failed / reworks / busy, derived from the
  tasks each agent was assigned — no new tables) and `swarm_evidence(agents, tasks)`. `routing_stats_v2` keys
  outcomes by `(harness, model, complexity)`, so an agent's own harness is part of the evidence;
  `harness_rates` reports a harness's success rate once it has ≥ 5 outcomes (`MIN_STATS_SAMPLES`).
- [x] **Dynamic assignment** (`app/policy.py`, pure): `idle_delivery_agents` orders by capability, then **load**
  (fewest In-Progress/Review tasks), then the agent's learned harness success, then least-recently-active, then
  name. `rework_target` (replacing `_reassign_if_incapable`): on every rework/Failed attempt the evidence
  reconsiders the agent — a harness with ≥ 5 outcomes and a success rate below 50% hands its rework to an idle
  agent of a different harness (an info event says why), falling back to the existing rotation. Model escalation
  stays for native agents; handover stays for connected agents; both now trigger off the evidence.
- [x] **Awareness** (`app/agent_tools.py`, `app/prompts.py`, `app/repo.py`): `team_roster` adds each delivery
  agent's load, record (Done / Failed / rework) and standing note; the work prompts carry a "Your teammates"
  block (roster + the agent's own note, "Your note to them"). New `leave_note(text)` tool (≤ 1000 chars, one
  note per agent, last write wins) in the MCP server and the built-in agent's tools.
- [x] **Schema** (`f0a3c0d0e008`, reversible): `agent_notes` (one row per agent, dies with agent and swarm).
- [x] **API + DAASHboard:** `GET /swarms/{id}/board` carries each team's `notes` and `evidence`; the team's
  roster card shows the standing note (chip with the note in its tooltip) and a Record column (Done / Failed /
  rework) per delivery agent. Help documents the notes and the evidence-based assignment.
- [x] **Embedder unbroken** (build fix, 2026-12-11): Hugging Face replaced gte-base-en-v1.5's config on
  2026-11-21 ("native Transformers config", `model_type: gte`, no model code left), which the pinned
  transformers 4.57.6 could not load — the embedder image stopped building. The image moves to
  `transformers==5.23.0` (the config's own declared version; 5.x has a native `gte` that handles the rotary
  position ids the old 4.57 pin was working around). Verified: bake, save, offline reload and a 768-dimension
  embedding, with no network.
- [x] Tests: unit 797; integration 236 (least-loaded commits, rework leaves a failing harness for a different
  one, standing notes in prompts and roster, migration both ways); e2e 17 (two new scenarios: the note reaches
  the next work prompt and the teammates block; the evidence-driven rework, seeding routing outcomes straight
  into the database — no REST endpoint produces them).
- [ ] Live (manual, per milestone habit): a two-agent swarm on the dev stack where one delivery agent leaves a
  note and the rework lands elsewhere; evidence in `agents-workspace/v05-live/`.

### After 0.5 (in priority order)
1. Harden remote runs: per-harness model/cost accounting in metrics, per-runner concurrency vs gateway capacity,
   runner auto-update, HTTPS deployment notes; enable `DAASH_API_TOKEN` by default when the coordinator is
   published beyond localhost. Capability-aware Mission Judgement approval; keep external agents inside their
   task's scope (a Claude Code agent also wrote the next task's tests); more adapters.
2. Run agent-written automation scripts (learning mechanism 2) on runners, building on command checks; a
   command-check scenario in e2e; let the native harness request runner execution.
3. Research tools for the native harness (web fetch/search with required citations) so fact-checking is grounded.
4. Long soak run at README scale (10M+ tokens); richer RAG over transcripts (and a use for the task vectors);
   multiple providers per swarm; push updates (SSE) instead of polling.
5. Later: manage learnings shared across swarms (sharing across projects is intended); cap the swarm feedback
   injected into prompts.

Decisions from the prompt review (2026-11-09):
- Global learnings deliberately reach every future swarm, including unrelated projects.
- User feedback exists only at the swarm level and goes into every agent's system message for that swarm; there is
  no feedback to individual teams or agents.

## 6. Risks
- **Local model reliability** (malformed JSON, missing tool calls): tolerant extraction, one re-ask, bounded tool
  steps, attempts → Failed, model escalation up the ladder.
- **Runaway cost/time**: token, wall-clock and USD limits pause the swarm automatically.
- **State consistency**: PostgreSQL is the only source of record; Redis holds only expiring signals; the engine is
  restart-safe (BUSY agents reset, open tasks resumed).

## 7. Current System State (0.5)

### Run it
```bash
cp .env.example .env            # set DAASH_LLM_API_KEY (and DAASH_LLM_ENDPOINT if not the m3u512gb gateway)
docker compose up --build -d    # db, redis, coordinator :8000, agent-api :8001, engine, embedder, dashboard :7173
# optional: external agent CLIs (set DAASH_RUNNER_BOOTSTRAP_TOKEN in .env first; see docs/RUNNER.md)
docker compose --profile runner up --build -d runner
# optional: let agents on other machines in (DAASH_AGENT_BIND_ADDR, DAASH_AGENT_PUBLIC_URL, DAASH_DISCOVERY_HOSTS)
```
DAASHboard: http://127.0.0.1:7173 — the top-bar menu has Swarm, Past swarms, Agents & models (what agents and
models are available, runners, connected agents, agents found on the network, agent hosts), Settings (Values &
Principles, defaults for new swarms) and Help (prompts guide, connecting agents). On Swarm,
create a swarm (vision; optional teams, else the Swarm Coordinator forms them; advanced config for models, agents
and limits), press Start, follow its state in the lifecycle diagram, watch teams, Kanban, task drawers (criteria,
verdicts, timeline, artifacts), metrics, activity feed. Settings › Search embeddings shows and chooses the
embedding model. API docs: http://127.0.0.1:8000/docs.

### Services
- **coordinator** — FastAPI (`app/main.py`), runs `alembic upgrade head` at start; healthcheck on `/health`.
- **agent-api** — the agent-facing port 8001 (`app/agent_api.py`): `/health`, `/mcp` (DAASH's tools for every
  agent) and `/runner/*` only. Published on `DAASH_AGENT_BIND_ADDR` (default 127.0.0.1).
- **engine** — `python -m app.engine`; restart-safe; `DAASH_ENGINE_ENABLED=false` idles it.
- **embedder** — `app/embedder_api.py` on internal port 8002 (no published port; image target `embedder`, about
  3 GB). It holds the embedding model chosen in Settings (built-in: gte-base-en-v1.5), serves `POST /embed`, keeps
  every task, learning and memory embedded with that model and indexed (HNSW), and reports to `embedding_status`.
  Downloads go to the volume `daash-models`.
- **db** (PostgreSQL 17 + pgvector, volume `pg-data`), **redis** (Decision Bus), **dashboard** (Vite dev server).
- Volume `daash-workspaces` holds each swarm's artifacts at `/workspaces/<swarm_id>/`.
- **runner** (profile `runner`) — `daash_runner` with OpenClaude, Claude Code, Codex, OpenClaw and Hermes Agent
  installed; pulls remote delivery jobs. Runners on other devices: `python3 -m daash_runner` (docs/RUNNER.md).
  Agent hosts (machines whose own OpenClaw/Hermes agents join swarms): `daash-runner.pyz connect`
  (docs/AGENT-HOSTS.md).

### Code map (`app/`)
`models.py` contract · `policy.py` / `routing.py` / `metrics.py` pure rules (0.5: `AgentEvidence`,
`swarm_evidence`, `routing_stats_v2`, `idle_delivery_agents` by load, `rework_target`) · `checks.py` deterministic criteria ·
`llm.py` + `tools.py` native harness · `prompts.py` prompt hierarchy + parsers · `repo.py` data access ·
`services.py` shared team/agent/prompt/accounting helpers · `engine.py` (`decide()` + loop) and `jobs.py` ·
`main.py` + `api_helpers.py` API (incl. `/runner/*`) · `remote.py` runner protocol helpers · `bus.py` Decision Bus ·
`embeddings.py` (clients, catalog) + `embed_models.py` + `embedder_api.py` (the embedder service) · `help.py` / `help_connect.py` DAASHboard online help (live-rendered prompt guide, connecting
agents) · `mcp_server.py` + `agent_tools.py` DAASH MCP server and the tools it shares with the built-in agent ·
`agent_api.py` / `runner_api.py` agent-facing port · `connectors.py`, `approval.py`, `connected_*.py`,
`agent_hosts.py` connected agents, discovery and agent hosts · `daash_runner/` (stdlib pull runner, CLI adapters,
agent-host relay, outside `app/`).

### Defaults worth knowing
- Role models: coordinator `amazing`, judges `great`, delivery `fast` (escalates up `instant→fast→great→amazing`
  on failed attempts and on learned low success rates), classifier `instant`.
- Limits: 5M tokens per swarm, 3 simultaneous agent jobs, 4 teams, 25 tasks per team, 3 attempts per task.
- DoD thresholds are the README's (deterministic 100%, rubric > 99.9%, mission confidence ≥ 99%); judge prompts are
  calibrated so these are reachable (DESIGN-0.1 §12).
- Only one live swarm at a time; archive or delete it to create the next.

### Tests (three tiers, docs/DESIGN-0.2.md)
- **unit** — `docker compose --profile test run --rm --build test` — pure logic incl. runner adapters, ~6 s.
- **integration** — `docker compose --profile integration run --rm --build integration` — real PostgreSQL/Redis
  (`daash_test`, Redis DB 15), API and engine in-process against the scripted fake LLM (`tests/fakes/`).
- **e2e** — `scripts/e2e.sh` — separate compose project `daash-e2e` (no published ports, safe beside the dev
  stack): real coordinator/engine containers + fake-LLM container + runner containers (fake CLI) + the real
  embedder with its built-in model (no egress, `HF_HUB_OFFLINE=1`); includes engine restart and runner death
  mid-run. The unit and integration tiers embed with word hashes in-process (`LocalEmbedder`).
- New fake-LLM scenario: add a field to `Scenario` in `tests/fakes/fake_llm.py`, read it in the job's `_answer_*`
  method, then `fake.configure({...})` in a test.

### Known limitations (0.5)
- Native-harness agents can only edit workspace files; running code comes from the external harnesses (runner) and
  command checks. Automation scripts are recorded, not run.
- Judges are LLMs: verdicts are good but not infallible; "tests pass" is only proven by a command check.
- Search covers learnings and memories; tasks are embedded and indexed but nothing searches them yet. Right after
  the embedding model changes, items not re-embedded yet are found by recency until the embedder reaches them.
- Work goes to the least-loaded capable agent and a failing harness's rework goes elsewhere, but evidence only
  builds up once tasks finish: early in a swarm every agent looks equally healthy.
- Connected agents use their own tools: an agent on an agent host is told to stay in its job folder but is not
  confined to it, and command checks for its jobs run on that machine as its owner.
- Admin auth is off unless `DAASH_API_TOKEN` is set (the coordinator is published on 127.0.0.1 only by default).
- Dashboard polls (no SSE). No harness offers `web_research` by default (the local gateway cannot serve hosted
  web tools), so research tasks run degraded.
- The pre-0.1 dev database was replaced by the new schema (a dump of the old data is in
  `agents-workspace/coordinator/db-backup/`).

## 8. Completed Increments
- **2026-09-28 — Slice 1 / 1.5**: durable task state, embeddings, first DAASHboard.
- **2026-09-30 — Slice 2**: Decision Bus with atomic quorum voting.
- **2026-10-01 — Slice 3**: harness adapters; swarm lifecycle state machine; single-live-swarm invariant.
- **2026-10-03 — Slice 4 / 5.0**: Vision/Mission prompts; LLM-generated team DoR/DoD.
- **2026-10-09 — Slice 5.1 (partial)**: host runner + session orchestration (superseded for 0.1).
- **2026-11-08 — 0.1 design**: DESIGN-0.1 contract, domain model, unit/integration test split, runner spawn fix.
- **2026-11-08 — 0.1 prototype**: data layer, domain logic, native harness, engine, API, DAASHboard, hardening and
  team-voting passes built by parallel sub-agents against DESIGN-0.1; judge calibration; verified live on the
  m3u512gb gateway.
- **2026-11-08 — 0.2**: three-tier test harness with a scripted fake LLM; batch approval, concurrent judges,
  per-model LLM concurrency, cancel-on-pause and verification task closing. Tagged `v0.2`.
- **2026-11-08 — 0.2 B.6**: deferral of not-yet-startable tasks (cross-team dependencies), found while re-running
  First Garden.
- **2026-11-08 — post-run fixes**: task budget ignores rejected-before-start tasks; DoR rules may not forbid files.
- **2026-11-09 — 0.3**: distributed heterogeneous harnesses (runner, OpenClaude/Claude Code/Codex adapters, runner
  container, auth, remote work in the engine, dashboard), vision review, agent capabilities (`edit_files` /
  `run_code` / `web_research` per harness; capability-aware assignment, rework reassignment and leasing),
  live-run fixes.
- **2026-11-09 — prompt review**: prompt wording fixes, invalid planned checks reported to the planner, DAASHboard
  online help for agent prompts, inside DAASHboard (2026-11-11: moved from a separate page into a Help view).
- **2026-11-11 — DAASHboard navigation**: top-bar menu and pages (Swarm, Past swarms, Agents & models, Settings,
  Help), swarm lifecycle diagram, agent and model availability (`GET /availability`), defaults editor with the
  model escalation order.
- **2026-11-11 — 0.3 released**: tagged `v0.3` (prompt review, online help and DAASHboard navigation included) and
  published as the first GitHub release.
- **2026-11-16 — 0.4 done**: DAASH's MCP tools for every agent, team messages, OpenClaw and Hermes Agent in the
  runner, and connected agents (direct, and through agent hosts). Verified live with the user's own agents, Jane
  and Fitz, in a mixed swarm. Tagged `v0.4` and published as a GitHub release.
- **2026-11-16 — README brought up to date**: README.md had not changed since Slice 1.5, because CLAUDE.md said
  never to change it. The user called that rule a mistake: the README must always match what is committed.
  README.md now has 0.4's status, how to run and test DAASH, the documentation map and the known limitations.
  CLAUDE.md and AGENTS.md now say to update README.md in the same commit as any change it describes. `v0.4` was
  re-tagged on this commit and its GitHub release updated (no point release).
- **2026-11-16 — 0.4.1 done**: real embeddings for search (docs/DESIGN-0.4.1.md).
  - The `embedder` service has the built-in gte-base-en-v1.5, which loads offline.
  - DAASHboard Settings chooses the model.
  - pgvector keeps each vector with its model and per-model HNSW indexes.
  - Learnings, memories and `recall` are found by meaning.
  - Tests: unit 779, integration 229, e2e 15.
  - Verified live, including a switch to bge-small and back.
  - Tagged `v0.4.1` with a GitHub release.
- **2026-12-11 — 0.5 done**: self-organizing teams (docs/DESIGN-0.5.md).
  - Work goes to the least-loaded capable delivery agent; every work prompt shows the team roster with each
    agent's load, record and standing note; `leave_note` lets an agent tell its teammates what they should know.
  - A harness with ≥ 5 outcomes and a success rate below 50% hands its rework to an idle agent of a different
    harness, and an event says why.
  - `agent_notes` table (one standing note per agent, last write wins); the board carries notes and evidence;
    the roster card shows the note and a Record column.
  - Embedder build fix: Hugging Face's 2026-11-21 config change broke the pinned transformers 4.57.6; the image
    moves to `transformers==5.23.0` (native `gte`, verified offline bake/reload/embed).
  - Tests: unit 797, integration 236, e2e 17.
  - Tagged `v0.5` (GitHub release pending).
