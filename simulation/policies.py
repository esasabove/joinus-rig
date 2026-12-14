"""Server-side JoinUs policies (Phase 2).

Policies receive only a player view and the sorted legal actions, plus (for
own-hand card capabilities) the public catalog. Public-only policies never use
opponent hidden hands/blueprints; the omniscient blocker is labelled and only
works when the runner deliberately passes a debug view.
"""
from __future__ import annotations

import random
from collections import Counter
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .engine import CAPABILITIES, PolicyChoice


def _counts(view: Mapping[str, Any]) -> Dict[str, int]:
    board = view.get("board", {})
    return {cap: len(board.get(cap, [])) for cap in CAPABILITIES}


def _distance(blueprint: Mapping[str, Any], counts: Mapping[str, int]) -> int:
    total = 0
    for cond in blueprint.get("conditions", []):
        kind = cond.get("kind")
        if kind == "need":
            total += max(0, int(cond.get("value", 0)) - counts.get(cond["type"], 0))
        elif kind == "refuse":
            total += counts.get(cond["type"], 0)
        elif kind == "outnumber":
            total += max(0, counts.get(cond["type_b"], 0) + int(cond.get("gap", 0))
                         - counts.get(cond["type_a"], 0))
    return total


def _own_blueprint(view: Mapping[str, Any]) -> Dict[str, Any]:
    viewer = view.get("viewer")
    for player in view.get("players", []):
        if player.get("id") == viewer and player.get("blueprint"):
            return player["blueprint"]
    return {"conditions": []}


