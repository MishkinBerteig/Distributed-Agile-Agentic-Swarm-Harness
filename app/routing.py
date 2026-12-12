"""Model routing (learning mechanism 3, docs/DESIGN-0.1.md section 6.6) and the per-agent
evidence 0.5 assigns work with (docs/DESIGN-0.5.md section 2). Pure."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Mapping, Optional

from app.models import (CONFIG_HARNESSES, CONNECTED_HARNESS, AgentRole, Complexity,
                        SwarmConfig)

CLASSIFIER_ROLE = "classifier"
MIN_STATS_SAMPLES = 5
MIN_SUCCESS_RATE = 0.5
_DEFAULT_COMPLEXITY = Complexity.MODERATE.value


@dataclass
class AgentEvidence:
    """What the swarm has observed about one delivery agent (docs/DESIGN-0.5.md section 2)."""
    agent_id: str
    harness: str
    done: int = 0                 # tasks this agent was assigned that reached Done
    failed: int = 0               # tasks it was assigned that reached Failed
    reworks: int = 0              # Done tasks that took more than one attempt
    busy: bool = False            # holds an In-Progress or Review task
    last_active_at: Optional[datetime] = None

    def record(self) -> str:
        """One line for the roster: '3 Done, 1 Failed, 0 rework'."""
        return f"{self.done} Done, {self.failed} Failed, {self.reworks} rework"


def swarm_evidence(agents: Iterable[Any], tasks: Iterable[Any]) -> dict[str, AgentEvidence]:
    """agent id -> AgentEvidence, derived from the tasks each agent was assigned
    (docs/DESIGN-0.5.md section 2). Pure; no I/O."""
    ev: dict[str, AgentEvidence] = {}
    for a in agents:
        if a.role == AgentRole.MISSION_DELIVERY.value:
            ev[a.id] = AgentEvidence(agent_id=a.id, harness=a.harness,
                                     last_active_at=a.last_active_at)
    for t in tasks:
        e = ev.get(t.assigned_agent_id or "")
        if e is None:
            continue
        if t.status == "Done":
            e.done += 1
            if (t.attempts or 1) > 1:
                e.reworks += 1
        elif t.status == "Failed":
            e.failed += 1
        elif t.status in ("In-Progress", "Review"):
            e.busy = True
    return ev


def harness_rates(stats: Mapping[tuple[str, str, str], tuple[int, int]],
                  harness: str) -> tuple[float, int]:
    """(success rate, sample count) over every (harness, model, complexity) cell of one
    harness. None when the harness has fewer than MIN_STATS_SAMPLES outcomes."""
    succ = total = 0
    for (h, _model, _cx), (s, n) in stats.items():
        if h == harness:
            succ += s
            total += n
    if total < MIN_STATS_SAMPLES:
        return None  # type: ignore[return-value]
    return succ / total, total


def ladder(config: SwarmConfig) -> list[str]:
    """model_ladder restricted to allowed_models (ladder order); falls back to allowed_models."""
    allowed = set(config.allowed_models)
    result = [m for m in config.model_ladder if m in allowed]
    return result or list(config.allowed_models)


def _norm_complexity(complexity: Optional[str]) -> str:
    complexity = getattr(complexity, "value", complexity)
    valid = {c.value for c in Complexity}
    return complexity if complexity in valid else _DEFAULT_COMPLEXITY


def _resolve_allowed(model: str, config: SwarmConfig) -> str:
    """The model itself if allowed, else the nearest allowed ladder model.

    Nearest is by distance along the full configured ladder (ties go to the
    more capable model). A model that is not on the ladder at all falls back
    to the most capable allowed ladder model.
    """
    if model in config.allowed_models:
        return model
    lad = ladder(config)
    if not lad:
        return model  # nothing is allowed; validate_config reports this
    if model in config.model_ladder:
        pos = config.model_ladder.index(model)
        positions = {m: config.model_ladder.index(m) for m in lad if m in config.model_ladder}
        if positions:
            return min(positions, key=lambda m: (abs(positions[m] - pos), -positions[m]))
    return lad[-1]


def _is_v2_stats(stats: Mapping[Any, Any]) -> bool:
    """True when `stats` is keyed (harness, model, complexity) — any key is a 3-tuple."""
    return bool(stats) and all(isinstance(k, tuple) and len(k) == 3 for k in stats)


def _ladder_index(model: str, lad: list[str], config: SwarmConfig) -> int:
    """Index of `model` in the working ladder (nearest position if absent)."""
    if model in lad:
        return lad.index(model)
    if model in config.model_ladder:
        pos = config.model_ladder.index(model)
        best, best_key = 0, None
        for i, m in enumerate(lad):
            if m in config.model_ladder:
                key = (abs(config.model_ladder.index(m) - pos), -i)
                if best_key is None or key < best_key:
                    best, best_key = i, key
        return best
    return 0


def choose_model(role: str, config: SwarmConfig, complexity: Optional[str] = None,
                 attempts: int = 0, stats: Optional[dict] = None,
                 harness: Optional[str] = None) -> str:
    """Pick the model for a job.

    Judges, the classifier and the coordinator use their configured model.
    Delivery starts at its configured rung (+1 for complex work, +1 when
    learned stats show that rung failing for this complexity), then climbs one
    rung per prior failed attempt, capped at the top of the ladder.

    `stats` is keyed `(model, complexity)` (0.4.1) or `(harness, model, complexity)`
    (0.5, docs/DESIGN-0.5.md section 5). With the 3-tuple keys and `harness`, only
    the outcomes of that harness count; without it every harness counts.
    """
    role = getattr(role, "value", role)
    rm = config.role_models
    if role == AgentRole.SWARM_COORDINATOR.value:
        return _resolve_allowed(config.coordinator.model, config)
    if role == AgentRole.MISSION_JUDGEMENT.value:
        return _resolve_allowed(rm.mission_judgement, config)
    if role == AgentRole.QUALITY_JUDGEMENT.value:
        return _resolve_allowed(rm.quality_judgement, config)
    if role == CLASSIFIER_ROLE:
        return _resolve_allowed(rm.classifier, config)
    if role != AgentRole.MISSION_DELIVERY.value:
        raise ValueError(f"Unknown role '{role}' for model routing.")

    lad = ladder(config)
    if not lad:
        return rm.mission_delivery
    top = len(lad) - 1
    cx = _norm_complexity(complexity)
    base = _resolve_allowed(rm.mission_delivery, config)
    idx = _ladder_index(base, lad, config)
    if cx == Complexity.COMPLEX.value:
        idx += 1
    idx = min(idx, top)
    if stats:
        if _is_v2_stats(stats) and harness is not None:
            succ, total = 0, 0
            for (h, m, c), (s, n) in stats.items():
                if h == harness and m == lad[idx] and c == cx:
                    succ += s
                    total += n
            failing = total >= MIN_STATS_SAMPLES and succ / total < MIN_SUCCESS_RATE
        else:
            succ, total = stats.get((lad[idx], cx), (0, 0))
            failing = total >= MIN_STATS_SAMPLES and succ / total < MIN_SUCCESS_RATE
        if failing:
            idx += 1
    idx += max(0, attempts)
    return lad[min(idx, top)]


def routing_stats(outcomes: Iterable[tuple[str, Optional[str], bool]]
                  ) -> dict[tuple[str, str], tuple[int, int]]:
    """(model, complexity) -> (successes, total); None complexity counts as 'moderate'."""
    acc: dict[tuple[str, str], list[int]] = {}
    for model, complexity, success in outcomes:
        cell = acc.setdefault((model, _norm_complexity(complexity)), [0, 0])
        cell[0] += 1 if success else 0
        cell[1] += 1
    return {k: (v[0], v[1]) for k, v in acc.items()}


def routing_stats_v2(outcomes: Iterable[tuple[str, str, Optional[str], bool]]
                     ) -> dict[tuple[str, str, str], tuple[int, int]]:
    """(harness, model, complexity) -> (successes, total); None complexity counts as
    'moderate' (docs/DESIGN-0.5.md section 5)."""
    acc: dict[tuple[str, str, str], list[int]] = {}
    for harness, model, complexity, success in outcomes:
        cell = acc.setdefault((harness, model, _norm_complexity(complexity)), [0, 0])
        cell[0] += 1 if success else 0
        cell[1] += 1
    return {k: (v[0], v[1]) for k, v in acc.items()}


def validate_config(config: SwarmConfig,
                    connected: Optional[Mapping[str, Any]] = None) -> list[str]:
    """Human-readable problems with a SwarmConfig (empty list = valid).

    `connected` (connected agent id -> agent with `name` and `enabled`), when given, is what
    a delivery row with harness "connected" must name: an existing, enabled connected agent
    (docs/DESIGN-0.4.md section 5.2). Without it only the presence of the id is checked."""
    errors: list[str] = []
    allowed = set(config.allowed_models)
    if not config.allowed_models:
        errors.append("allowed_models is empty; allow at least one model.")
    if not config.allowed_harnesses:
        errors.append("allowed_harnesses is empty; allow at least one harness.")
    if not config.allowed_providers:
        errors.append("allowed_providers is empty; allow at least one provider.")
    if not config.model_ladder:
        errors.append("model_ladder is empty; list models from cheapest to most capable.")
    elif config.allowed_models and not (set(config.model_ladder) & allowed):
        errors.append("model_ladder shares no model with allowed_models, so escalation "
                      "has no rungs; include at least one allowed model in the ladder.")

    rm = config.role_models
    for label, model in (("role_models.mission_judgement", rm.mission_judgement),
                         ("role_models.quality_judgement", rm.quality_judgement),
                         ("role_models.mission_delivery", rm.mission_delivery),
                         ("role_models.classifier", rm.classifier),
                         ("coordinator.model", config.coordinator.model)):
        if config.allowed_models and model not in allowed:
            errors.append(f"{label} '{model}' is not in allowed_models "
                          f"({', '.join(config.allowed_models)}).")
    if config.allowed_harnesses and config.coordinator.harness not in config.allowed_harnesses:
        errors.append(f"coordinator.harness '{config.coordinator.harness}' is not in "
                      f"allowed_harnesses ({', '.join(config.allowed_harnesses)}).")
    for h in config.allowed_harnesses:
        if h not in CONFIG_HARNESSES:
            errors.append(f"allowed_harnesses contains unknown harness '{h}' "
                          f"(known: {', '.join(CONFIG_HARNESSES)}).")
    if config.coordinator.harness == CONNECTED_HARNESS:
        errors.append("coordinator.harness cannot be 'connected': the Swarm Coordinator, the "
                      "judges and planning always run on DAASH's own agent.")
    for i, spec in enumerate(config.delivery_harnesses, 1):
        if spec.harness not in CONFIG_HARNESSES:
            errors.append(f"delivery_harnesses[{i}] harness '{spec.harness}' is unknown "
                          f"(known: {', '.join(CONFIG_HARNESSES)}).")
            continue
        if config.allowed_harnesses and spec.harness not in config.allowed_harnesses:
            errors.append(f"delivery_harnesses[{i}] harness '{spec.harness}' is not in "
                          f"allowed_harnesses ({', '.join(config.allowed_harnesses)}).")
        if spec.harness == CONNECTED_HARNESS:
            errors.extend(_connected_row_errors(i, spec.connected_agent, connected))
        elif spec.connected_agent:
            errors.append(f"delivery_harnesses[{i}] names a connected agent but its harness is "
                          f"'{spec.harness}'; use harness 'connected'.")
    if config.remote_fallback_minutes is not None and config.remote_fallback_minutes < 1:
        errors.append("remote_fallback_minutes must be at least 1 (or null to wait for a runner).")
    if config.allowed_providers and config.coordinator.provider not in config.allowed_providers:
        errors.append(f"coordinator.provider '{config.coordinator.provider}' is not in "
                      f"allowed_providers ({', '.join(config.allowed_providers)}).")

    for model, price in config.model_prices.items():
        if price < 0:
            errors.append(f"model_prices['{model}'] is negative ({price}); prices must be >= 0.")
    t = config.dod_thresholds
    for label, v in (("deterministic", t.deterministic), ("rubric", t.rubric),
                     ("mission_confidence", t.mission_confidence)):
        if not 0.0 <= v <= 1.0:
            errors.append(f"dod_thresholds.{label} is {v}; it must be between 0 and 1.")
    return errors


def _connected_row_errors(i: int, agent_id: Optional[str],
                          connected: Optional[Mapping[str, Any]]) -> list[str]:
    if not agent_id:
        return [f"delivery_harnesses[{i}] has harness 'connected' but names no connected agent "
                "(connected_agent)."]
    if connected is None:
        return []
    agent = connected.get(agent_id)
    if agent is None:
        return [f"delivery_harnesses[{i}] names connected agent '{agent_id}', which does not "
                "exist (it may have been removed)."]
    if not getattr(agent, "enabled", True):
        name = getattr(agent, "name", agent_id)
        return [f"delivery_harnesses[{i}] names connected agent '{name}', which is disabled; "
                "enable it on the Agents page first."]
    return []
