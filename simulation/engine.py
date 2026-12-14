"""JoinUs simulation rules engine (Phase 1).

This module is the single authority for state transitions. Standard library
only. One ``random.Random(seed)`` per game, with a fixed order of setup shuffle,
deals, draws and reveal draws, gives reproducible games and event logs.

Interpretations chosen where CONTRACT.md leaves an implementation detail open
are recorded here and exercised in ``test_engine.py``. They are simulator
decisions, not canonical rules:

* Draw and victory checks are turn-boundary operations in ``advance_turn``.
  Player-facing phases are ``ready``, ``main``, ``reveal``, ``keep``, ``seal``,
  ``end`` and ``finished``.
* The deck is shuffled once; hands are dealt seat-by-seat from the end; each
  turn's draw pops from the end. ``seeded_one_each`` takes the first card of
  each capability found in the shuffled deck; those cards have no owner.
* ``main_action=place_1`` means the canonical place-or-remove base choice;
  ``main_action=remove_1`` restricts the basic action to removal only.
* A targeted removal takes the topmost removable member of the chosen pile.
  ``permanent_first_member`` skips the pile's first card; ``pile_5_plus_immovable``
  removes piles of height >= 5 from removal targets. Purge ignores both so a
  REFUSE blueprint stays completable.
* ``refusal_completion=purge`` adds a purge action for the active player's own
  REFUSE capability/capabilities. ``purge_same_turn_win`` checks their blueprint
  immediately afterwards, but only when the purged pile is one of that
  blueprint's REFUSE capabilities. ``purge_same_turn_win=False`` (wait until the
  next start check) is only valid with ``victory_check=start_of_turn``.
  ``attrition`` never purges a REFUSE department and requires
  ``purge_same_turn_win=False`` plus ``labelled_diagnostic=True``; any general
  purge it still allows cannot trigger the special post-purge win.
* BIND creates at most one unresolved obligation per target; later BINDs are
  logged void. It resolves after the target's draw and is capability-based:
  any matching unsealed card in hand may answer it. A sealed department or an
  empty match logs a void instead of silently dropping the obligation.
* PROTECT cancels the first removal, replacement or CONVERT move attempt,
  spends its protection and leaves the member in place; a canceled replace
  does not place the substitute, including during a purge.
* ``one_condition_short`` means exactly two of the blueprint's three conditions
  are true. A positive condition is a *true* NEED or OUTNUMBER; REFUSE never
  counts as positive.
* ``reveal_power=extra_action`` grants exactly one extra basic action now and
  cannot be chained. ``draw2_keep1`` uses a temporary ``pending_keep`` zone.
  ``persistent_extra_action`` grants one extra basic action on later turns.
  ``seal_one_department`` is interpreted as: the revealing player names a
  department on their own Leader blueprint that no other player may place into,
  remove from, purge or CONVERT members into/out of for the rest of the game
  (chosen in a ``seal`` phase). An already sealed department cannot be targeted
  again; with no legal target the reveal finishes without a seal. A seal also
  blocks forced BIND placement into that department.
* ``anonymous_round_end`` hides the actor on placement events during the round
  and publishes attribution in one event after the round's final turn. Card
  capability still fixes the department. Owner-hand return is rejected in that
  mode because public attribution is absent.
* CONVERT exists only in ``capability_model=movable``. With
  ``convert_counting=printed_capability`` the moved card keeps counting for its
  printed capability; with ``current_department`` it counts where it now sits.
  It is a removal for anchor/seal purposes: it cannot move a permanent first
  member, move out of a pile of height >= 5 under ``pile_5_plus_immovable``, or
  move into/out of a department sealed against the player; with no eligible
  source/destination it logs ``convert_void``.
* Player views include current public protection/anchor, seals, BIND
  capability/source state, enabled Influence for every player, capability-count
  overrides and the per-turn RECRUIT cap state, but only the active player sees
  ``pending_keep`` during the keep phase. Card IDs drawn from a private hand are
  debug-only. ``SimulationResult.to_dict()`` is public-only with no view;
  ``to_player_dict(viewer_id)`` and ``to_debug_dict()`` are explicit.
* Timeout distance is the exact sum of condition shortfalls. Lowest distance
  wins; ties share the result. A timeout is never logged as a ``victory``
  event.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

CAPABILITIES: Tuple[str, ...] = (
    "publicity",
    "social_pressure",
    "thought_reform",
    "leadership",
    "behaviour_modification",
    "financial_extortion",
    "physical_control",
)

# Concrete reveal powers a blueprint may name when reveal_power="from_blueprint".
# "from_blueprint" is a selector, not a power a blueprint may itself name.
REVEAL_POWERS = frozenset({
    "extra_action", "draw2_keep1", "persistent_extra_action", "none",
    "seal_one_department",
})

_CAPABILITY_ALIASES = {
    "pub": "publicity", "soc": "social_pressure", "social": "social_pressure",
    "tho": "thought_reform", "thought": "thought_reform",
    "lea": "leadership", "leader": "leadership",
    "beh": "behaviour_modification", "behaviour": "behaviour_modification",
    "behavior": "behaviour_modification",
    "fin": "financial_extortion", "financial": "financial_extortion",
    "phy": "physical_control", "physical": "physical_control",
}

PHASE_READY = "ready"
PHASE_MAIN = "main"
PHASE_REVEAL = "reveal"
PHASE_KEEP = "keep"
PHASE_SEAL = "seal"
PHASE_END = "end"
PHASE_FINISHED = "finished"

DEFAULT_CARDS_PATH = Path(__file__).with_name("data") / "cards.json"
DEFAULT_BLUEPRINTS_PATH = Path(__file__).with_name("data") / "blueprints.json"


class EngineError(Exception):
    """Base class for engine failures."""


class ConfigError(EngineError, ValueError):
    """Unsupported or incompatible configuration."""


class DataError(EngineError, ValueError):
    """Malformed catalog or blueprint data."""


class IllegalActionError(EngineError, ValueError):
    """An action is not legal in the current phase."""


class IllegalTransitionError(EngineError, ValueError):
    """advance_turn was called before the current turn was complete."""


def normalize_capability(value: str) -> str:
    key = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return _CAPABILITY_ALIASES.get(key, key)


@dataclass(frozen=True)
class Config:
    """Every uncertain rule is an explicit field; no behaviour is hidden here."""

    num_players: int = 4
    hand_size: int = 5
    player_names: Tuple[str, ...] = ()
    starting_cult: str = "empty"              # empty | seeded_one_each
    victory_check: str = "start_of_turn"      # start_of_turn | end_of_turn | both
    refusal_completion: str = "purge"         # purge | attrition (diagnostic)
    purge_scope: str = "whole_pile_any_height"  # whole_pile_any_height | whole_pile_1_3 | up_to_3_members
    purge_same_turn_win: bool = True
    reveal_trigger: str = "positive_condition_met"  # positive_condition_met | any_time | one_condition_short
    reveal_power: str = "extra_action"        # extra_action | draw2_keep1 | persistent_extra_action | none | seal_one_department | from_blueprint
    main_action: str = "place_1"              # place_1 | remove_1
    removal_scope: str = "remove_1"           # remove_1 | purge_whole_pile | replace_1_with_1
    removal_destination: str = "discard"      # discard | owner_hand
    anchor_rule: str = "removable_anchor"     # removable_anchor | permanent_first_member | pile_5_plus_immovable
    member_effects: str = "none"              # none | capped_recruit | one_shot_protect | reworked_bind | mixed_small_set | all_six_legacy
    capability_model: str = "fixed"           # fixed | movable
    convert_counting: str = "printed_capability"  # printed_capability | current_department
    placement_attribution: str = "public_named_turn"  # public_named_turn | anonymous_round_end
    influence: str = "disabled"               # disabled | enabled
    clock: int = 12
    turn_cap: Optional[int] = None
    timeout_outcome: str = "draw"             # draw | closest_blueprint
    influence_income: int = 1
    influence_cap: int = 5
    influence_pull_cost: int = 2
    recruit_cap: int = 1
    labelled_diagnostic: bool = False
    diagnostic_note: str = ""
    threshold_retune_pass: str = ""  # required label for 5-6 player threshold changes
    cards_path: Optional[str] = None
    blueprints_path: Optional[str] = None

    def __post_init__(self) -> None:
        choices = {
            "starting_cult": ("empty", "seeded_one_each"),
            "victory_check": ("start_of_turn", "end_of_turn", "both"),
            "refusal_completion": ("purge", "attrition"),
            "purge_scope": ("whole_pile_any_height", "whole_pile_1_3",
                            "up_to_3_members"),
            "reveal_trigger": ("positive_condition_met", "any_time",
                               "one_condition_short"),
            "reveal_power": ("extra_action", "draw2_keep1",
                             "persistent_extra_action", "none",
                             "seal_one_department", "from_blueprint"),
            "main_action": ("place_1", "remove_1"),
            "removal_scope": ("remove_1", "purge_whole_pile",
                              "replace_1_with_1"),
            "removal_destination": ("discard", "owner_hand"),
            "anchor_rule": ("removable_anchor", "permanent_first_member",
                            "pile_5_plus_immovable"),
            "member_effects": ("none", "capped_recruit", "one_shot_protect",
                               "reworked_bind", "mixed_small_set",
                               "all_six_legacy"),
            "capability_model": ("fixed", "movable"),
            "convert_counting": ("printed_capability", "current_department"),
            "placement_attribution": ("public_named_turn", "anonymous_round_end"),
            "influence": ("disabled", "enabled"),
            "timeout_outcome": ("draw", "closest_blueprint"),
        }
        for name, allowed in choices.items():
            if getattr(self, name) not in allowed:
                raise ConfigError(f"{name}={getattr(self, name)!r}; expected {allowed}")
        if self.num_players < 2 or self.num_players > 6:
            raise ConfigError("num_players must be between 2 and 6")
        if self.hand_size < 0 or self.clock < 1 or self.recruit_cap < 0:
            raise ConfigError("hand_size and recruit_cap must be >= 0; clock >= 1")
        if self.turn_cap is not None and self.turn_cap < 1:
            raise ConfigError("turn_cap must be at least 1 when provided")
        if any(x < 0 for x in (self.influence_income, self.influence_cap,
                               self.influence_pull_cost)):
            raise ConfigError("influence values must be non-negative")

    @property
    def max_turns(self) -> int:
        return self.turn_cap if self.turn_cap is not None else self.clock * self.num_players

    @property
    def attrition_diagnostic(self) -> bool:
        """True when REFUSE can only be fought one card at a time at start check."""
        return (self.refusal_completion == "attrition"
                and self.victory_check in ("start_of_turn", "both"))


@dataclass(frozen=True)
class Card:
    id: str
    name: str
    capability: str
    keyword: str = ""
    leader_text: str = ""
    member_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Condition:
    kind: str                 # need | outnumber | refuse
    type: str = ""
    value: int = 0
    type_a: str = ""
    type_b: str = ""
    gap: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Blueprint:
    id: str
    name: str
    conditions: Tuple[Condition, ...]
    reveal_power: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "conditions": [c.to_dict() for c in self.conditions],
            "reveal_power": self.reveal_power,
        }


@dataclass(frozen=True)
class BoardCard:
    card_id: str
    owner: Optional[int]      # None for seeded setup cards


@dataclass
class Board:
    piles: Dict[str, List[BoardCard]] = field(default_factory=dict)
    discard: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        for cap in CAPABILITIES:
            self.piles.setdefault(cap, [])

    def to_public_dict(self) -> Dict[str, List[str]]:
        return {cap: [entry.card_id for entry in self.piles[cap]]
                for cap in CAPABILITIES}


@dataclass
class Player:
    id: int
    name: str
    hand: List[str] = field(default_factory=list)
    blueprint_id: str = ""
    revealed: bool = False
    influence: int = 0
    persistent_extra: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "hand": list(self.hand),
            "blueprint_id": self.blueprint_id, "revealed": self.revealed,
            "influence": self.influence, "persistent_extra": self.persistent_extra,
        }


@dataclass(frozen=True)
class Event:
    turn: int
    player: Optional[int]
    action: str
    phase: str
    public_effect: str
    hidden_effect: str = ""
    detail: Mapping[str, Any] = field(default_factory=dict)
    policy_rationale: str = ""

    def to_dict(self, include_debug: bool = False) -> Dict[str, Any]:
        """Player-safe by default: hidden text, debug keys and rationale are dropped."""
        result: Dict[str, Any] = {
            "turn": self.turn,
            "player": self.player,
            "action": self.action,
            "phase": self.phase,
            "public_effect": self.public_effect,
            "detail": {k: v for k, v in self.detail.items() if not k.startswith("_")},
        }
        if include_debug:
            result["hidden_effect"] = self.hidden_effect
            result["_detail"] = dict(self.detail)
            result["policy_rationale"] = self.policy_rationale
        return result


@dataclass(frozen=True)
class Result:
    kind: str                 # victory | draw | closest_blueprint
    winners: Tuple[int, ...]
    turn: int
    reason: str
    shared: bool = False

    @property
    def winner(self) -> Optional[int]:
        return self.winners[0] if self.winners else None

    @property
    def is_victory(self) -> bool:
        return self.kind == "victory"

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "winners": list(self.winners),
                "winner": self.winner, "turn": self.turn,
                "reason": self.reason, "shared": self.shared,
                "is_victory": self.is_victory}


@dataclass
class GameState:
    config: Config
    seed: int
    rng: random.Random
    catalog: Dict[str, Card]
    blueprints: Dict[str, Blueprint]
    players: List[Player]
    deck: List[str]
    board: Board
    turn: int = 0
    seat: int = 0
    phase: str = PHASE_READY
    actions_remaining: int = 0
    bonus_place_remaining: int = 0
    recruit_granted_this_turn: int = 0
    pending_keep: List[str] = field(default_factory=list)
    seal_target: str = ""
    sealed_departments: Dict[str, int] = field(default_factory=dict)
    pending_binds: Dict[int, List[Tuple[str, int]]] = field(default_factory=dict)
    # (capability, source seat): any matching unsealed card may answer it.
    forced_bind: Optional[Tuple[str, int]] = None
    protected_cards: set = field(default_factory=set)
    permanent_cards: set = field(default_factory=set)
    convert_overrides: Dict[str, str] = field(default_factory=dict)
    round_placements: List[Tuple[int, str, str]] = field(default_factory=list)
    draws_by_seat: Dict[int, int] = field(default_factory=dict)
    deck_exhaustion_turn: Optional[int] = None
    events: List[Event] = field(default_factory=list)
    outcome: Optional[Result] = None
    stats: Dict[str, int] = field(default_factory=dict)

    @property
    def round(self) -> int:
        """1-based round; 0 before the first turn starts."""
        return (self.turn - 1) // self.config.num_players + 1 if self.turn else 0


@dataclass(frozen=True)
class SimulationResult:
    state: GameState
    outcome: Result
    events: Tuple[Event, ...]

    @property
    def turns(self) -> int:
        return self.outcome.turn

    def to_dict(self) -> Dict[str, Any]:
        """Default: public outcome and public events only, with no view at all.

        Player-private and omniscient serialization are separate explicit
        methods; neither is reachable by accident from this default.
        """
        return {
            "outcome": self.outcome.to_dict(),
            "turns": self.turns,
            "events": [e.to_dict(include_debug=False) for e in self.events],
        }

    def to_player_dict(self, viewer_id: int) -> Dict[str, Any]:
        """Explicit player-private serialization for a mandatory viewer ID."""
        result = self.to_dict()
        result["view"] = get_player_view(self.state, viewer_id)
        return result

    def to_debug_dict(self) -> Dict[str, Any]:
        """Explicitly omniscient serialization; never a default path."""
        result = self.to_dict()
        result["events"] = [e.to_dict(include_debug=True) for e in self.events]
        result["view"] = get_debug_view(self.state)
        return result


@dataclass(frozen=True)
class Action:
    kind: str
    card_id: str = ""
    capability: str = ""
    count: int = 0

    def __str__(self) -> str:
        if self.kind == "replace":
            return f"replace:{self.card_id}:{self.capability}"
        if self.kind == "purge" and self.count:
            return f"purge:{self.capability}:{self.count}"
        if self.card_id:
            return f"{self.kind}:{self.card_id}"
        if self.capability:
            return f"{self.kind}:{self.capability}"
        return self.kind


@dataclass(frozen=True)
class PolicyChoice:
    """What a Phase 2 policy returns: action plus debug-only metadata."""

    action: str
    reason: str = ""
    tie_break: Any = ""


def parse_action(raw: Any) -> str:
    if isinstance(raw, Action):
        return str(raw)
    if isinstance(raw, PolicyChoice):
        return parse_action(raw.action)
    if not isinstance(raw, str):
        raise IllegalActionError(f"action must be a string or Action, got {type(raw).__name__}")
    action = raw.strip()
    parts = action.split(":")
    kind = parts[0]
    if kind in ("place", "keep") and len(parts) == 2 and parts[1]:
        return f"{kind}:{parts[1]}"
    if kind in ("remove", "purge", "seal") and len(parts) == 2 and parts[1]:
        return f"{kind}:{normalize_capability(parts[1])}"
    if kind == "purge" and len(parts) == 3 and parts[1] and parts[2].isdigit():
        return f"purge:{normalize_capability(parts[1])}:{int(parts[2])}"
    if kind == "replace" and len(parts) == 3 and parts[1] and parts[2]:
        return f"replace:{parts[1]}:{normalize_capability(parts[2])}"
    if kind in ("pass", "reveal", "end_turn") and len(parts) == 1:
        return kind
    raise IllegalActionError(f"unrecognised action {raw!r}")


# ---------------------------------------------------------------------------
# Explicit data loading (no duplicate card data in this module)
# ---------------------------------------------------------------------------

def _read_json(source: Optional[Any], default_path: Path) -> Any:
    path = Path(source) if source is not None else default_path
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def load_cards(source: Optional[Any] = None) -> List[Dict[str, Any]]:
    raw = _read_json(source, DEFAULT_CARDS_PATH)
    if isinstance(raw, dict):
        for key in ("cards", "members", "member_cards"):
            if isinstance(raw.get(key), list):
                raw = raw[key]
                break
        else:
            raw = [dict(value, id=key) for key, value in raw.items()
                   if isinstance(value, dict)]
    if not isinstance(raw, list):
        raise DataError("cards data must be a list of member cards")
    return raw


def load_blueprints(source: Optional[Any] = None) -> List[Dict[str, Any]]:
    raw = _read_json(source, DEFAULT_BLUEPRINTS_PATH)
    if isinstance(raw, dict):
        for key in ("blueprints", "leaders"):
            if isinstance(raw.get(key), list):
                raw = raw[key]
                break
        else:
            raw = [dict(value, id=key) for key, value in raw.items()
                   if isinstance(value, dict)]
    if not isinstance(raw, list):
        raise DataError("blueprints data must be a list of blueprints")
    return raw


def _condition_from(raw: Any) -> Condition:
    if isinstance(raw, Condition):
        return raw
    if not isinstance(raw, Mapping):
        raise DataError(f"condition must be an object, got {raw!r}")
    kind = str(raw.get("kind", "")).lower()
    if kind == "need":
        threshold = raw.get("value", raw.get("threshold", raw.get("count")))
        if threshold is None or "type" not in raw:
            raise DataError(f"need needs 'type' and 'value': {raw!r}")
        return Condition(kind="need", type=normalize_capability(raw["type"]),
                         value=int(threshold))
    if kind == "refuse":
        if "type" not in raw:
            raise DataError(f"refuse needs 'type': {raw!r}")
        return Condition(kind="refuse", type=normalize_capability(raw["type"]))
    if kind == "outnumber":
        a = raw.get("type_a", raw.get("type"))
        b = raw.get("type_b", raw.get("against", raw.get("than", raw.get("other"))))
        gap = raw.get("gap", raw.get("value", raw.get("margin", 0)))
        if a is None or b is None:
            raise DataError(f"outnumber needs two capabilities: {raw!r}")
        return Condition(kind="outnumber", type_a=normalize_capability(a),
                         type_b=normalize_capability(b), gap=int(gap))
    raise DataError(f"unknown condition kind {kind!r}")


def _coerce_cards(catalog: Any) -> Dict[str, Card]:
    if catalog is None:
        catalog = load_cards()
    cards: Dict[str, Card] = {}
    for raw in catalog:
        if isinstance(raw, Card):
            card = raw
        elif isinstance(raw, Mapping):
            if not all(k in raw for k in ("id", "name", "capability")):
                raise DataError(f"card needs id, name and capability: {raw!r}")
            card = Card(id=str(raw["id"]), name=str(raw["name"]),
                        capability=normalize_capability(raw["capability"]),
                        keyword=str(raw.get("keyword", "") or ""),
                        leader_text=str(raw.get("leader_text", "") or ""),
                        member_text=str(raw.get("member_text", "") or ""))
        else:
            raise DataError(f"card must be a Card or object, got {raw!r}")
        if card.capability not in CAPABILITIES:
            raise DataError(f"card {card.id!r} has unknown capability {card.capability!r}")
        if card.id in cards:
            raise DataError(f"duplicate card id {card.id!r}")
        cards[card.id] = card
    return cards


def _coerce_blueprints(blueprints: Any) -> Dict[str, Blueprint]:
    if blueprints is None:
        blueprints = load_blueprints()
    result: Dict[str, Blueprint] = {}
    for raw in blueprints:
        if isinstance(raw, Blueprint):
            bp = raw
        elif isinstance(raw, Mapping):
            if not all(k in raw for k in ("id", "name", "conditions")):
                raise DataError(f"blueprint needs id, name and conditions: {raw!r}")
            bp = Blueprint(id=str(raw["id"]), name=str(raw["name"]),
                           conditions=tuple(_condition_from(c) for c in raw["conditions"]),
                           reveal_power=str(raw.get("reveal_power", "") or ""))
        else:
            raise DataError(f"blueprint must be a Blueprint or object, got {raw!r}")
        if not bp.conditions:
            raise DataError(f"blueprint {bp.id!r} has no conditions")
        for cond in bp.conditions:
            for attr in ("type", "type_a", "type_b"):
                value = getattr(cond, attr)
                if value and value not in CAPABILITIES:
                    raise DataError(f"blueprint {bp.id!r}: unknown capability {value!r}")
        if bp.id in result:
            raise DataError(f"duplicate blueprint id {bp.id!r}")
        result[bp.id] = bp
    return result


# ---------------------------------------------------------------------------
# Pure condition evaluation and exact timeout distance
# ---------------------------------------------------------------------------

def pile_counts(game: GameState) -> Dict[str, int]:
    """Counts by scoring capability; CONVERT overrides apply only in movable mode."""
    counts = {cap: 0 for cap in CAPABILITIES}
    for cap in CAPABILITIES:
        for entry in game.board.piles[cap]:
            counted_as = game.convert_overrides.get(entry.card_id, cap)
            if counted_as in counts:
                counts[counted_as] += 1
    return counts


def condition_met(condition: Condition, counts: Mapping[str, int]) -> bool:
    if condition.kind == "need":
        return counts.get(condition.type, 0) >= condition.value
    if condition.kind == "refuse":
        return counts.get(condition.type, 0) == 0
    if condition.kind == "outnumber":
        return (counts.get(condition.type_a, 0)
                >= counts.get(condition.type_b, 0) + condition.gap)
    raise ValueError(f"unknown condition kind {condition.kind!r}")


def blueprint_met(blueprint: Blueprint, counts: Mapping[str, int]) -> bool:
    return all(condition_met(c, counts) for c in blueprint.conditions)


def condition_distance(condition: Condition, counts: Mapping[str, int]) -> int:
    """Exact shortfall used by the closest-blueprint timeout variant."""
    if condition.kind == "need":
        return max(0, condition.value - counts.get(condition.type, 0))
    if condition.kind == "refuse":
        return counts.get(condition.type, 0)
    if condition.kind == "outnumber":
        return max(0, counts.get(condition.type_b, 0) + condition.gap
                   - counts.get(condition.type_a, 0))
    raise ValueError(f"unknown condition kind {condition.kind!r}")


def blueprint_distance(blueprint: Blueprint, counts: Mapping[str, int]) -> int:
    return sum(condition_distance(c, counts) for c in blueprint.conditions)


def blueprint_closeness(blueprint: Blueprint, counts: Mapping[str, int]) -> int:
    """Legacy name: higher is closer. Kept for callers that sort descending."""
    return -blueprint_distance(blueprint, counts)


# ---------------------------------------------------------------------------
# Compatibility validation, before setup
# ---------------------------------------------------------------------------

def validate_config(config: Config, blueprints: Any = None) -> List[str]:
    """Raise ConfigError for incompatible combinations; return truthful warnings."""
    warnings: List[str] = []
    if config.member_effects == "all_six_legacy" and config.influence != "enabled":
        raise ConfigError("all_six_legacy requires influence=enabled")
    if config.capability_model == "fixed" and config.member_effects == "all_six_legacy":
        raise ConfigError("all_six_legacy includes CONVERT; use capability_model=movable")
    if config.capability_model == "fixed" and config.convert_counting == "current_department":
        raise ConfigError("current_department counting requires capability_model=movable")
    if config.removal_destination == "owner_hand" and config.placement_attribution != "public_named_turn":
        raise ConfigError("owner_hand return requires public named placement attribution")

    # Blueprint-dependent validation must run even when callers omit the
    # blueprint list: load and coerce the default set in that case.
    if blueprints is None:
        blueprints = (load_blueprints(config.blueprints_path)
                      if config.blueprints_path else load_blueprints())
    parsed = _coerce_blueprints(blueprints)
    if config.num_players > len(parsed):
        raise ConfigError(
            f"num_players={config.num_players} exceeds the {len(parsed)} distinct "
            "blueprints available")
    if config.reveal_power == "from_blueprint":
        for bp in parsed.values():
            power = bp.reveal_power or "extra_action"
            if power not in REVEAL_POWERS:
                raise ConfigError(
                    f"blueprint {bp.id!r} has invalid reveal_power {power!r}; "
                    f"expected one of {sorted(REVEAL_POWERS)}")

    if config.refusal_completion == "attrition":
        if config.purge_same_turn_win:
            raise ConfigError(
                "attrition requires purge_same_turn_win=False: a post-purge "
                "victory is only legal with refusal_completion=purge")
        if not config.labelled_diagnostic:
            raise ConfigError(
                "attrition is a labelled diagnostic; set labelled_diagnostic=True")
    if (config.refusal_completion == "purge"
            and not config.purge_same_turn_win
            and config.victory_check in ("end_of_turn", "both")):
        # With an end/both boundary the purge turn's own end check would fire
        # immediately, collapsing the "wait until next start check" variant
        # into a same-turn win.
        raise ConfigError(
            "purge_same_turn_win=False (wait until next start check) is only "
            "compatible with victory_check=start_of_turn")
    if (config.num_players in (5, 6)
            and not config.threshold_retune_pass.strip()):
        raise ConfigError(
            "blueprint thresholds tuned for four players must not be reused at "
            "5-6 players without a named threshold_retune_pass")
    has_refuse = any(c.kind == "refuse" for bp in parsed.values()
                     for c in bp.conditions)
    if config.anchor_rule == "permanent_first_member":
        if has_refuse and not (
                config.refusal_completion == "purge"
                and config.purge_scope == "whole_pile_any_height"):
            raise ConfigError(
                "permanent_first_member with REFUSE requires "
                "purge_scope='whole_pile_any_height'")
    if (config.anchor_rule == "pile_5_plus_immovable"
            and has_refuse
            and config.refusal_completion == "purge"
            and config.purge_scope == "whole_pile_1_3"):
        # At height >= 5 ordinary removal/CONVERT are blocked, while this purge
        # scope only applies at height <= 3: a REFUSE pile that reaches 5 can
        # never be emptied. Other purge scopes can still reduce such a pile.
        raise ConfigError(
            "pile_5_plus_immovable with REFUSE is incompatible with "
            "purge_scope='whole_pile_1_3'")
    if config.attrition_diagnostic:
        warnings.append("diagnostic: REFUSE uses one-card attrition at a start-only check")
    return warnings


# ---------------------------------------------------------------------------
# Setup and bookkeeping
# ---------------------------------------------------------------------------

def new_game(config: Config, seed: int, catalog: Any = None,
             blueprints: Any = None) -> GameState:
    loaded_cards = (load_cards(config.cards_path) if catalog is None and config.cards_path
                    else load_cards() if catalog is None else catalog)
    loaded_bps = (load_blueprints(config.blueprints_path)
                  if blueprints is None and config.blueprints_path
                  else load_blueprints() if blueprints is None else blueprints)
    cards = _coerce_cards(loaded_cards)
    bps = _coerce_blueprints(loaded_bps)
    validate_config(config, list(bps.values()))
    rng = random.Random(seed)

    deck = list(cards.keys())
    rng.shuffle(deck)
    board = Board()

    seeded_ids: List[str] = []
    if config.starting_cult == "seeded_one_each":
        for cap in CAPABILITIES:
            for index, card_id in enumerate(deck):
                if cards[card_id].capability == cap:
                    board.piles[cap].append(BoardCard(card_id, None))
                    seeded_ids.append(card_id)
                    del deck[index]
                    break

    # validate_config guarantees enough distinct blueprints for every seat.
    assigned = rng.sample(list(bps.keys()), config.num_players)

    players: List[Player] = []
    for seat in range(config.num_players):
        name = config.player_names[seat] if seat < len(config.player_names) else f"P{seat + 1}"
        hand: List[str] = []
        for _ in range(config.hand_size):
            if deck:
                hand.append(deck.pop())
        players.append(Player(id=seat, name=name, hand=hand,
                              blueprint_id=assigned[seat]))

    stats = dict(actions=0, draws=0, placements=0, removals=0, purges=0,
                 reveals=0, passes=0, turns=0, abilities=0)
    game = GameState(config=config, seed=seed, rng=rng, catalog=cards,
                     blueprints=bps, players=players, deck=deck, board=board,
                     stats=stats)
    game.pending_binds = {seat: [] for seat in range(config.num_players)}
    if config.anchor_rule == "permanent_first_member":
        game.permanent_cards.update(seeded_ids)
    # The seed and the hidden assignment/deck order are debug-only. Public
    # event text must never let a player reconstruct the hidden deal.
    _log(game, None, "setup", PHASE_READY,
         f"Game started with {config.num_players} players",
         f"seed={seed}; blueprints={assigned}; deck={list(deck)}",
         {"_assigned": assigned})
    return game


def _log(game: GameState, player: Optional[int], action: str, phase: str,
         public_effect: str, hidden_effect: str = "",
         detail: Optional[Mapping[str, Any]] = None,
         policy_rationale: str = "") -> None:
    game.events.append(Event(
        turn=game.turn, player=player, action=action, phase=phase,
        public_effect=public_effect, hidden_effect=hidden_effect,
        detail=dict(detail or {}), policy_rationale=policy_rationale,
    ))


def _draw_one(game: GameState, seat: int) -> Optional[str]:
    """Single draw path so per-seat counts and deck exhaustion are always logged."""
    if not game.deck:
        return None
    card_id = game.deck.pop()
    game.players[seat].hand.append(card_id)
    game.stats["draws"] += 1
    game.draws_by_seat[seat] = game.draws_by_seat.get(seat, 0) + 1
    if not game.deck and game.deck_exhaustion_turn is None:
        game.deck_exhaustion_turn = game.turn
    return card_id


def check_invariants(game: GameState) -> List[str]:
    zones: Dict[str, List[str]] = {"deck": list(game.deck),
                                   "discard": list(game.board.discard),
                                   "keep": list(game.pending_keep)}
    for seat, player in enumerate(game.players):
        zones[f"hand:{seat}"] = list(player.hand)
    for cap in CAPABILITIES:
        zones[f"pile:{cap}"] = [e.card_id for e in game.board.piles[cap]]
    seen: Dict[str, str] = {}
    problems: List[str] = []
    for zone, ids in zones.items():
        for card_id in ids:
            if card_id not in game.catalog:
                problems.append(f"unknown card {card_id!r} in {zone}")
            if card_id in seen:
                problems.append(f"card {card_id!r} in both {seen[card_id]} and {zone}")
            seen[card_id] = zone
    for card_id in game.catalog:
        if card_id not in seen:
            problems.append(f"card {card_id!r} is missing from every zone")
    return problems


def assert_invariants(game: GameState) -> None:
    problems = check_invariants(game)
    if problems:
        raise EngineError("; ".join(problems))


def _active(game: GameState) -> Player:
    return game.players[game.seat]


def _blueprint(game: GameState, seat: int) -> Blueprint:
    return game.blueprints[game.players[seat].blueprint_id]


def _reveal_power(game: GameState, seat: int) -> str:
    configured = game.config.reveal_power
    if configured == "from_blueprint":
        return _blueprint(game, seat).reveal_power or "extra_action"
    return configured


def _refused_capabilities(game: GameState, seat: int) -> List[str]:
    return [c.type for c in _blueprint(game, seat).conditions if c.kind == "refuse"]


def _blueprint_capabilities(blueprint: Blueprint) -> set:
    """Every capability named by a blueprint's conditions (seal targets)."""
    caps = set()
    for condition in blueprint.conditions:
        for attr in ("type", "type_a", "type_b"):
            value = getattr(condition, attr)
            if value:
                caps.add(value)
    return caps