def _revealed_blueprints(view: Mapping[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for player in view.get("players", []):
        if player.get("id") != view.get("viewer") and player.get("revealed") \
                and player.get("blueprint"):
            out.append(player["blueprint"])
    return out


def _all_blueprints(view: Mapping[str, Any]) -> List[Dict[str, Any]]:
    return [p["blueprint"] for p in view.get("players", []) if p.get("blueprint")]


class _Policy:
    name = "base"
    knowledge = "public_only"

    def __init__(self, seat: int, catalog: Mapping[str, Any], seed: int = 0):
        self.seat = seat
        self.catalog = catalog
        self.rng = random.Random((int(seed) * 1000003 + seat * 9176 + 17) & 0x7FFFFFFF)

    # -- hypothetical board effect of an action string --
    def _after(self, counts: Dict[str, int], action: str) -> Dict[str, int]:
        out = dict(counts)
        parts = action.split(":")
        kind = parts[0]
        if kind == "place" and len(parts) == 2:
            card = self.catalog.get(parts[1])
            if card is not None:
                out[card.capability] = out.get(card.capability, 0) + 1
        elif kind == "remove" and len(parts) == 2:
            out[parts[1]] = max(0, out.get(parts[1], 0) - 1)
        elif kind == "purge" and len(parts) >= 2:
            out[parts[1]] = max(0, out.get(parts[1], 0) - (int(parts[2]) if len(parts) > 2 else out.get(parts[1], 0)))
        elif kind == "replace" and len(parts) == 3:
            out[parts[2]] = max(0, out.get(parts[2], 0) - 1)
            card = self.catalog.get(parts[1])
            if card is not None:
                out[card.capability] = out.get(card.capability, 0) + 1
        return out

    def _gain(self, bp: Mapping[str, Any], counts: Dict[str, int], action: str) -> int:
        return _distance(bp, counts) - _distance(bp, self._after(counts, action))

    @staticmethod
    def _priority(action: str) -> int:
        kind = action.split(":", 1)[0]
        return {"place": 0, "purge": 1, "replace": 2, "remove": 3,
                "reveal": 4, "keep": 0, "seal": 0, "pass": 9, "end_turn": 9}.get(kind, 5)

    def _choice(self, view, legal, scorer, why: str) -> PolicyChoice:
        counts = _counts(view)
        scored = []
        for action in legal:
            scored.append((scorer(action, counts), self._priority(action), action))
        scored.sort(key=lambda item: (item[0], -item[1], item[2]), reverse=True)
        # Re-sort deterministically: best score, then priority, then action asc.
        best_score = scored[0][0]
        tied = [a for s, _, a in scored if s == best_score]
        tied.sort(key=lambda a: (self._priority(a), a))
        action = tied[0]
        return PolicyChoice(action, f"{self.name}: {why} (score={best_score})",
                            f"{self.name}-{self.seat}-{action}")

    def _special(self, view, legal, counts) -> Optional[PolicyChoice]:
        phase = view.get("phase")
        if phase == "keep":
            bp = _own_blueprint(view)
            def score(action: str, _c):
                card = self.catalog.get(action.split(":", 1)[1])
                if card is None:
                    return 0
                nxt = dict(counts)
                nxt[card.capability] = nxt.get(card.capability, 0) + 1
                return _distance(bp, counts) - _distance(bp, nxt)
            return self._choice(view, legal, score, "keep card advancing own blueprint most")
        if phase == "seal":
            bp = _own_blueprint(view)
            need_value = {c["type"]: int(c.get("value", 0))
                          for c in bp.get("conditions", []) if c.get("kind") == "need"}
            action = sorted(legal, key=lambda a: (-need_value.get(a.split(":", 1)[1], 0), a))[0]
            return PolicyChoice(action, f"{self.name}: seal own need capability", f"seal-{action}")
        if phase == "reveal":
            if "reveal" in legal and self._should_reveal(view, counts):
                return PolicyChoice("reveal", f"{self.name}: reveal at distance "
                                    f"{_distance(_own_blueprint(view), counts)}", "reveal")
            return PolicyChoice("pass", f"{self.name}: stay hidden", "pass")
        return None

    def _should_reveal(self, view, counts) -> bool:
        return _distance(_own_blueprint(view), counts) <= 3

    def __call__(self, view, legal) -> PolicyChoice:  # pragma: no cover - overridden
        return PolicyChoice(legal[0], self.name, self.name)


class RandomPolicy(_Policy):
    name = "random"

    def __call__(self, view, legal):
        action = self.rng.choice(list(legal))
        return PolicyChoice(action, "random: uniform legal choice", f"random-{action}")


class GreedyPolicy(_Policy):
    name = "greedy"

    def __call__(self, view, legal):
        counts = _counts(view)
        special = self._special(view, legal, counts)
        if special:
            return special
        bp = _own_blueprint(view)
        return self._choice(view, legal, lambda a, c: self._gain(bp, c, a),
                            "maximise own blueprint progress")


class OpportunisticPolicy(_Policy):
    name = "opportunistic"

    def _should_reveal(self, view, counts) -> bool:
        return _distance(_own_blueprint(view), counts) <= 2

    def __call__(self, view, legal):
        counts = _counts(view)
        special = self._special(view, legal, counts)
        if special:
            return special
        bp = _own_blueprint(view)
        rivals = _revealed_blueprints(view)

        def score(action, c):
            own = self._gain(bp, c, action)
            opp_help = sum(self._gain(r, c, action) for r in rivals)
            return (own * 10 - opp_help, own)
        return self._choice(view, legal, score, "own progress, avoid helping revealed rivals")


class BlockerPolicy(_Policy):
    name = "blocker"

    def __call__(self, view, legal):
        counts = _counts(view)
        special = self._special(view, legal, counts)
        if special:
            return special
        bp = _own_blueprint(view)
        rivals = _revealed_blueprints(view)
        threat = min((_distance(r, counts) for r in rivals), default=99)
        if rivals and threat <= 2:
            target = min(rivals, key=lambda r: _distance(r, counts))

            def score(action, c):
                return ((_distance(target, c) - _distance(target, self._after(c, action))) * 10
                        + self._gain(bp, c, action))
            return self._choice(view, legal, score, "block nearest revealed rival")
        return self._choice(view, legal, lambda a, c: self._gain(bp, c, a),
                            "no revealed threat: own progress")


class KingmakerPolicy(_Policy):
    name = "kingmaker"

    def __call__(self, view, legal):
        counts = _counts(view)
        special = self._special(view, legal, counts)
        if special:
            return special
        rivals = _revealed_blueprints(view)
        if not rivals:
            bp = _own_blueprint(view)
            return self._choice(view, legal, lambda a, c: self._gain(bp, c, a),
                                "kingmaker fallback: own progress")
        target = min(rivals, key=lambda r: _distance(r, counts))
        return self._choice(view, legal, lambda a, c: self._gain(target, c, a),
                            "stress policy: advance publicly leading rival")


class OmniscientBlockerPolicy(BlockerPolicy):
    name = "omniscient_blocker"
    knowledge = "omniscient"

    def __call__(self, view, legal):
        counts = _counts(view)
        special = self._special(view, legal, counts)
        if special:
            return special
        bp = _own_blueprint(view)
        rivals = [b for b in _all_blueprints(view) if b is not _own_blueprint(view)]
        # The debug view marks the viewer too; exclude only by identity of dict is
        # unreliable, so exclude the viewer's own blueprint id.
        own_id = _own_blueprint(view).get("id")
        rivals = [b for b in rivals if b.get("id") != own_id] or rivals
        if rivals:
            target = min(rivals, key=lambda r: _distance(r, counts))
            if _distance(target, counts) <= 3:
                return self._choice(
                    view, legal,
                    lambda a, c: ((_distance(target, c)
                                   - _distance(target, self._after(c, a))) * 10
                                  + self._gain(bp, c, a)),
                    "omniscient: block nearest hidden rival")
        return self._choice(view, legal, lambda a, c: self._gain(bp, c, a),
                            "omniscient fallback: own progress")


POLICIES: Dict[str, Any] = {
    "random": RandomPolicy,
    "greedy": GreedyPolicy,
    "opportunistic": OpportunisticPolicy,
    "blocker": BlockerPolicy,
    "kingmaker": KingmakerPolicy,
    "omniscient_blocker": OmniscientBlockerPolicy,
}
POLICY_NAMES = tuple(POLICIES)


def make_policy(name: str, seat: int, catalog: Mapping[str, Any], seed: int = 0) -> _Policy:
    try:
        cls = POLICIES[name]
    except KeyError:
        raise ValueError(f"unknown policy {name!r}; expected {sorted(POLICIES)}") from None
    return cls(seat, catalog, seed)


_CAP_LABEL = {c: c.replace("_", " ").title() for c in CAPABILITIES}


def _discard_by_type(view: Mapping[str, Any], catalog: Mapping[str, Any]) -> Dict[str, int]:
    """Public discard composition reconstructed from public events only."""
    counts: Dict[str, int] = {c: 0 for c in CAPABILITIES}
    if (view.get("config") or {}).get("removal_destination") == "owner_hand":
        return counts
    for event in view.get("events", []):
        action = str(event.get("action", ""))
        detail = event.get("detail") or {}
        card_id = detail.get("card_id")
        if card_id and (action.startswith("remove:") or action == "replace"
                        or action == "purge_member"):
            card = catalog.get(card_id)
            if card is not None:
                counts[card.capability] += 1
    return counts


def draw_odds(view: Mapping[str, Any], catalog: Mapping[str, Any]) -> Dict[str, Any]:
    """Estimate probability the next drawn card helps the viewer's blueprint.

    Uses only player-view information. Unseen copies include deck, opponents'
    hands and discards, so this is an estimate, not exact deck odds.
    """
    counts = _counts(view)
    bp = _own_blueprint(view)
    totals = {c: 0 for c in CAPABILITIES}
    for card in catalog.values():
        totals[card.capability] += 1
    discard = _discard_by_type(view, catalog)
    own_hand_caps: Counter = Counter()
    viewer = view.get("viewer")
    own_hand: List[str] = []
    opp_hand_count = 0
    for player in view.get("players", []):
        if player.get("id") == viewer:
            own_hand = list(player.get("hand") or [])
        else:
            opp_hand_count += int(player.get("hand_count", 0))
    for card_id in own_hand:
        card = catalog.get(card_id)
        if card is not None:
            own_hand_caps[card.capability] += 1
    helpful = 0
    for cap in CAPABILITIES:
        nxt = dict(counts)
        nxt[cap] += 1
        if _distance(bp, nxt) < _distance(bp, counts):
            helpful += max(0, totals[cap] - counts[cap] - own_hand_caps[cap] - discard[cap])
    deck_count = int(view.get("deck_count", 0))
    discard_count = int(view.get("discard_count", 0))
    total_unseen = deck_count + opp_hand_count + discard_count
    return {
        "probability": round(helpful / total_unseen, 3) if total_unseen else 0.0,
        "unseen_helpful_copies": helpful,
        "total_unseen": total_unseen,
        "deck_count": deck_count,
        "estimate": True,
    }


def rank_hints(view: Mapping[str, Any], legal: Iterable[str],
               catalog: Mapping[str, Any], limit: int = 3) -> Dict[str, Any]:
    """Top legal actions by own-blueprint distance reduction, with reasons."""
    counts = _counts(view)
    bp = _own_blueprint(view)
    distance = _distance(bp, counts)
    helper = GreedyPolicy(int(view.get("viewer", 0)), catalog)
    scored = []
    for action in legal:
        gain = helper._gain(bp, counts, action)
        parts = action.split(":")
        kind = parts[0]
        if kind == "place" and len(parts) == 2 and catalog.get(parts[1]) is not None:
            card = catalog[parts[1]]
            reason = f"Place {card.name} -> {_CAP_LABEL[card.capability]}: progress +{gain}"
        elif kind == "remove":
            reason = f"Remove 1 from {_CAP_LABEL[parts[1]]}: progress +{gain}"
        elif kind == "purge":
            reason = f"Purge {_CAP_LABEL[parts[1]]}: progress +{gain}"
        elif kind == "replace":
            reason = f"Replace in {_CAP_LABEL[parts[2]]}: progress +{gain}"
        elif kind == "reveal":
            reason = (f"Reveal now (distance {distance}): gain a bonus action but "
                    "expose your blueprint" if gain == 0 else f"Reveal: progress +{gain}")
        elif kind == "keep":
            reason = "Keep this drawn card"
        elif kind == "seal":
            reason = f"Seal {_CAP_LABEL[parts[1]]} against other players"
        else:
            reason = f"{kind}: progress +{gain}"
        scored.append({"action": action, "gain": gain, "reason": reason})
    if "reveal" in legal:
        scored.sort(key=lambda h: (h["action"] != "reveal" if distance <= 2 else True,
                                   -h["gain"], h["action"]))
        if distance > 2:
            scored.sort(key=lambda h: ({"pass": 0, "reveal": 1}.get(h["action"], 2),
                                       -h["gain"], h["action"]))
    else:
        scored.sort(key=lambda h: (-h["gain"], helper._priority(h["action"]), h["action"]))
    return {"distance": distance, "hints": scored[:limit], "odds": draw_odds(view, catalog)}
