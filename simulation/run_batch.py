"""Reproducible JoinUs batch runner (Phase 2).

Runs the authoritative engine with named policies/configurations and writes a
JSON summary. Balances are reported only for the tested policy mixes.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .engine import (
    Config, PolicyChoice, advance_turn, apply_action, blueprint_met,
    get_debug_view, get_player_view, legal_actions, new_game, pile_counts,
)
from .policies import make_policy

VARIANTS: Dict[str, Dict[str, Any]] = {
    "baseline": {},
    "end_check": {"victory_check": "end_of_turn"},
    "both_checks": {"victory_check": "both"},
    "purge_wait": {"purge_same_turn_win": False},
    "reveal_persistent": {"reveal_power": "persistent_extra_action"},
    "reveal_none": {"reveal_power": "none"},
    "reveal_draw2": {"reveal_power": "draw2_keep1"},
    "replace_removal": {"removal_scope": "replace_1_with_1"},
    "owner_hand": {"removal_destination": "owner_hand"},
    "permanent_anchor": {"anchor_rule": "permanent_first_member"},
    "pile5_anchor": {"anchor_rule": "pile_5_plus_immovable"},
    "anonymous": {"placement_attribution": "anonymous_round_end"},
    "closest_timeout": {"timeout_outcome": "closest_blueprint"},
    "recruit": {"member_effects": "capped_recruit"},
    "protect": {"member_effects": "one_shot_protect"},
    "bind": {"member_effects": "reworked_bind"},
    "mixed_effects": {"member_effects": "mixed_small_set"},
    "influence_all6": {"influence": "enabled", "member_effects": "all_six_legacy",
                       "capability_model": "movable",
                       "convert_counting": "current_department"},
    "seeded_start": {"starting_cult": "seeded_one_each"},
}

MIXES: Dict[str, Tuple[str, ...]] = {
    "all_greedy": ("greedy",),
    "all_random": ("random",),
    "mixed4": ("greedy", "random", "blocker", "opportunistic"),
    "kingmaker_stress": ("greedy", "greedy", "kingmaker", "blocker"),
    "omniscient_diag": ("greedy", "omniscient_blocker", "greedy", "blocker"),
}


def _mix_for(name: str, n: int) -> Tuple[str, ...]:
    base = MIXES[name]
    return tuple(base[i % len(base)] for i in range(n))


def run_one(config: Config, seed: int, policy_names: Sequence[str],
            blueprint_assignment: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    game = new_game(config, seed)
    if blueprint_assignment:
        for player, bp_id in zip(game.players, blueprint_assignment):
            player.blueprint_id = bp_id
    policies = [make_policy(policy_names[i], i, game.catalog, seed)
                for i in range(config.num_players)]
    snapshots: List[Tuple[int, ...]] = []
    first_completion_actor: Dict[int, int] = {}
    steps = 0
    while game.outcome is None:
        steps += 1
        if steps > 100000:
            raise RuntimeError("game did not terminate")
        advance_turn(game)
        if game.outcome is not None:
            break
        snapshots.append(tuple(pile_counts(game)[c] for c in sorted(pile_counts(game))))
        while game.phase not in ("end", "finished"):
            steps += 1
            if steps > 100000:
                raise RuntimeError("game did not terminate")
            legal = legal_actions(game, game.seat)
            if not legal:
                raise RuntimeError(f"no legal action in phase {game.phase}")
            policy = policies[game.seat]
            view = get_debug_view(game) if policy.knowledge == "omniscient" \
                else get_player_view(game, game.seat)
            raw = policy(view, legal)
            action = raw.action if isinstance(raw, PolicyChoice) else str(raw)
            actor = game.seat
            apply_action(game, actor, action)
            counts = pile_counts(game)
            for seat, player in enumerate(game.players):
                if seat not in first_completion_actor and blueprint_met(
                        game.blueprints[player.blueprint_id], counts):
                    first_completion_actor[seat] = actor

    streak = longest = 0
    prev = None
    for snap in snapshots:
        streak = streak + 1 if snap == prev else 0
        longest = max(longest, streak)
        prev = snap
    winners = list(game.outcome.winners) if game.outcome else []
    return {
        "seed": seed,
        "policies": list(policy_names),
        "blueprints": [p.blueprint_id for p in game.players],
        "outcome_kind": game.outcome.kind,
        "winners": winners,
        "turn": game.outcome.turn,
        "reason": game.outcome.reason,
        "stats": dict(game.stats),
        "draws_by_seat": {str(k): v for k, v in game.draws_by_seat.items()},
        "deck_exhaustion_turn": game.deck_exhaustion_turn,
        "board_snapshots": len(snapshots),
        "board_repeats": len(snapshots) - len(set(snapshots)),
        "max_no_change_streak": longest,
        "kingmaker_proxy": any(first_completion_actor.get(w, w) != w for w in winners),
        "final_counts": pile_counts(game),
    }


def wilson(k: int, n: int, z: float = 1.96) -> Tuple[float, float, float]:
    if n == 0:
        return 0.0, 0.0, 0.0
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / den
    return p, max(0.0, centre - half), min(1.0, centre + half)


def _quantile(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return float(ordered[idx])


def aggregate(results: List[Dict[str, Any]], label: str, config: Mapping[str, Any]) -> Dict[str, Any]:
    n = len(results)
    kinds = Counter(r["outcome_kind"] for r in results)
    turns = [float(r["turn"]) for r in results]
    seat_wins: Counter = Counter()
    bp_wins: Counter = Counter()
    for r in results:
        for w in r["winners"]:
            seat_wins[w] += 1.0 / len(r["winners"])
            bp_wins[r["blueprints"][w]] += 1.0 / len(r["winners"])
    vic = kinds.get("victory", 0)
    rate, lo, hi = wilson(vic, n)
    return {
        "label": label, "config": dict(config), "n": n,
        "outcome_kinds": dict(kinds),
        "victory_rate": {"rate": rate, "wilson95": [lo, hi]},
        "timeout_rate": (n - vic) / n if n else 0.0,
        "turns": {"median": statistics.median(turns) if turns else 0,
                  "p25": _quantile(turns, 0.25), "p75": _quantile(turns, 0.75),
                  "min": min(turns) if turns else 0, "max": max(turns) if turns else 0},
        "seat_wins": {str(k): v for k, v in sorted(seat_wins.items())},
        "blueprint_wins": dict(bp_wins),
        "mean_stats": {k: (sum(r["stats"].get(k, 0) for r in results) / n if n else 0)
                       for k in ("actions", "placements", "removals", "purges",
                                 "reveals", "abilities", "draws", "passes")},
        "deck_exhausted_games": sum(1 for r in results if r["deck_exhaustion_turn"] is not None),
        "kingmaker_proxy_games": sum(1 for r in results if r["kingmaker_proxy"]),
        "board_repeats_mean": (sum(r["board_repeats"] for r in results) / n if n else 0),
        "max_no_change_streak": max((r["max_no_change_streak"] for r in results), default=0),
        "sample_results": results[:3],
    }


def run_screen(seeds: int = 200, players: int = 4, clock: int = 12,
               variants: Sequence[str] = ("baseline",),
               mixes: Sequence[str] = ("all_greedy", "mixed4")) -> Dict[str, Any]:
    base = Config(num_players=players, clock=clock,
                  threshold_retune_pass="screen-4p" if players in (5, 6) else "")
    rows = []
    started = time.time()
    for vname in variants:
        cfg = replace(base, **VARIANTS[vname])
        for mname in mixes:
            names = _mix_for(mname, players)
            results = [run_one(cfg, 100000 + s, names) for s in range(seeds)]
            rows.append(aggregate(results, f"{vname}/{mname}",
                                  {"variant": vname, "mix": mname, **VARIANTS[vname]}))
            print(f"{vname}/{mname}: n={seeds} victory={rows[-1]['victory_rate']['rate']:.3f} "
                  f"median_turns={rows[-1]['turns']['median']}")
    return {"generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "elapsed_s": round(time.time() - started, 2),
            "players": players, "clock": clock, "seeds_per_cell": seeds, "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=200)
    ap.add_argument("--players", type=int, default=4)
    ap.add_argument("--clock", type=int, default=12)
    ap.add_argument("--variants", default="baseline")
    ap.add_argument("--mixes", default="all_greedy,mixed4")
    ap.add_argument("--out", default="simulation/results/screen.json")
    args = ap.parse_args()
    report = run_screen(args.seeds, args.players, args.clock,
                        tuple(args.variants.split(",")),
                        tuple(args.mixes.split(",")))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(f"wrote {out} ({args.seeds} seeds/cell, {report['elapsed_s']}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