# ---------------------------------------------------------------------------
# Legal actions
# ---------------------------------------------------------------------------

def _is_sealed_for(game: GameState, seat: int, cap: str) -> bool:
    owner = game.sealed_departments.get(cap)
    return owner is not None and owner != seat


def _seal_targets(game: GameState, seat: int) -> Tuple[str, ...]:
    """Blueprint capabilities that are not already sealed."""
    eligible = _blueprint_capabilities(_blueprint(game, seat))
    return tuple(cap for cap in CAPABILITIES
                 if cap in eligible and cap not in game.sealed_departments)


def _removal_actions(game: GameState) -> List[str]:
    config = game.config
    if config.influence == "enabled" and _active(game).influence < config.influence_pull_cost:
        return []
    actions: List[str] = []
    for cap in CAPABILITIES:
        pile = game.board.piles[cap]
        if _is_sealed_for(game, game.seat, cap):
            continue
        if config.anchor_rule == "pile_5_plus_immovable" and len(pile) >= 5:
            continue
        if pile and _removable_entry(game, cap) is None:
            continue  # permanent_first_member can leave an unremovable first card
        if config.removal_scope in ("remove_1", "replace_1_with_1") and pile:
            if config.removal_scope == "remove_1":
                actions.append(f"remove:{cap}")
            else:
                for card_id in sorted(_active(game).hand):
                    actions.append(f"replace:{card_id}:{cap}")
        elif config.removal_scope == "purge_whole_pile" and pile:
            actions.extend(_purge_actions_for(game, [cap]))
    return actions


