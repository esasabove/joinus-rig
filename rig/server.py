#!/usr/bin/env python3
"""JoinUs simulation/debugging rig server (loopback only).

The browser never implements rules or policies: it renders player views from
this server, which owns the authoritative engine in simulation/engine.py.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from simulation.engine import (  # noqa: E402
    Config, PolicyChoice, advance_turn, apply_action, get_debug_view,
    get_player_view, legal_actions, load_blueprints, load_cards, new_game,
)
from simulation.policies import make_policy, rank_hints  # noqa: E402

LOCK = threading.Lock()
GAMES: dict = {}
DECISION_PHASES = {"main", "reveal", "keep", "seal"}


def _debug_allowed(handler) -> bool:
    """Omniscient views are loopback-only unless explicitly enabled.

    Codespaces forwards a loopback port behind GitHub auth, so loopback stays
    allowed there. On a public host (non-loopback bind) the debug endpoint is
    refused unless JOINUS_ALLOW_DEBUG=1 is set by the operator.
    """
    if os.environ.get("JOINUS_ALLOW_DEBUG") == "1":
        return True
    bound = str(handler.server.server_address[0])
    return bound in ("127.0.0.1", "::1", "localhost")


def _view(game, viewer=None, debug=False):
    if debug:
        return get_debug_view(game)
    return get_player_view(game, game.seat if viewer is None else viewer)


def _payload(rec, debug=False):
    game = rec["game"]
    legal = list(legal_actions(game, game.seat)) if game.outcome is None else []
    return {
        "game_id": rec["id"],
        "view": _view(game, debug=debug),
        "legal": legal,
        "current_seat": game.seat,
        "current_is_human": game.seat in rec["humans"],
        "paused_human": game.outcome is None and game.seat in rec["humans"]
        and game.phase in DECISION_PHASES,
        "debug": debug,
        "outcome": game.outcome.to_dict() if game.outcome else None,
    }


def _step_once(rec) -> bool:
    """Make one agent decision or turn advance. False when paused at a human."""
    game = rec["game"]
    if game.outcome is not None:
        return False
    if game.phase in ("ready", "end"):
        advance_turn(game)
        return True
    if game.seat in rec["humans"] and game.phase in DECISION_PHASES:
        return False
    legal = legal_actions(game, game.seat)
    if not legal:
        raise RuntimeError(f"no legal action in phase {game.phase}")
    policy = rec["policies"][game.seat]
    view = get_debug_view(game) if policy.knowledge == "omniscient" \
        else get_player_view(game, game.seat)
    raw = policy(view, legal)
    action = raw.action if isinstance(raw, PolicyChoice) else str(raw)
    reason = raw.reason if isinstance(raw, PolicyChoice) else ""
    apply_action(game, game.seat, action)
    if reason:
        game.events.append(game.events[-1].__class__(
            turn=game.turn, player=game.seat, action="policy_rationale",
            phase=game.phase, public_effect="Policy rationale recorded",
            hidden_effect="", detail={"_action": action, "_reason": reason},
            policy_rationale=reason))
    return True


def _run_until_human(rec, limit=100000):
    steps = 0
    while rec["game"].outcome is None and steps < limit:
        steps += 1
        if not _step_once(rec):
            break
    return _payload(rec)


def _new_game(body):
    cfg_data = dict(body.get("config") or {})
    allowed = {f for f in Config.__dataclass_fields__}  # type: ignore[attr-defined]
    unknown = set(cfg_data) - allowed
    if unknown:
        raise ValueError(f"unknown config keys: {sorted(unknown)}")
    config = Config(**cfg_data)
    seed = int(body.get("seed", 42))
    humans = body.get("humans") or [True] + [False] * (config.num_players - 1)
    policy_names = body.get("policies") or []
    defaults = ["greedy", "blocker", "opportunistic", "random", "greedy", "blocker"]
    game = new_game(config, seed)
    policies = []
    for seat in range(config.num_players):
        name = policy_names[seat] if seat < len(policy_names) else defaults[seat % len(defaults)]
        policies.append(make_policy(name, seat, game.catalog, seed))
    rec = {"id": uuid.uuid4().hex[:12], "game": game, "policies": policies,
           "humans": {i for i, h in enumerate(humans) if h}}
    GAMES[rec["id"]] = rec
    return rec


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, code, obj=None, body=None, ctype="application/json"):
        data = body if body is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def _err(self, exc):
        self._send(400, {"error": str(exc)})

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            index = Path(__file__).with_name("index.html")
            return self._send(200, body=index.read_bytes(), ctype="text/html; charset=utf-8")
        if parsed.path == "/favicon.ico":
            return self._send(204, body=b"")
        if parsed.path == "/api/catalog":
            return self._send(200, {"cards": load_cards(),
                                    "blueprints": load_blueprints()})
        if parsed.path == "/api/state":
            qs = parse_qs(parsed.query)
            rec = GAMES.get((qs.get("game") or [""])[0])
            if not rec:
                return self._send(404, {"error": "unknown game"})
            debug = (qs.get("debug") or ["0"])[0] == "1"
            if debug and not _debug_allowed(self):
                return self._send(403, {"error": "omniscient debug view is loopback-only; set JOINUS_ALLOW_DEBUG=1"})
            viewer = qs.get("viewer", [None])[0]
            with LOCK:
                game = rec["game"]
                if debug:
                    payload = _payload(rec, debug=True)
                else:
                    vid = game.seat if viewer is None else int(viewer)
                    payload = _payload(rec)
                    payload["view"] = get_player_view(game, vid)
            return self._send(200, payload)
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            body = self._body()
            with LOCK:
                if parsed.path == "/api/new":
                    rec = _new_game(body)
                    if body.get("paused"):
                        # Agent-only watching: start at the first turn and let
                        # Step/Run drive the game instead of finishing it.
                        if rec["game"].phase == "ready":
                            advance_turn(rec["game"])
                        return self._send(200, _payload(rec, debug=bool(body.get("debug")) and _debug_allowed(self)))
                    return self._send(200, _run_until_human(rec))
                rec = GAMES.get(body.get("game") or body.get("game_id") or "")
                if not rec:
                    return self._send(404, {"error": "unknown game"})
                game = rec["game"]
                if parsed.path == "/api/action":
                    if game.seat not in rec["humans"]:
                        return self._send(400, {"error": "current seat is not human"})
                    apply_action(game, game.seat, body.get("action", ""))
                    return self._send(200, _run_until_human(rec))
                if parsed.path == "/api/step":
                    _step_once(rec)
                    return self._send(200, _payload(rec, debug=bool(body.get("debug")) and _debug_allowed(self)))
                if parsed.path == "/api/hint":
                    legal = legal_actions(game, game.seat) if game.outcome is None else []
                    out = rank_hints(get_player_view(game, game.seat), legal, game.catalog)
                    return self._send(200, {"game_id": rec["id"],
                                            "current_seat": game.seat, **out})
                if parsed.path == "/api/run":
                    return self._send(200, _run_until_human(rec))
                return self._send(404, {"error": "not found"})
        except Exception as exc:  # noqa: BLE001 - rig API surfaces engine errors
            return self._err(exc)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    ap.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    args = ap.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"JoinUs rig: http://{args.host}:{args.port}/")
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