def _purge_actions_for(game: GameState, caps: Sequence[str]) -> List[str]:
    scope = game.config.purge_scope
    refused = set(_refused_capabilities(game, game.seat)) \
        if game.config.refusal_completion == "attrition" else set()
    actions: List[str] = []
    for cap in CAPABILITIES:
        if cap not in caps or cap in refused:
            continue  # attrition never purges a REFUSE department
        if _is_sealed_for(game, game.seat, cap):
            continue
        height = len(game.board.piles[cap])
        if height == 0:
            continue
        if scope == "whole_pile_any_height":
            actions.append(f"purge:{cap}")
        elif scope == "whole_pile_1_3":
            if 1 <= height <= 3:
                actions.append(f"purge:{cap}")
        elif scope == "up_to_3_members":
            for count in range(1, min(3, height) + 1):
                actions.append(f"purge:{cap}:{count}")
    return actions


def _purge_actions(game: GameState) -> List[str]:
    caps: List[str] = []
    if game.config.refusal_completion == "purge":
        caps.extend(_refused_capabilities(game, game.seat))
    if game.config.removal_scope == "purge_whole_pile":
        caps.extend(CAPABILITIES)
    return _purge_actions_for(game, caps)


def legal_actions(game: GameState, player_id: int) -> Tuple[str, ...]:
    if game.outcome is not None or player_id != game.seat:
        return ()
    if game.phase == PHASE_READY:
        return ()
    if game.phase == PHASE_END:
        return ("end_turn",)
    if game.phase == PHASE_KEEP:
        return tuple(f"keep:{card_id}" for card_id in sorted(game.pending_keep))
    if game.phase == PHASE_SEAL:
        targets = _seal_targets(game, game.seat)
        # A reveal with every blueprint capability already sealed has no legal
        # target; pass is the safe escape so the turn can still finish.
        return tuple(f"seal:{cap}" for cap in targets) if targets else ("pass",)
    if game.phase == PHASE_REVEAL:
        return ("reveal", "pass") if _reveal_eligible(game, game.seat) else ("pass",)
    if game.phase != PHASE_MAIN:
        return ()

    if game.forced_bind is not None:
        # Capability-based: any matching unsealed card in hand may answer the
        # obligation, not a secretly preselected card id.
        cap = game.forced_bind[0]
        return tuple(f"place:{card_id}" for card_id in sorted(_active(game).hand)
                     if game.catalog[card_id].capability == cap
                     and not _is_sealed_for(game, game.seat, cap))

    actions: List[str] = []
    if game.config.main_action == "place_1" or game.bonus_place_remaining > 0:
        actions.extend(f"place:{card_id}" for card_id in sorted(_active(game).hand)
                       if not _is_sealed_for(game, game.seat,
                                             game.catalog[card_id].capability))
    if game.actions_remaining > 0:
        actions.extend(_removal_actions(game))
        actions.extend(_purge_actions(game))
    actions.append("pass")
    return tuple(dict.fromkeys(actions))


def _reveal_eligible(game: GameState, seat: int) -> bool:
    if game.players[seat].revealed:
        return False
    trigger = game.config.reveal_trigger
    if trigger == "any_time":
        return True
    counts = pile_counts(game)
    conditions = _blueprint(game, seat).conditions
    if trigger == "positive_condition_met":
        return any(c.kind in ("need", "outnumber") and condition_met(c, counts)
                   for c in conditions)
    if trigger == "one_condition_short":
        return sum(1 for c in conditions if condition_met(c, counts)) == 2
    raise ConfigError(f"unknown reveal trigger {trigger!r}")


# ---------------------------------------------------------------------------
# Action application
# ---------------------------------------------------------------------------

def _consume_action(game: GameState) -> None:
    """Normal actions are spent first; RECRUIT bonus actions come last.

    A pass also consumes the bonus so a hand with no placeable card cannot
    deadlock inside the main phase.
    """
    if game.actions_remaining > 0:
        game.actions_remaining -= 1
    elif game.bonus_place_remaining > 0:
        game.bonus_place_remaining -= 1


def _route_removed(game: GameState, seat: int, entry: BoardCard, cap: str,
                   cause: str) -> None:
    # A card that leaves the board must not keep a stale one-shot or permanent
    # marker. Protected cards are skipped before this point, but clean up here
    # as a safety net for every removal route.
    game.protected_cards.discard(entry.card_id)
    game.permanent_cards.discard(entry.card_id)
    game.convert_overrides.pop(entry.card_id, None)
    if game.config.removal_destination == "owner_hand" and entry.owner is not None:
        game.players[entry.owner].hand.append(entry.card_id)
        dest = f"hand of P{entry.owner + 1}"
        hidden = f"{entry.card_id} returned to {dest}"
    else:
        game.board.discard.append(entry.card_id)
        dest = "discard"
        hidden = f"{entry.card_id} moved to discard"
    if cause == "purge":
        game.stats["purges"] += 1
    else:
        game.stats["removals"] += 1
    _log(game, seat, cause, PHASE_MAIN,
         f"P{seat + 1} emptied {cap} ({cause}) -> {dest}", hidden,
         {"capability": cap, "card_id": entry.card_id, "cause": cause})


def _resolve_member_effect(game: GameState, seat: int, card_id: str) -> None:
    mode = game.config.member_effects
    if mode == "none":
        return
    card = game.catalog[card_id]
    keyword = card.keyword.strip().upper()
    allowed = {
        "capped_recruit": {"RECRUIT"},
        "one_shot_protect": {"PROTECT"},
        "reworked_bind": {"BIND"},
        "mixed_small_set": {"RECRUIT", "PROTECT", "BIND"},
        "all_six_legacy": {"RECRUIT", "TAKE", "DRAW", "BIND", "PROTECT", "CONVERT"},
    }[mode]
    if keyword not in allowed:
        return
    game.stats["abilities"] += 1
    # Debug-only additions for effects that touch a private hand.
    debug_detail: Dict[str, Any] = {}
    hidden_extra = ""

    if keyword == "RECRUIT":
        if game.recruit_granted_this_turn < game.config.recruit_cap:
            game.recruit_granted_this_turn += 1
            game.bonus_place_remaining += 1
            effect = "granted one capped bonus placement"
        else:
            effect = "bonus placement capped for this turn"
    elif keyword == "PROTECT":
        game.protected_cards.add(card_id)
        effect = "armed one-shot protection on this member"
    elif keyword == "DRAW":
        drawn = _draw_one(game, seat)
        if drawn is None:
            effect = "draw had no effect (empty deck)"
        else:
            # The drawn card goes to a private hand: publish the event, not
            # its card id. Keep the id in debug-only fields.
            effect = "drew a member"
            debug_detail["_drawn"] = drawn
            hidden_extra = f"; card_id={drawn}"
    elif keyword == "TAKE":
        left = (seat - 1) % game.config.num_players
        amount = min(1, game.players[left].influence)
        game.players[left].influence -= amount
        game.players[seat].influence = min(
            game.config.influence_cap, game.players[seat].influence + amount)
        effect = f"took {amount} influence from P{left + 1}"
    elif keyword == "BIND":
        left = (seat + 1) % game.config.num_players
        if game.pending_binds[left]:
            # At most one unresolved obligation per target. Later BINDs are
            # void, never silently dropped.
            effect = f"BIND void: P{left + 1} already has a pending obligation"
            _log(game, seat, "bind_void", PHASE_MAIN,
                 f"BIND on P{left + 1} was void (an obligation is already pending)",
                 f"source=P{seat + 1}; capability={card.capability}",
                 {"capability": card.capability, "void": True})
        else:
            game.pending_binds[left].append((card.capability, seat))
            effect = f"P{left + 1} must place {card.capability} next turn if able"
    elif keyword == "CONVERT":
        # Valid only with capability_model=movable (validated before setup).
        # Moving a member is a removal: sealed departments and permanent first
        # members are both off limits, just as for an ordinary removal.
        others = [cap for cap in CAPABILITIES
                  if cap != card.capability and game.board.piles[cap]
                  and not _is_sealed_for(game, seat, cap)
                  and not (game.config.anchor_rule == "pile_5_plus_immovable"
                           and len(game.board.piles[cap]) >= 5)]
        ranked = sorted(others, key=lambda c: (-len(game.board.piles[c]),
                                               CAPABILITIES.index(c)))
        source = ""
        candidate = None
        for cap in ranked:
            entry = _removable_entry(game, cap)
            if entry is not None:
                source, candidate = cap, entry
                break
        if _is_sealed_for(game, seat, card.capability):
            effect = f"CONVERT had no effect: {card.capability} is sealed"
            _log(game, seat, "convert_void", PHASE_MAIN,
                 f"P{seat + 1}'s CONVERT was void: {card.capability} is sealed",
                 detail={"capability": card.capability, "void": True,
                         "reason": "sealed_destination"})
        elif candidate is None:
            effect = "CONVERT had no eligible member (no unsealed removable pile)"
            _log(game, seat, "convert_void", PHASE_MAIN,
                 f"P{seat + 1}'s CONVERT was void: no eligible member",
                 detail={"capability": card.capability, "void": True,
                         "reason": "no_candidate"})
        elif candidate.card_id in game.protected_cards:
            # PROTECT also blocks a move. Spend the protection and cancel.
            game.protected_cards.discard(candidate.card_id)
            effect = f"CONVERT move canceled by protection in {source}"
            _log(game, seat, "protect_blocked", PHASE_MAIN,
                 f"P{seat + 1}'s CONVERT was canceled; protection spent in {source}",
                 f"card_id={candidate.card_id}",
                 {"capability": source, "card_id": candidate.card_id,
                  "protected": True})
        else:
            moved = candidate
            game.board.piles[source].remove(moved)
            game.board.piles[card.capability].append(moved)
            if game.config.convert_counting == "printed_capability":
                original = game.catalog[moved.card_id].capability
                game.convert_overrides[moved.card_id] = original
                effect = (f"moved {moved.card_id} from {source} to {card.capability}; "
                          f"still counted as {original}")
            else:
                effect = (f"moved {moved.card_id} from {source} to {card.capability}; "
                          "now counted by current department")
    else:  # pragma: no cover
        return
    detail = {"keyword": keyword, "card_id": card_id}
    detail.update(debug_detail)
    _log(game, seat, f"ability:{keyword}", PHASE_MAIN,
         f"{card.name}: {effect}",
         f"keyword={keyword}; {effect}{hidden_extra}", detail)


def _place(game: GameState, seat: int, card_id: str, cause: str) -> None:
    player = game.players[seat]
    player.hand.remove(card_id)
    card = game.catalog[card_id]
    pile = game.board.piles[card.capability]
    if not pile and game.config.anchor_rule == "permanent_first_member":
        game.permanent_cards.add(card_id)
    pile.append(BoardCard(card_id, seat))
    game.stats["placements"] += 1
    game.round_placements.append((seat, card_id, card.capability))
    if game.config.placement_attribution == "public_named_turn":
        public = f"P{seat + 1} placed {card.name} in {card.capability}"
        player_field: Optional[int] = seat
    else:
        public = f"A member was placed in {card.capability}"
        player_field = None  # attribution is revealed at round end
    _log(game, player_field, cause, PHASE_MAIN, public,
         f"card_id={card_id}; actor=P{seat + 1}; hand now {list(player.hand)}",
         {"card_id": card_id, "capability": card.capability, "_actor": seat})
    _resolve_member_effect(game, seat, card_id)


def _removable_entry(game: GameState, cap: str) -> Optional[BoardCard]:
    pile = game.board.piles[cap]
    for entry in reversed(pile):
        if entry.card_id not in game.permanent_cards:
            return entry
    return None


def _remove_one(game: GameState, seat: int, cap: str, cause: str) -> bool:
    entry = _removable_entry(game, cap)
    if entry is None:
        return False
    if entry.card_id in game.protected_cards:
        game.protected_cards.discard(entry.card_id)
        _log(game, seat, cause, PHASE_MAIN,
             f"P{seat + 1} tried to remove {cap}; protection canceled it",
             f"protection on {entry.card_id} was spent",
             {"capability": cap, "card_id": entry.card_id, "protected": True})
        return False
    game.board.piles[cap].remove(entry)
    if game.config.influence == "enabled":
        game.players[seat].influence = max(
            0, game.players[seat].influence - game.config.influence_pull_cost)
    _route_removed(game, seat, entry, cap, cause)
    return True


def _apply_purge(game: GameState, seat: int, cap: str, count: int) -> None:
    pile = game.board.piles[cap]
    candidates = list(pile) if count == 0 else list(pile[-count:])
    actually_removed: List[str] = []
    for entry in candidates:
        if entry.card_id in game.protected_cards:
            # The first removal attempt is canceled and the protection spent.
            # The protected member stays on the board; purge continues on the
            # remaining unprotected members.
            game.protected_cards.discard(entry.card_id)
            _log(game, seat, "purge_blocked", PHASE_MAIN,
                 f"P{seat + 1}'s purge of {cap} was blocked; one protection was spent",
                 f"card_id={entry.card_id}",
                 {"capability": cap, "card_id": entry.card_id, "protected": True})
            continue
        pile.remove(entry)
        game.protected_cards.discard(entry.card_id)
        game.permanent_cards.discard(entry.card_id)
        game.convert_overrides.pop(entry.card_id, None)
        if game.config.removal_destination == "owner_hand" and entry.owner is not None:
            game.players[entry.owner].hand.append(entry.card_id)
            hidden = f"{entry.card_id} returned to P{entry.owner + 1}'s hand"
        else:
            game.board.discard.append(entry.card_id)
            hidden = f"{entry.card_id} moved to discard"
        actually_removed.append(entry.card_id)
        _log(game, seat, "purge_member", PHASE_MAIN,
             f"P{seat + 1} purged one member from {cap}", hidden,
             {"capability": cap, "card_id": entry.card_id})
    game.stats["purges"] += 1
    _log(game, seat, "purge", PHASE_MAIN,
         f"P{seat + 1} purged {len(actually_removed)} member(s) from {cap}",
         f"cards={actually_removed}",
         {"capability": cap, "count": len(actually_removed)})
    # Re-check against the resulting counts. A protected member left in a
    # REFUSE pile keeps that condition false, so no false victory is recorded.
    # The immediate post-purge win belongs only to the REFUSE-completion
    # purge. A general purge of a non-REFUSE pile may still satisfy an
    # ordinary end-of-turn check later, but never this special check.
    if (game.config.purge_same_turn_win
            and game.config.refusal_completion != "attrition"
            and cap in _refused_capabilities(game, seat)
            and blueprint_met(_blueprint(game, seat), pile_counts(game))):
        _record_victory(game, seat, "post_purge")


def _after_main_action(game: GameState) -> None:
    game.stats["actions"] += 1
    if game.actions_remaining > 0 or game.bonus_place_remaining > 0:
        return
    if not game.players[game.seat].revealed and _reveal_eligible(game, game.seat):
        game.phase = PHASE_REVEAL
    else:
        game.phase = PHASE_END


def apply_action(game: GameState, player_id: int, action: Any) -> GameState:
    """Validate first, then apply. An invalid action never mutates state."""
    canonical = parse_action(action)
    legal = legal_actions(game, player_id)
    if canonical not in legal:
        raise IllegalActionError(
            f"action {canonical!r} is not legal for P{player_id + 1} "
            f"in phase {game.phase!r}; legal={legal}")

    seat = player_id
    player = game.players[seat]

    if canonical == "end_turn":
        _log(game, seat, "end_turn", PHASE_END, f"P{seat + 1} ended their turn")
        return game

    if canonical == "pass":
        game.stats["passes"] += 1
        _log(game, seat, "pass", game.phase, f"P{seat + 1} passed",
             detail={"phase": game.phase})
        if game.phase == PHASE_MAIN:
            _consume_action(game)
            _after_main_action(game)
        elif game.phase in (PHASE_REVEAL, PHASE_SEAL):
            game.phase = PHASE_END
        return game

    if canonical == "reveal":
        player.revealed = True
        game.stats["reveals"] += 1
        bp = _blueprint(game, seat)
        power = _reveal_power(game, seat)
        _log(game, seat, "reveal", PHASE_REVEAL,
             f"P{seat + 1} revealed Leader {bp.name}",
             f"blueprint={bp.to_dict()}; power={power}",
             {"blueprint_id": bp.id, "power": power})
        if power == "extra_action":
            game.actions_remaining += 1
            game.phase = PHASE_MAIN
        elif power == "draw2_keep1":
            game.pending_keep = []
            for _ in range(2):
                card_id = _draw_one(game, seat)
                if card_id is None:
                    break
                game.players[seat].hand.remove(card_id)
                game.pending_keep.append(card_id)
            # An empty deck leaves no choice to make; go straight to the end
            # so the turn (and the game) can still reach its finite cap.
            game.phase = PHASE_KEEP if game.pending_keep else PHASE_END
        elif power == "persistent_extra_action":
            player.persistent_extra = True
            game.phase = PHASE_END
        elif power == "seal_one_department":
            # An already sealed blueprint capability cannot be targeted again.
            # With no legal target, finish the reveal without a deadlock.
            game.phase = PHASE_SEAL if _seal_targets(game, seat) else PHASE_END
        elif power == "none":
            game.phase = PHASE_END
        else:  # pragma: no cover
            raise ConfigError(f"unknown reveal power {power!r}")
        return game

    if canonical.startswith("keep:"):
        card_id = canonical.split(":", 1)[1]
        game.pending_keep.remove(card_id)
        player.hand.append(card_id)
        for other in game.pending_keep:
            game.board.discard.append(other)
        # The kept/discarded card ids are private keep choices: debug-only.
        _log(game, seat, canonical, PHASE_KEEP,
             f"P{seat + 1} kept one of two revealed draws",
             f"kept={card_id}; discarded={list(game.pending_keep)}",
             {"capability": game.catalog[card_id].capability,
              "_card_id": card_id})
        game.pending_keep = []
        game.phase = PHASE_END
        return game

    if canonical.startswith("seal:"):
        cap = canonical.split(":", 1)[1]
        game.sealed_departments[cap] = seat
        game.seal_target = cap
        _log(game, seat, canonical, PHASE_SEAL,
             f"P{seat + 1} sealed {cap}", detail={"capability": cap})
        game.phase = PHASE_END
        return game

    if canonical.startswith("place:"):
        card_id = canonical.split(":", 1)[1]
        forced = game.forced_bind
        if forced is not None and game.catalog[card_id].capability == forced[0]:
            game.forced_bind = None
            _log(game, seat, canonical, PHASE_MAIN,
                 f"P{seat + 1} met a BIND obligation in {forced[0]}",
                 f"card_id={card_id}; source=P{forced[1] + 1}",
                 detail={"capability": forced[0], "_card_id": card_id})
        _place(game, seat, card_id, canonical)
        _consume_action(game)
        _after_main_action(game)
        return game

    if canonical.startswith("remove:"):
        cap = canonical.split(":", 1)[1]
        _remove_one(game, seat, cap, canonical)
        _consume_action(game)
        _after_main_action(game)
        return game

    if canonical.startswith("purge:"):
        parts = canonical.split(":")
        cap = parts[1]
        count = int(parts[2]) if len(parts) == 3 else 0
        _apply_purge(game, seat, cap, count)
        if game.outcome is not None:
            # The win check happens inside _apply_purge, so _after_main_action
            # is never reached; count this action for the ending metrics.
            game.stats["actions"] += 1
            return game
        _consume_action(game)
        _after_main_action(game)
        return game

    if canonical.startswith("replace:"):
        _, card_id, cap = canonical.split(":")
        # A canceled removal (e.g. PROTECT) must not place the substitute.
        if _remove_one(game, seat, cap, "replace"):
            _place(game, seat, card_id, canonical)
        _consume_action(game)
        _after_main_action(game)
        return game

    raise IllegalActionError(f"unhandled legal action {canonical!r}")  # pragma: no cover


# ---------------------------------------------------------------------------
# Turn boundary
# ---------------------------------------------------------------------------

def _flush_round_placements(game: GameState, force: bool = False) -> None:
    """Publish anonymous attribution, including a truncated final round.

    ``force`` is used by terminal outcomes (victory/timeout), which can occur
    mid-round; the ordinary round-boundary flush stays lazy. The call is
    idempotent because the queue is cleared after publishing.
    """
    if game.config.placement_attribution != "anonymous_round_end":
        game.round_placements = []
        return
    if not force and game.turn % game.config.num_players != 0:
        return
    round_label = game.round
    for seat, card_id, cap in game.round_placements:
        card = game.catalog[card_id]
        _log(game, None, "round_attribution", PHASE_END,
             f"Round {round_label}: "
             f"P{seat + 1} placed {card.name} in {cap}",
             detail={"_actor": seat, "card_id": card_id, "capability": cap})
    game.round_placements = []


def _record_victory(game: GameState, seat: int, when: str) -> None:
    _flush_round_placements(game, force=True)
    player = game.players[seat]
    player.revealed = True  # victory proves the blueprint; no separate action
    game.outcome = Result(kind="victory", winners=(seat,), turn=game.turn,
                          reason=when)
    game.phase = PHASE_FINISHED
    bp = _blueprint(game, seat)
    _log(game, seat, "victory", PHASE_FINISHED,
         f"P{seat + 1} wins ({when})", f"blueprint={bp.to_dict()}",
         {"blueprint_id": bp.id, "when": when})


def _record_timeout(game: GameState) -> None:
    _flush_round_placements(game, force=True)
    counts = pile_counts(game)
    if game.config.timeout_outcome == "closest_blueprint":
        distances = {seat: blueprint_distance(_blueprint(game, seat), counts)
                     for seat in range(game.config.num_players)}
        best = min(distances.values())
        winners = tuple(seat for seat in range(game.config.num_players)
                        if distances[seat] == best)
        kind = "closest_blueprint"
        reason = f"round cap; distance {best}; winners {list(winners)}"
    else:
        winners = ()
        kind = "draw"
        reason = "round cap; no winner"
    game.outcome = Result(kind=kind, winners=winners, turn=game.turn,
                          reason=reason, shared=len(winners) > 1)
    game.phase = PHASE_FINISHED
    _log(game, None, "timeout", PHASE_FINISHED,
         f"Game ended at turn {game.turn}: {reason}",
         f"piles={counts}; distances={ {s: blueprint_distance(_blueprint(game, s), counts) for s in range(game.config.num_players)} }",
         {"piles": counts})


def _resolve_binds(game: GameState, seat: int,
                   obligations: Sequence[Tuple[str, int]]) -> None:
    """Resolve the single pending obligation after the target's draw.

    Every obligation is resolved explicitly: it either becomes a capability-
    based forced placement, or a void event is logged (seal or no card held).
    """
    if not obligations:
        return
    cap, source = obligations[0]
    for extra_cap, extra_source in obligations[1:]:  # defensive; setup ensures one
        _log(game, seat, "bind_void", PHASE_MAIN,
             f"BIND on P{seat + 1} was void (an obligation is already pending)",
             f"source=P{extra_source + 1}; capability={extra_cap}",
             {"capability": extra_cap, "void": True})
    if _is_sealed_for(game, seat, cap):
        _log(game, seat, "bind_void", PHASE_MAIN,
             f"BIND on P{seat + 1} was void: {cap} is sealed",
             f"source=P{source + 1}",
             {"capability": cap, "void": True, "reason": "sealed"})
        return
    player = game.players[seat]
    matching = sorted(c for c in player.hand
                      if game.catalog[c].capability == cap)
    if not matching:
        _log(game, seat, "bind_void", PHASE_MAIN,
             f"BIND on P{seat + 1} was void: no {cap} was held after the draw",
             f"source=P{source + 1}",
             {"capability": cap, "void": True, "reason": "no_card"})
        return
    game.forced_bind = (cap, source)
    _log(game, seat, "bind", PHASE_MAIN,
         f"P{seat + 1} must place a {cap} member to answer a BIND",
         f"source=P{source + 1}; matching={matching}",
         {"capability": cap, "_source": source, "_matching": matching})


def advance_turn(game: GameState) -> GameState:
    if game.outcome is not None:
        return game
    if game.phase not in (PHASE_READY, PHASE_END):
        raise IllegalTransitionError(
            f"cannot advance from phase {game.phase!r}; finish the current turn first")

    if game.phase == PHASE_END:
        prev = game.seat
        if game.config.influence == "enabled":
            game.players[prev].influence = min(
                game.config.influence_cap,
                game.players[prev].influence + game.config.influence_income)
        if (game.config.victory_check in ("end_of_turn", "both")
                and blueprint_met(_blueprint(game, prev), pile_counts(game))):
            _record_victory(game, prev, "end_of_turn")
            return game
        _flush_round_placements(game)

    # Timeout is detected after the final turn: outcome.turn is the last turn
    # actually played (48 with 4 players and clock=12).
    if game.turn >= game.config.max_turns:
        _record_timeout(game)
        return game

    game.turn += 1
    game.stats["turns"] += 1
    game.seat = (game.turn - 1) % game.config.num_players
    player = _active(game)

    if (game.config.victory_check in ("start_of_turn", "both")
            and blueprint_met(_blueprint(game, game.seat), pile_counts(game))):
        _record_victory(game, game.seat, "start_of_turn")
        return game

    game.actions_remaining = 2 if player.persistent_extra else 1
    game.bonus_place_remaining = 0
    game.recruit_granted_this_turn = 0
    game.pending_keep = []
    game.seal_target = ""
    game.forced_bind = None
    obligations = game.pending_binds.get(game.seat, [])
    game.pending_binds[game.seat] = []

    # The contract resolves BIND after the target's turn-start draw: a card
    # drawn this turn may satisfy the obligation.
    drawn = _draw_one(game, game.seat)
    if drawn is not None:
        _log(game, game.seat, "draw", PHASE_MAIN,
             f"P{game.seat + 1} drew a member",
             f"card_id={drawn}; hand now {list(player.hand)}", {"count": 1})
    else:
        _log(game, game.seat, "draw", PHASE_MAIN,
             f"P{game.seat + 1} could not draw (empty deck)")
    _resolve_binds(game, game.seat, obligations)

    game.phase = PHASE_MAIN
    return game


# ---------------------------------------------------------------------------
# Views: player-safe and explicitly omniscient, no default path
# ---------------------------------------------------------------------------

def get_player_view(game: GameState, viewer_id: int) -> Dict[str, Any]:
    if not isinstance(viewer_id, int) or isinstance(viewer_id, bool) \
            or not 0 <= viewer_id < game.config.num_players:
        raise ValueError(
            f"viewer_id must be a seat in 0..{game.config.num_players - 1}")
    players: List[Dict[str, Any]] = []
    for player in game.players:
        bp = _blueprint(game, player.id)
        info: Dict[str, Any] = {
            "id": player.id,
            "name": player.name,
            "hand_count": len(player.hand),
            "revealed": player.revealed,
        }
        if player.revealed:
            info["blueprint"] = bp.to_dict()
        # Influence is public for every seat when the economy is enabled.
        if game.config.influence == "enabled":
            info["influence"] = player.influence
        if player.id == viewer_id:
            info["hand"] = list(player.hand)
            info["blueprint"] = bp.to_dict()
        players.append(info)
    view: Dict[str, Any] = {
        "omniscient": False,
        "viewer": viewer_id,
        "config": asdict(game.config),
        "turn": game.turn,
        "round": game.round,
        "seat": game.seat,
        "phase": game.phase,
        "actions_remaining": game.actions_remaining,
        "bonus_place_remaining": game.bonus_place_remaining,
        "deck_exhaustion_turn": game.deck_exhaustion_turn,
        "draws_by_seat": dict(game.draws_by_seat),
        "board": game.board.to_public_dict(),
        "discard_count": len(game.board.discard),
        "deck_count": len(game.deck),
        "players": players,
        # Contractual public state: markers, seals and BIND obligations carry
        # no card ids or hidden deals, so they are safe for every viewer.
        "protected_cards": sorted(game.protected_cards),
        "permanent_cards": sorted(game.permanent_cards),
        "convert_overrides": {k: game.convert_overrides[k]
                              for k in sorted(game.convert_overrides)},
        "recruit_granted_this_turn": game.recruit_granted_this_turn,
        "sealed_departments": {k: game.sealed_departments[k]
                               for k in sorted(game.sealed_departments)},
        "pending_binds": {str(k): [[cap, source] for cap, source in v]
                          for k, v in sorted(game.pending_binds.items())},
        "forced_bind": list(game.forced_bind) if game.forced_bind else None,
        "outcome": game.outcome.to_dict() if game.outcome else None,
        "stats": dict(game.stats),
        "events": [e.to_dict(include_debug=False) for e in game.events],
    }
    # A private keep choice is visible only to the active player while the
    # keep phase is open; every other view omits the field entirely.
    if view["phase"] == PHASE_KEEP and viewer_id == game.seat:
        view["pending_keep"] = list(game.pending_keep)
    return view


def get_debug_view(game: GameState) -> Dict[str, Any]:
    players: List[Dict[str, Any]] = []
    for player in game.players:
        info = player.to_dict()
        info["blueprint"] = _blueprint(game, player.id).to_dict()
        players.append(info)
    return {
        "omniscient": True,
        "viewer": None,
        "seed": game.seed,
        "config": asdict(game.config),
        "turn": game.turn,
        "round": game.round,
        "seat": game.seat,
        "phase": game.phase,
        "actions_remaining": game.actions_remaining,
        "bonus_place_remaining": game.bonus_place_remaining,
        "deck_exhaustion_turn": game.deck_exhaustion_turn,
        "draws_by_seat": dict(game.draws_by_seat),
        "board": game.board.to_public_dict(),
        "deck": list(game.deck),
        "discard": list(game.board.discard),
        "players": players,
        "outcome": game.outcome.to_dict() if game.outcome else None,
        "stats": dict(game.stats),
        "protected_cards": sorted(game.protected_cards),
        "permanent_cards": sorted(game.permanent_cards),
        "convert_overrides": {k: game.convert_overrides[k]
                              for k in sorted(game.convert_overrides)},
        "sealed_departments": {k: game.sealed_departments[k]
                               for k in sorted(game.sealed_departments)},
        "pending_keep": list(game.pending_keep),
        "pending_binds": {str(k): list(v)
                          for k, v in sorted(game.pending_binds.items())},
        "forced_bind": list(game.forced_bind) if game.forced_bind else None,
        "events": [e.to_dict(include_debug=True) for e in game.events],
    }


def _content_hash(value: Any) -> str:
    """Stable SHA-256 over canonical JSON for catalog/blueprint content."""
    payload = json.dumps(value, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def continuation_key(game: GameState) -> Dict[str, Any]:
    """Exact continuation state for the Phase 2 repeat/deadlock metrics.

    Includes the full config, stable content hashes of the catalog and
    blueprints, every card zone and board-card owner, public board, actor,
    turn/round, phase, timed effects, economy/reveal state, a public-history
    digest and the full PRNG state. The setup seed is returned
    as a non-hashed label only: two states with identical PRNG state and card
    order have identical continuations regardless of how they were seeded.
    Public-board repeats are a separate, coarser metric and are intentionally
    not conflated with this key.
    """
    public_history = [
        {"turn": e.turn, "player": e.player, "action": e.action,
         "phase": e.phase, "detail": {k: v for k, v in e.detail.items()
                                      if not k.startswith("_")}}
        for e in game.events
    ]
    version, internal, gauss_next = game.rng.getstate()
    # Keywords and condition thresholds change future transitions even when
    # every zone and counter is identical, so hash their full content.
    catalog_content = [game.catalog[c].to_dict()
                       for c in sorted(game.catalog)]
    blueprint_content = [game.blueprints[b].to_dict()
                         for b in sorted(game.blueprints)]
    state = {
        "config": asdict(game.config),
        "catalog_hash": _content_hash(catalog_content),
        "blueprint_hash": _content_hash(blueprint_content),
        "turn": game.turn,
        "round": game.round,
        "seat": game.seat,
        "phase": game.phase,
        "actions_remaining": game.actions_remaining,
        "bonus_place_remaining": game.bonus_place_remaining,
        "recruit_granted_this_turn": game.recruit_granted_this_turn,
        "board": game.board.to_public_dict(),
        "owners": {cap: [entry.owner for entry in game.board.piles[cap]]
                   for cap in CAPABILITIES},
        "deck": list(game.deck),
        "discard": list(game.board.discard),
        "pending_keep": list(game.pending_keep),
        "hands": {str(p.id): list(p.hand) for p in game.players},
        "blueprints": {str(p.id): p.blueprint_id for p in game.players},
        "revealed": {str(p.id): p.revealed for p in game.players},
        "persistent_extra": {str(p.id): p.persistent_extra for p in game.players},
        "influence": {str(p.id): p.influence for p in game.players},
        "protected_cards": sorted(game.protected_cards),
        "permanent_cards": sorted(game.permanent_cards),
        "convert_overrides": {k: game.convert_overrides[k]
                              for k in sorted(game.convert_overrides)},
        "sealed_departments": {k: game.sealed_departments[k]
                               for k in sorted(game.sealed_departments)},
        "pending_binds": {str(k): sorted(v)
                          for k, v in sorted(game.pending_binds.items())},
        "forced_bind": list(game.forced_bind) if game.forced_bind else None,
        "round_placements": [list(x) for x in game.round_placements],
        "outcome": game.outcome.to_dict() if game.outcome else None,
        "public_history": public_history,
        "prng_state": [version, list(internal), gauss_next],
    }
    payload = json.dumps(state, sort_keys=True, default=str)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    # The seed is metadata, not part of continuation identity.
    return {"digest": digest, "state": state, "seed": game.seed}


# ---------------------------------------------------------------------------
# Batch-facing API. Named policies are Phase 2; this only dispatches them.
# ---------------------------------------------------------------------------

def _resolve_policy(policies: Any, seat: int) -> Callable[[Dict[str, Any], Tuple[str, ...]], Any]:
    if callable(policies):
        return policies
    if isinstance(policies, Mapping):
        policy = policies.get(seat, policies.get(f"P{seat + 1}"))
        if callable(policy):
            return policy
    elif isinstance(policies, Sequence) and not isinstance(policies, (str, bytes)):
        if seat < len(policies) and callable(policies[seat]):
            return policies[seat]
    raise TypeError(f"no policy for seat {seat}")


def _normalize_policy_choice(raw: Any) -> Tuple[str, str, Any]:
    if isinstance(raw, PolicyChoice):
        return parse_action(raw.action), raw.reason, raw.tie_break
    if isinstance(raw, (tuple, list)) and raw:
        action = parse_action(raw[0])
        reason = str(raw[1]) if len(raw) > 1 else ""
        tie_break = raw[2] if len(raw) > 2 else ""
        return action, reason, tie_break
    return parse_action(raw), "", ""


def simulate_game(config: Config, seed: int, policies: Any,
                  catalog: Any = None, blueprints: Any = None,
                  max_steps: int = 100000) -> SimulationResult:
    game = new_game(config, seed, catalog, blueprints)
    steps = 0
    while game.outcome is None:
        steps += 1
        if steps > max_steps:
            raise EngineError(f"game did not terminate within {max_steps} steps")
        advance_turn(game)
        if game.outcome is not None:
            break
        while game.phase not in (PHASE_END, PHASE_FINISHED):
            steps += 1
            if steps > max_steps:
                raise EngineError(f"game did not terminate within {max_steps} steps")
            legal = legal_actions(game, game.seat)
            if not legal:
                raise EngineError(f"no legal action in phase {game.phase!r}")
            policy = _resolve_policy(policies, game.seat)
            action, reason, tie_break = _normalize_policy_choice(
                policy(get_player_view(game, game.seat), legal))
            if action not in legal:
                raise IllegalActionError(
                    f"policy for seat {game.seat} chose illegal action {action!r}")
            apply_action(game, game.seat, action)
            if reason or tie_break != "":
                _log(game, game.seat, "policy_rationale", game.phase,
                     "Policy rationale recorded", "",
                     {"_action": action, "_reason": reason,
                      "_tie_break": tie_break},
                     policy_rationale=reason)
    assert game.outcome is not None
    assert_invariants(game)
    return SimulationResult(state=game, outcome=game.outcome,
                            events=tuple(game.events))
