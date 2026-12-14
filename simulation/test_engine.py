"""Phase 1 unit tests for the JoinUs rules engine. Standard-library unittest."""

import copy
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from simulation import engine as E
from simulation.engine import (
    Board,
    BoardCard,
    Blueprint,
    Card,
    Condition,
    Config,
    ConfigError,
    IllegalActionError,
    IllegalTransitionError,
    PolicyChoice,
    Result,
    SimulationResult,
    assert_invariants,
    advance_turn,
    apply_action,
    blueprint_distance,
    blueprint_met,
    condition_distance,
    condition_met,
    continuation_key,
    get_debug_view,
    get_player_view,
    legal_actions,
    new_game,
    pile_counts,
    simulate_game,
    validate_config,
)


def json_key(obj):
    return json.dumps(obj, sort_keys=True, default=str)


def catalog(n=42, keywords=None):
    keywords = keywords or {}
    return [Card(id=f"c{i}", name=f"CARD {i}",
                 capability=E.CAPABILITIES[i % len(E.CAPABILITIES)],
                 keyword=keywords.get(f"c{i}", ""))
            for i in range(n)]


def card_id_of(cap, cards, index=0):
    return [c.id for c in cards if c.capability == cap][index]


def set_zones(game, piles=None, hands=None):
    """Put every catalog card in exactly one zone, with caller-chosen piles/hands."""
    piles = piles or {}
    hands = hands or {}
    game.board = Board()
    used = set()
    for cap, ids in piles.items():
        game.board.piles[cap] = [BoardCard(cid, 0) for cid in ids]
        used.update(ids)
    for player in game.players:
        player.hand = []
    for seat, ids in hands.items():
        game.players[seat].hand = list(ids)
        used.update(ids)
    game.deck = [cid for cid in game.catalog if cid not in used]
    game.pending_keep = []
    game.outcome = None
    assert not E.check_invariants(game)
    return game


def manual_turn(game, seat=0, actions=1):
    game.turn = 1
    game.seat = seat
    game.phase = E.PHASE_MAIN
    game.actions_remaining = actions
    game.bonus_place_remaining = 0
    game.recruit_granted_this_turn = 0
    game.forced_bind = None
    return game


def finish_turn(game):
    """Pass through any remaining optional phases, then end and advance."""
    guard = 0
    while game.phase not in (E.PHASE_END, E.PHASE_FINISHED) and game.outcome is None:
        guard += 1
        if guard > 20:
            raise AssertionError("turn did not reach end")
        options = legal_actions(game, game.seat)
        apply_action(game, game.seat, "pass" if "pass" in options else options[0])
    if game.phase == E.PHASE_END:
        apply_action(game, game.seat, "end_turn")
        advance_turn(game)


def pass_policy(_view, legal):
    return "pass" if "pass" in legal else legal[0]


def place_policy(_view, legal):
    for action in legal:
        if action.startswith("place:"):
            return action
    return "pass" if "pass" in legal else legal[0]


def reveal_keep_policy(_view, legal):
    for action in legal:
        if action.startswith("keep:"):
            return action
    if "reveal" in legal:
        return "reveal"
    return "pass" if "pass" in legal else legal[0]


def integer_values(obj):
    """All integers in a serialized structure (for seed-leak checks)."""
    if isinstance(obj, bool):
        return []
    if isinstance(obj, int):
        return [obj]
    if isinstance(obj, dict):
        return [x for value in obj.values() for x in integer_values(value)]
    if isinstance(obj, (list, tuple)):
        return [x for value in obj for x in integer_values(value)]
    return []


class EngineBase(unittest.TestCase):
    def setUp(self):
        self.cards = catalog()
        self.bps = [
            Blueprint("need_bp", "Need BP", (
                Condition("need", "social_pressure", 1),
                Condition("need", "publicity", 1),
            )),
            Blueprint("refuse_bp", "Refuse BP", (
                Condition("need", "social_pressure", 1),
                Condition("need", "publicity", 1),
                Condition("refuse", "physical_control"),
            )),
            Blueprint("impossible", "Impossible", (
                Condition("need", "social_pressure", 99),
            )),
        ]
        self.config = Config(num_players=2, hand_size=3, clock=3,
                             cards_path=None, blueprints_path=None)
        self.game = new_game(self.config, 7, self.cards, self.bps)
        for player in self.game.players:
            player.blueprint_id = "impossible"
        assert_invariants(self.game)


class TestInfrastructure(EngineBase):
    def test_canonical_config_and_compat_validation(self):
        cfg = Config()
        self.assertEqual(cfg.starting_cult, "empty")
        self.assertEqual(cfg.victory_check, "start_of_turn")
        self.assertEqual(cfg.refusal_completion, "purge")
        self.assertTrue(cfg.purge_same_turn_win)
        self.assertEqual(cfg.reveal_trigger, "positive_condition_met")
        self.assertEqual(cfg.member_effects, "none")
        self.assertEqual(cfg.capability_model, "fixed")
        self.assertEqual(cfg.timeout_outcome, "draw")
        self.assertEqual(cfg.max_turns, 48)
        self.assertEqual(validate_config(cfg), [])

    def test_explicit_data_loading(self):
        card_dicts = [
            {"id": "lovebomber", "name": "THE LOVEBOMBER",
             "capability": "social_pressure", "keyword": "recruit",
             "leader_text": "l", "member_text": "m"},
            {"id": "book", "name": "BOOK", "capability": "thought_reform",
             "keyword": ""},
        ]
        bp_dicts = [{
            "id": "north_star", "name": "North Star",
            "conditions": [
                {"kind": "need", "type": "social_pressure", "value": 2},
                {"kind": "outnumber", "type_a": "social_pressure",
                 "type_b": "leadership", "gap": 1},
                {"kind": "refuse", "type": "physical_control"},
            ],
            "reveal_power": "extra_action",
        }, {
            "id": "other", "name": "Other",
            "conditions": [{"kind": "need", "type": "publicity", "value": 1}],
            "reveal_power": "extra_action",
        }]
        with tempfile.TemporaryDirectory() as tmp:
            cards_path = Path(tmp) / "cards.json"
            bps_path = Path(tmp) / "blueprints.json"
            cards_path.write_text(json.dumps({"cards": card_dicts}), encoding="utf-8")
            bps_path.write_text(json.dumps({"blueprints": bp_dicts}), encoding="utf-8")
            cfg = Config(num_players=2, hand_size=1,
                         cards_path=str(cards_path), blueprints_path=str(bps_path))
            game = new_game(cfg, 1)
        self.assertEqual(set(game.catalog), {"lovebomber", "book"})
        self.assertEqual(game.catalog["lovebomber"].capability, "social_pressure")
        conds = game.blueprints["north_star"].conditions
        self.assertEqual([c.kind for c in conds], ["need", "outnumber", "refuse"])
        self.assertEqual(conds[1].gap, 1)
        assert_invariants(game)

    def test_default_data_files_load(self):
        cards_path = Path(E.DEFAULT_CARDS_PATH)
        bps_path = Path(E.DEFAULT_BLUEPRINTS_PATH)
        if not (cards_path.exists() and bps_path.exists()):
            self.skipTest("card-data agent has not written simulation/data yet")
        game = new_game(Config(num_players=4, hand_size=5), 99)
        self.assertEqual(len(game.catalog), 84)
        self.assertEqual(len(game.blueprints), 9)
        self.assertIn("north_star", game.blueprints)
        self.assertEqual([c.id for c in game.players], [0, 1, 2, 3])
        assert_invariants(game)

    def test_empty_start_and_seeded_control(self):
        self.assertTrue(all(not p for p in self.game.board.piles.values()))
        seeded = new_game(Config(num_players=2, hand_size=2,
                                 starting_cult="seeded_one_each"),
                          7, self.cards, self.bps)
        counts = {cap: len(seeded.board.piles[cap]) for cap in E.CAPABILITIES}
        self.assertEqual(set(counts.values()), {1})
        assert_invariants(seeded)

    def test_deterministic_replay(self):
        cfg = Config(num_players=3, hand_size=4, clock=4)
        a = new_game(cfg, 123, self.cards, self.bps)
        b = new_game(cfg, 123, self.cards, self.bps)
        self.assertEqual(json_key(get_debug_view(a)), json_key(get_debug_view(b)))
        self.assertEqual(json_key([e.to_dict(True) for e in a.events]),
                         json_key([e.to_dict(True) for e in b.events]))
        ra = simulate_game(cfg, 123, pass_policy, self.cards, self.bps)
        rb = simulate_game(cfg, 123, pass_policy, self.cards, self.bps)
        self.assertEqual(json_key(ra.to_debug_dict()), json_key(rb.to_debug_dict()))
        self.assertEqual(ra.outcome, rb.outcome)


class TestConditions(EngineBase):
    def test_need_outnumber_refuse_and_distance(self):
        counts = {"social_pressure": 4, "leadership": 2,
                  "physical_control": 1, "publicity": 0}
        self.assertTrue(condition_met(Condition("need", "social_pressure", 4), counts))
        self.assertFalse(condition_met(Condition("need", "social_pressure", 5), counts))
        self.assertTrue(condition_met(
            Condition("outnumber", type_a="social_pressure", type_b="leadership", gap=2),
            counts))
        self.assertFalse(condition_met(
            Condition("outnumber", type_a="social_pressure", type_b="leadership", gap=3),
            counts))
        self.assertFalse(condition_met(Condition("refuse", "physical_control"), counts))
        self.assertTrue(condition_met(Condition("refuse", "publicity"), counts))
        self.assertEqual(condition_distance(
            Condition("need", "social_pressure", 6), counts), 2)
        self.assertEqual(condition_distance(
            Condition("outnumber", type_a="social_pressure",
                      type_b="leadership", gap=3), counts), 1)
        self.assertEqual(condition_distance(
            Condition("refuse", "physical_control"), counts), 1)
        bp = Blueprint("x", "X", (
            Condition("need", "social_pressure", 6),
            Condition("outnumber", type_a="social_pressure",
                      type_b="leadership", gap=3),
            Condition("refuse", "physical_control"),
        ))
        self.assertFalse(blueprint_met(bp, counts))
        self.assertEqual(blueprint_distance(bp, counts), 4)
        self.assertEqual(counts["social_pressure"], 4)  # evaluator is pure

    def test_positive_condition_definition(self):
        game = self.game
        game.players[0].blueprint_id = "need_bp"
        set_zones(game, piles={"social_pressure": [card_id_of("social_pressure", self.cards)]})
        self.assertTrue(E._reveal_eligible(game, 0))  # one true NEED
        set_zones(game, piles={"physical_control": [card_id_of("physical_control", self.cards)]})
        # REFUSE true but no positive line: not eligible.
        game.players[0].blueprint_id = "refuse_bp"
        self.assertFalse(E._reveal_eligible(game, 0))

    def test_one_condition_short_is_exactly_two_true(self):
        cfg = Config(num_players=2, reveal_trigger="one_condition_short",
                     victory_check="end_of_turn")
        game = new_game(cfg, 3, self.cards, self.bps)
        game.players[0].blueprint_id = "refuse_bp"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "publicity": [card_id_of("publicity", self.cards)],
        })  # two true, refuse true -> 3 true
        self.assertFalse(E._reveal_eligible(game, 0))
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
        })  # need1 true, need2 false, refuse true -> exactly two true
        self.assertTrue(E._reveal_eligible(game, 0))


class TestVictoryTiming(EngineBase):
    def test_start_check_before_draw_and_only_active_player(self):
        game = self.game
        game.players[1].blueprint_id = "need_bp"
        soc = card_id_of("social_pressure", self.cards)
        pub = card_id_of("publicity", self.cards)
        set_zones(game, piles={"social_pressure": [soc], "publicity": [pub]})
        advance_turn(game)  # seat 0, impossible blueprint -> no win
        self.assertIsNone(game.outcome)
        game.phase = E.PHASE_END
        advance_turn(game)  # seat 1: satisfied at start
        self.assertEqual(game.outcome.kind, "victory")
        self.assertEqual(game.outcome.winners, (1,))
        self.assertEqual(game.outcome.reason, "start_of_turn")
        self.assertEqual(game.outcome.turn, 2)
        self.assertIn("victory", [e.action for e in game.events])
        self.assertNotIn("draw", [e.action for e in game.events][-1:])

    def test_end_check_after_all_actions_and_effects(self):
        cfg = Config(num_players=2, hand_size=3, victory_check="end_of_turn")
        game = new_game(cfg, 11, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        pub = card_id_of("publicity", self.cards)
        soc = card_id_of("social_pressure", self.cards, 1)
        set_zones(game, piles={"publicity": [pub]}, hands={0: [soc]})
        advance_turn(game)
        self.assertIsNone(game.outcome)
        apply_action(game, 0, f"place:{soc}")
        finish_turn(game)
        self.assertEqual(game.outcome.kind, "victory")
        self.assertEqual(game.outcome.reason, "end_of_turn")

    def test_both_checks_configurable(self):
        cfg = Config(num_players=2, victory_check="both")
        game = new_game(cfg, 5, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "publicity": [card_id_of("publicity", self.cards)],
        })
        advance_turn(game)
        self.assertEqual(game.outcome.reason, "start_of_turn")

    def test_purge_rescues_refuse_same_turn(self):
        cfg = Config(num_players=2)
        game = new_game(cfg, 5, self.cards, self.bps)
        game.players[0].blueprint_id = "refuse_bp"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "publicity": [card_id_of("publicity", self.cards)],
            "physical_control": [card_id_of("physical_control", self.cards)],
        })
        advance_turn(game)
        self.assertIsNone(game.outcome)
        options = legal_actions(game, 0)
        self.assertIn("purge:physical_control", options)
        apply_action(game, 0, "purge:physical_control")
        self.assertEqual(game.outcome.kind, "victory")
        self.assertEqual(game.outcome.reason, "post_purge")
        self.assertTrue(pile_counts(game)["physical_control"] == 0)

    def test_purge_can_wait_for_next_start_check(self):
        cfg = Config(num_players=2, purge_same_turn_win=False)
        game = new_game(cfg, 5, self.cards, self.bps)
        game.players[0].blueprint_id = "refuse_bp"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "publicity": [card_id_of("publicity", self.cards)],
            "physical_control": [card_id_of("physical_control", self.cards)],
        })
        advance_turn(game)
        apply_action(game, 0, "purge:physical_control")
        self.assertIsNone(game.outcome)
        finish_turn(game)  # seat 1
        self.assertIsNone(game.outcome)
        finish_turn(game)  # seat 0 start check
        self.assertEqual(game.outcome.kind, "victory")
        self.assertEqual(game.outcome.reason, "start_of_turn")

    def test_purge_scope_height_and_partial(self):
        phys = [card_id_of("physical_control", self.cards, i) for i in range(4)]
        base = Config(num_players=2)
        game = new_game(base, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "refuse_bp"
        set_zones(game, piles={"physical_control": phys})
        manual_turn(game)
        self.assertIn("purge:physical_control", legal_actions(game, 0))
        cfg = Config(num_players=2, purge_scope="whole_pile_1_3")
        game2 = new_game(cfg, 1, self.cards, self.bps)
        game2.players[0].blueprint_id = "refuse_bp"
        set_zones(game2, piles={"physical_control": phys})
        manual_turn(game2)
        self.assertNotIn("purge:physical_control", legal_actions(game2, 0))
        cfg = Config(num_players=2, purge_scope="up_to_3_members")
        game3 = new_game(cfg, 1, self.cards, self.bps)
        game3.players[0].blueprint_id = "refuse_bp"
        set_zones(game3, piles={
            "physical_control": phys,
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "publicity": [card_id_of("publicity", self.cards)],
        })
        manual_turn(game3)
        options = legal_actions(game3, 0)
        self.assertIn("purge:physical_control:2", options)
        apply_action(game3, 0, "purge:physical_control:2")
        self.assertEqual(len(game3.board.piles["physical_control"]), 2)
        self.assertIsNone(game3.outcome)  # partial purge did not clear the REFUSE
        manual_turn(game3)
        self.assertIn("purge:physical_control:2", legal_actions(game3, 0))
        apply_action(game3, 0, "purge:physical_control:2")
        self.assertEqual(game3.outcome.reason, "post_purge")

    def test_recruit_bonus_pass_does_not_deadlock(self):
        recruit = card_id_of("social_pressure", self.cards)
        cfg = Config(num_players=2, member_effects="capped_recruit")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.catalog = dict(game.catalog)
        game.catalog[recruit] = Card(recruit, "RECRUITER", "social_pressure", "recruit")
        set_zones(game, hands={0: [recruit]})
        manual_turn(game)
        apply_action(game, 0, f"place:{recruit}")
        self.assertEqual(game.bonus_place_remaining, 1)
        self.assertEqual(legal_actions(game, 0), ("pass",))
        apply_action(game, 0, "pass")
        self.assertEqual(game.bonus_place_remaining, 0)
        self.assertNotEqual(game.phase, E.PHASE_MAIN)

    def test_attrition_mode_is_explicitly_diagnostic(self):
        cfg = Config(num_players=2, refusal_completion="attrition",
                     purge_same_turn_win=False,
                     labelled_diagnostic=True, diagnostic_note="diagnostic only")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "refuse_bp"
        set_zones(game, piles={"physical_control": [card_id_of("physical_control", self.cards)]})
        manual_turn(game)
        self.assertNotIn("purge:physical_control", legal_actions(game, 0))
        self.assertTrue(cfg.attrition_diagnostic)
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=2, refusal_completion="attrition"))


class TestActions(EngineBase):
    def test_place_remove_and_zone_conservation(self):
        game = self.game
        soc = card_id_of("social_pressure", self.cards)
        set_zones(game, hands={0: [soc]})
        manual_turn(game)
        apply_action(game, 0, f"place:{soc}")
        self.assertIn(soc, [e.card_id for e in game.board.piles["social_pressure"]])
        self.assertNotIn(soc, game.players[0].hand)
        assert_invariants(game)

    def test_owner_hand_return(self):
        cfg = Config(num_players=2, removal_destination="owner_hand")
        game = new_game(cfg, 1, self.cards, self.bps)
        soc = card_id_of("social_pressure", self.cards)
        set_zones(game, piles={"social_pressure": [soc]}, hands={})
        from dataclasses import replace
        game.board.piles["social_pressure"][0] = replace(
            game.board.piles["social_pressure"][0], owner=0)
        manual_turn(game, seat=1)
        self.assertIn("remove:social_pressure", legal_actions(game, 1))
        apply_action(game, 1, "remove:social_pressure")
        self.assertIn(soc, game.players[0].hand)
        self.assertEqual(game.board.discard, [])
        assert_invariants(game)

    def test_replace_variant(self):
        cfg = Config(num_players=2, removal_scope="replace_1_with_1")
        game = new_game(cfg, 1, self.cards, self.bps)
        old = card_id_of("social_pressure", self.cards)
        new = card_id_of("social_pressure", self.cards, 1)
        set_zones(game, piles={"social_pressure": [old]}, hands={0: [new]})
        manual_turn(game)
        self.assertIn(f"replace:{new}:social_pressure", legal_actions(game, 0))
        apply_action(game, 0, f"replace:{new}:social_pressure")
        self.assertEqual([e.card_id for e in game.board.piles["social_pressure"]], [new])
        assert_invariants(game)

    def test_invalid_action_and_transition_leave_state_unchanged(self):
        game = self.game
        soc = card_id_of("social_pressure", self.cards)
        set_zones(game, hands={0: [soc]})
        manual_turn(game)
        before = json_key(get_debug_view(game))
        with self.assertRaises(IllegalActionError):
            apply_action(game, 0, "place:not_a_card")
        self.assertEqual(before, json_key(get_debug_view(game)))
        with self.assertRaises(IllegalActionError):
            apply_action(game, 1, f"place:{soc}")  # wrong seat
        self.assertEqual(before, json_key(get_debug_view(game)))
        with self.assertRaises(IllegalTransitionError):
            advance_turn(game)  # turn not finished
        self.assertEqual(before, json_key(get_debug_view(game)))

    def test_permanent_first_member_and_dug_in_pile(self):
        cfg = Config(num_players=2, anchor_rule="permanent_first_member")
        game = new_game(cfg, 1, self.cards, self.bps)
        first = card_id_of("social_pressure", self.cards, 0)
        second = card_id_of("social_pressure", self.cards, 1)
        set_zones(game, hands={0: [first, second]})
        manual_turn(game, actions=2)
        apply_action(game, 0, f"place:{first}")
        apply_action(game, 0, f"place:{second}")
        game.phase = E.PHASE_MAIN
        game.actions_remaining = 1
        self.assertIn("remove:social_pressure", legal_actions(game, 0))
        apply_action(game, 0, "remove:social_pressure")
        self.assertEqual([e.card_id for e in game.board.piles["social_pressure"]], [first])
        game.phase = E.PHASE_MAIN
        game.actions_remaining = 1
        self.assertNotIn("remove:social_pressure", legal_actions(game, 0))
        assert_invariants(game)

        cfg = Config(num_players=2, anchor_rule="pile_5_plus_immovable")
        game = new_game(cfg, 1, self.cards, self.bps)
        phys = [card_id_of("physical_control", self.cards, i) for i in range(5)]
        set_zones(game, piles={"physical_control": phys})
        manual_turn(game)
        self.assertNotIn("remove:physical_control", legal_actions(game, 0))

    def test_anonymous_round_end_attribution(self):
        cfg = Config(num_players=2, placement_attribution="anonymous_round_end")
        game = new_game(cfg, 1, self.cards, self.bps)
        soc = card_id_of("social_pressure", self.cards)
        set_zones(game, hands={0: [soc]})
        advance_turn(game)
        apply_action(game, 0, f"place:{soc}")
        place_event = [e for e in game.events if e.action.startswith("place:")][-1]
        self.assertIsNone(place_event.player)
        finish_turn(game)  # seat 1
        finish_turn(game)  # round end -> attribution event
        self.assertTrue(any(e.action == "round_attribution" for e in game.events))
        self.assertIn("P1", [e.public_effect for e in game.events
                             if e.action == "round_attribution"][0])


class TestReveal(EngineBase):
    def test_extra_action_is_one_shot_and_not_chained(self):
        cfg = Config(num_players=2, victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        pub = card_id_of("publicity", self.cards)
        soc1 = card_id_of("social_pressure", self.cards, 0)
        soc2 = card_id_of("social_pressure", self.cards, 1)
        set_zones(game, piles={"publicity": [pub]}, hands={0: [soc1, soc2]})
        advance_turn(game)
        apply_action(game, 0, f"place:{soc1}")
        self.assertEqual(game.phase, E.PHASE_REVEAL)
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_MAIN)
        self.assertEqual(game.actions_remaining, 1)
        self.assertNotIn("reveal", legal_actions(game, 0))  # already revealed
        apply_action(game, 0, f"place:{soc2}")
        self.assertEqual(game.phase, E.PHASE_END)
        self.assertEqual(game.actions_remaining, 0)

    def test_draw2_keep1(self):
        cfg = Config(num_players=2, reveal_power="draw2_keep1",
                     victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        pub = card_id_of("publicity", self.cards)
        set_zones(game, piles={"publicity": [pub]})
        advance_turn(game)
        apply_action(game, 0, "pass")  # use basic action, reach reveal
        self.assertEqual(game.phase, E.PHASE_REVEAL)
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_KEEP)
        self.assertEqual(len(game.pending_keep), 2)
        chosen = game.pending_keep[0]
        apply_action(game, 0, f"keep:{chosen}")
        self.assertIn(chosen, game.players[0].hand)
        self.assertEqual(len(game.board.discard), 1)
        assert_invariants(game)

    def test_persistent_extra_action_on_later_turns(self):
        cfg = Config(num_players=2, victory_check="end_of_turn",
                     reveal_power="persistent_extra_action")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        pub = card_id_of("publicity", self.cards)
        set_zones(game, piles={"publicity": [pub]})
        advance_turn(game)
        apply_action(game, 0, "pass")
        apply_action(game, 0, "reveal")
        self.assertTrue(game.players[0].persistent_extra)
        finish_turn(game)  # seat 1
        finish_turn(game)  # seat 0 again
        self.assertEqual(game.seat, 0)
        self.assertEqual(game.actions_remaining, 2)

    def test_reveal_power_none_and_blueprint_override(self):
        cfg = Config(num_players=2, reveal_power="none", victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        pub = card_id_of("publicity", self.cards)
        set_zones(game, piles={"publicity": [pub]})
        advance_turn(game)
        apply_action(game, 0, "pass")
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_END)
        self.assertEqual(game.actions_remaining, 0)

        override = Blueprint("override", "O", (Condition("need", "social_pressure", 1),),
                             reveal_power="extra_action")
        other = Blueprint("other", "O2", (Condition("need", "publicity", 1),),
                          reveal_power="extra_action")
        cfg = Config(num_players=2, reveal_power="from_blueprint",
                     victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, [override, other])
        set_zones(game, piles={"social_pressure": [card_id_of("social_pressure", self.cards)]})
        advance_turn(game)
        apply_action(game, 0, "pass")
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_MAIN)

    def test_seal_department_blocks_other_players(self):
        cfg = Config(num_players=2, victory_check="end_of_turn",
                     reveal_power="seal_one_department")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        pub = card_id_of("publicity", self.cards)
        soc = card_id_of("social_pressure", self.cards)
        set_zones(game, piles={"publicity": [pub]}, hands={1: [soc]})
        advance_turn(game)
        apply_action(game, 0, "pass")
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_SEAL)
        apply_action(game, 0, "seal:social_pressure")
        manual_turn(game, seat=1)
        self.assertNotIn(f"place:{soc}", legal_actions(game, 1))


class TestMemberEffects(EngineBase):
    def test_protect_one_shot(self):
        keywords = {"c0": "PROTECT"}  # c0 = publicity; use social card instead
        soc = card_id_of("social_pressure", self.cards)
        keywords[soc] = "protect"
        cfg = Config(num_players=2, member_effects="one_shot_protect")
        game = new_game(cfg, 1, self.cards, self.bps, )
        game.catalog = {k: Card(v.id, v.name, v.capability,
                                keywords.get(k, v.keyword))
                        for k, v in game.catalog.items()}
        set_zones(game, hands={0: [soc]})
        manual_turn(game)
        apply_action(game, 0, f"place:{soc}")
        self.assertIn(soc, game.protected_cards)
        manual_turn(game, seat=1)
        apply_action(game, 1, "remove:social_pressure")
        self.assertEqual(len(game.board.piles["social_pressure"]), 1)
        self.assertNotIn(soc, game.protected_cards)
        manual_turn(game, seat=1)
        apply_action(game, 1, "remove:social_pressure")
        self.assertEqual(game.board.piles["social_pressure"], [])

    def test_recruit_cap_and_bind(self):
        recruits = [c.id for c in self.cards if c.capability == "social_pressure"][:2]
        keywords = {r: "recruit" for r in recruits}
        cfg = Config(num_players=2, member_effects="capped_recruit", recruit_cap=1)
        game = new_game(cfg, 1, self.cards, self.bps)
        game.catalog = {k: Card(v.id, v.name, v.capability,
                                keywords.get(k, v.keyword))
                        for k, v in game.catalog.items()}
        set_zones(game, hands={0: recruits})
        manual_turn(game, actions=1)
        apply_action(game, 0, f"place:{recruits[0]}")
        self.assertEqual(game.bonus_place_remaining, 1)
        apply_action(game, 0, f"place:{recruits[1]}")
        self.assertEqual(game.recruit_granted_this_turn, 1)
        self.assertEqual(game.bonus_place_remaining, 0)
        assert_invariants(game)

        bind_card = card_id_of("publicity", self.cards)
        bind_game = new_game(Config(num_players=2, member_effects="reworked_bind"),
                             1, self.cards, self.bps)
        bind_game.catalog = dict(bind_game.catalog)
        bind_game.catalog[bind_card] = Card(bind_card, "BINDER", "publicity", "bind")
        answer = card_id_of("publicity", self.cards, 1)
        set_zones(bind_game, hands={0: [bind_card], 1: [answer]})
        advance_turn(bind_game)
        apply_action(bind_game, 0, f"place:{bind_card}")
        finish_turn(bind_game)
        self.assertEqual(bind_game.seat, 1)
        self.assertEqual(bind_game.forced_bind, ("publicity", 0))
        self.assertEqual(legal_actions(bind_game, 1), (f"place:{answer}",))

    def test_legacy_convert_requires_movable_model(self):
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=2, member_effects="all_six_legacy"))
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=2, member_effects="all_six_legacy",
                                   influence="enabled", capability_model="fixed"))
        cfg = Config(num_players=2, member_effects="all_six_legacy",
                     influence="enabled", capability_model="movable",
                     convert_counting="current_department")
        game = new_game(cfg, 1, self.cards, self.bps)
        conv = card_id_of("social_pressure", self.cards)
        victim = card_id_of("publicity", self.cards)
        game.catalog = dict(game.catalog)
        game.catalog[conv] = Card(conv, "CONVERTER", "social_pressure", "convert")
        set_zones(game, piles={"publicity": [victim]}, hands={0: [conv]})
        manual_turn(game)
        before = pile_counts(game)["publicity"]
        apply_action(game, 0, f"place:{conv}")
        self.assertEqual(before, 1)
        self.assertEqual(pile_counts(game)["publicity"], 0)
        self.assertEqual(pile_counts(game)["social_pressure"], 2)
        assert_invariants(game)


class TestTimeoutAndPrivacy(EngineBase):
    def test_hard_cap_draw_and_termination(self):
        cfg = Config(num_players=2, clock=1, hand_size=0, timeout_outcome="draw")
        result = simulate_game(cfg, 42, pass_policy, self.cards, self.bps)
        self.assertEqual(result.outcome.kind, "draw")
        self.assertEqual(result.outcome.turn, 2)
        self.assertEqual(result.outcome.winners, ())
        self.assertFalse(any(e.action == "victory" for e in result.events))
        for seed in (1, 2, 3):
            r = simulate_game(cfg, seed, pass_policy, self.cards, self.bps)
            self.assertIsNotNone(r.outcome)

    def test_closest_blueprint_exact_distance_and_shared_tie(self):
        cfg = Config(num_players=2, clock=1, hand_size=0,
                     timeout_outcome="closest_blueprint")
        only_need = [self.bps[0], self.bps[1]]
        game = new_game(cfg, 1, self.cards, only_need)
        for player in game.players:
            player.blueprint_id = "need_bp"
        set_zones(game)
        self.assertEqual(blueprint_distance(
            game.blueprints["need_bp"], pile_counts(game)), 2)
        result = simulate_game(cfg, 1, pass_policy, self.cards, only_need)
        # Both players hold the same blueprint -> identical distance -> shared.
        self.assertEqual(result.outcome.kind, "closest_blueprint")
        self.assertTrue(result.outcome.shared)
        self.assertEqual(result.outcome.winners, (0, 1))
        self.assertFalse(result.outcome.is_victory)

    def test_player_view_hides_opponents_and_debug_only_data(self):
        game = self.game
        game.players[0].blueprint_id = "need_bp"
        game.players[1].blueprint_id = "refuse_bp"
        own = card_id_of("social_pressure", self.cards)
        hidden = card_id_of("physical_control", self.cards)
        set_zones(game, hands={0: [own], 1: [hidden]})
        view = get_player_view(game, 0)
        text = json_key(view)
        self.assertIn(own, text)
        self.assertIn("Need BP", text)
        self.assertNotIn(hidden, text)
        self.assertNotIn("Refuse BP", text)
        self.assertFalse(view["omniscient"])
        self.assertEqual(view["players"][1]["hand_count"], 1)
        self.assertNotIn("hand", view["players"][1])
        debug = get_debug_view(game)
        self.assertTrue(debug["omniscient"])
        self.assertIn(hidden, json_key(debug))
        self.assertIn("Refuse BP", json_key(debug))
        with self.assertRaises(ValueError):
            get_player_view(game, 99)
        self.assertFalse(hasattr(E, "get_view"))

    def test_continuation_key_includes_prng_and_exact_zones(self):
        game = self.game
        first = continuation_key(game)
        self.assertEqual(continuation_key(game)["digest"], first["digest"])
        for key in ("config", "turn", "round", "seat", "phase", "prng_state",
                    "board", "owners", "deck", "discard", "hands", "revealed",
                    "influence", "protected_cards", "permanent_cards",
                    "convert_overrides", "sealed_departments", "pending_binds",
                    "public_history"):
            self.assertIn(key, first["state"])
        self.assertNotIn("seed", first["state"])
        self.assertEqual(first["seed"], game.seed)
        self.assertEqual(len(first["state"]["prng_state"]), 3)
        advance_turn(game)
        self.assertNotEqual(continuation_key(game)["digest"], first["digest"])
        self.assertNotIn("policy_rationale", json_key(first["state"]))

    def test_per_seat_draws_and_deck_exhaustion(self):
        small = catalog(6)
        cfg = Config(num_players=2, hand_size=1, clock=3,
                     timeout_outcome="draw")
        result = simulate_game(cfg, 1, pass_policy, small, self.bps)
        self.assertEqual(sum(result.state.draws_by_seat.values()),
                         result.state.stats["draws"])
        self.assertIsNotNone(result.state.deck_exhaustion_turn)
        self.assertLessEqual(result.state.deck_exhaustion_turn, cfg.max_turns)
        self.assertIn("draws_by_seat", get_debug_view(result.state))
        self.assertIn("deck_exhaustion_turn", get_player_view(result.state, 0))

    def test_policy_rationale_is_debug_only(self):
        cfg = Config(num_players=2, clock=1, hand_size=0)
        result = simulate_game(
            cfg, 1,
            lambda _view, legal: PolicyChoice(
                "pass", "deliberately passing to test rationale", "tie-0"),
            self.cards, self.bps)
        debug_events = [e.to_dict(True) for e in result.events]
        player_events = get_player_view(result.state, 0)["events"]
        rationale = [e for e in debug_events if e["action"] == "policy_rationale"]
        self.assertTrue(rationale)
        self.assertIn("deliberately passing", rationale[0]["policy_rationale"])
        self.assertFalse(any("policy_rationale" in e for e in player_events))
        self.assertFalse(any("deliberately passing" in json_key(e) for e in player_events))


class TestAdversarialFixes(EngineBase):
    """Regressions for ENGINE-ADVERSARIAL-REVIEW.md against CONTRACT.md."""

    # BLOCKERS

    def test_public_view_and_events_never_expose_seed(self):
        seed = 987654321
        game = new_game(self.config, seed, self.cards, self.bps)
        view = get_player_view(game, 0)
        self.assertNotIn("seed", view)
        self.assertNotIn(str(seed), json_key(view))
        for event in game.events:
            safe = event.to_dict(include_debug=False)
            self.assertNotIn(str(seed), safe["public_effect"])
            self.assertNotIn(str(seed), json_key(safe["detail"]))
        # No integer in the public view is the seed, and the hidden deal
        # cannot be rebuilt from the public configuration alone.
        self.assertNotIn(seed, integer_values(view))
        self.assertIn("seed", get_debug_view(game))
        for candidate in set(integer_values(view)) | {0, 1, -1}:
            attempt = new_game(E.Config(**view["config"]), candidate,
                               self.cards, self.bps)
            self.assertNotEqual([p.hand for p in attempt.players],
                                [p.hand for p in game.players])

    def test_draw2_keep1_with_empty_deck_reaches_cap(self):
        cfg = Config(num_players=2, hand_size=0, clock=1,
                     reveal_trigger="any_time", reveal_power="draw2_keep1",
                     timeout_outcome="draw")
        result = simulate_game(cfg, 5, reveal_keep_policy, catalog(2), self.bps)
        self.assertEqual(result.outcome.kind, "draw")
        self.assertEqual(result.outcome.turn, 2)
        self.assertEqual(sum(1 for e in result.events
                             if e.action.startswith("keep:")), 1)

    def test_protect_blocks_purge_and_rechecks_victory(self):
        physical = card_id_of("physical_control", self.cards)
        game = new_game(Config(num_players=2), 5, self.cards, self.bps)
        game.players[0].blueprint_id = "refuse_bp"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "publicity": [card_id_of("publicity", self.cards)],
            "physical_control": [physical],
        })
        game.protected_cards.add(physical)
        advance_turn(game)
        apply_action(game, 0, "purge:physical_control")
        self.assertEqual([e.card_id for e in game.board.piles["physical_control"]],
                         [physical])
        self.assertNotIn(physical, game.protected_cards)
        self.assertNotIn(physical, game.board.discard)
        self.assertIsNone(game.outcome)
        self.assertIn("purge_blocked", [e.action for e in game.events])
        assert_invariants(game)

    def test_protect_blocks_convert_movement(self):
        cfg = Config(num_players=2, member_effects="all_six_legacy",
                     influence="enabled", capability_model="movable",
                     convert_counting="current_department")
        game = new_game(cfg, 1, self.cards, self.bps)
        conv = card_id_of("social_pressure", self.cards)
        victim = card_id_of("publicity", self.cards)
        game.catalog = dict(game.catalog)
        game.catalog[conv] = Card(conv, "CONVERTER", "social_pressure", "convert")
        set_zones(game, piles={"publicity": [victim]}, hands={0: [conv]})
        game.protected_cards.add(victim)
        manual_turn(game)
        apply_action(game, 0, f"place:{conv}")
        self.assertEqual([e.card_id for e in game.board.piles["publicity"]],
                         [victim])
        self.assertNotIn(victim, game.protected_cards)
        self.assertIn("protect_blocked", [e.action for e in game.events])
        assert_invariants(game)

    # HIGH

    def test_multiple_binds_void_and_capability_based_resolution(self):
        pub_bind = card_id_of("publicity", self.cards)
        soc_bind = card_id_of("social_pressure", self.cards)
        pub_answers = [card_id_of("publicity", self.cards, i) for i in (1, 2)]
        keywords = {pub_bind: "bind", soc_bind: "bind"}
        cfg = Config(num_players=2, member_effects="mixed_small_set",
                     reveal_trigger="any_time", victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.catalog = {k: Card(v.id, v.name, v.capability,
                                keywords.get(k, v.keyword))
                        for k, v in game.catalog.items()}
        set_zones(game, hands={0: [pub_bind, soc_bind], 1: pub_answers})
        manual_turn(game, actions=2)
        apply_action(game, 0, f"place:{pub_bind}")
        apply_action(game, 0, f"place:{soc_bind}")
        self.assertEqual(game.pending_binds[1], [("publicity", 0)])
        self.assertEqual(sum(1 for e in game.events
                             if e.action == "bind_void"), 1)
        finish_turn(game)
        self.assertEqual(game.seat, 1)
        self.assertEqual(game.forced_bind, ("publicity", 0))
        legal = legal_actions(game, 1)
        self.assertIn(f"place:{pub_answers[0]}", legal)
        self.assertIn(f"place:{pub_answers[1]}", legal)
        apply_action(game, 1, f"place:{pub_answers[1]}")
        self.assertIsNone(game.forced_bind)
        self.assertIn(pub_answers[1],
                      [e.card_id for e in game.board.piles["publicity"]])
        assert_invariants(game)

    def test_forced_bind_is_void_when_department_sealed(self):
        bind_card = card_id_of("social_pressure", self.cards)
        answer = card_id_of("social_pressure", self.cards, 1)
        cfg = Config(num_players=2, member_effects="reworked_bind",
                     reveal_power="seal_one_department",
                     reveal_trigger="any_time", victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.catalog = dict(game.catalog)
        game.catalog[bind_card] = Card(bind_card, "BINDER", "social_pressure", "bind")
        game.players[0].blueprint_id = "need_bp"
        set_zones(game, hands={0: [bind_card], 1: [answer]})
        advance_turn(game)
        apply_action(game, 0, f"place:{bind_card}")
        apply_action(game, 0, "reveal")
        apply_action(game, 0, "seal:social_pressure")
        finish_turn(game)
        self.assertEqual(game.seat, 1)
        self.assertIsNone(game.forced_bind)
        self.assertNotIn(f"place:{answer}", legal_actions(game, 1))
        self.assertTrue(any(e.action == "bind_void" for e in game.events))

    def test_bind_void_when_no_matching_card_after_draw(self):
        bind_card = card_id_of("publicity", self.cards)
        cfg = Config(num_players=2, member_effects="reworked_bind",
                     reveal_trigger="any_time")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.catalog = dict(game.catalog)
        game.catalog[bind_card] = Card(bind_card, "BINDER", "publicity", "bind")
        set_zones(game, hands={0: [bind_card]})
        for card_id in [c.id for c in self.cards
                        if c.capability == "publicity" and c.id != bind_card]:
            game.deck.remove(card_id)
            game.board.discard.append(card_id)
        assert_invariants(game)
        advance_turn(game)
        apply_action(game, 0, f"place:{bind_card}")
        finish_turn(game)
        self.assertIsNone(game.forced_bind)
        voids = [e for e in game.events if e.action == "bind_void"]
        self.assertTrue(voids)
        self.assertEqual(voids[-1].detail.get("reason"), "no_card")

    def test_replace_protected_target_does_not_place_substitute(self):
        cfg = Config(num_players=2, removal_scope="replace_1_with_1")
        game = new_game(cfg, 1, self.cards, self.bps)
        old = card_id_of("social_pressure", self.cards)
        new = card_id_of("social_pressure", self.cards, 1)
        set_zones(game, piles={"social_pressure": [old]}, hands={0: [new]})
        game.protected_cards.add(old)
        manual_turn(game)
        apply_action(game, 0, f"replace:{new}:social_pressure")
        self.assertEqual([e.card_id for e in game.board.piles["social_pressure"]],
                         [old])
        self.assertNotIn(old, game.protected_cards)
        self.assertIn(new, game.players[0].hand)
        assert_invariants(game)

    # MEDIUM

    def test_attrition_forbids_refuse_purge_and_post_purge_win(self):
        cfg = Config(num_players=2, refusal_completion="attrition",
                     purge_same_turn_win=False, labelled_diagnostic=True,
                     removal_scope="purge_whole_pile")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "refuse_bp"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "publicity": [card_id_of("publicity", self.cards)],
            "physical_control": [card_id_of("physical_control", self.cards)],
            "leadership": [card_id_of("leadership", self.cards)],
        })
        advance_turn(game)
        options = legal_actions(game, 0)
        self.assertNotIn("purge:physical_control", options)
        self.assertIn("purge:leadership", options)
        apply_action(game, 0, "purge:leadership")
        self.assertIsNone(game.outcome)
        self.assertFalse(any(e.action == "victory" for e in game.events))
        assert_invariants(game)
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=2,
                                   refusal_completion="attrition",
                                   purge_same_turn_win=True,
                                   labelled_diagnostic=True))
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=2,
                                   refusal_completion="attrition",
                                   purge_same_turn_win=False))

    def test_seeded_first_member_is_permanent_until_purge(self):
        cfg = Config(num_players=2, hand_size=2,
                     starting_cult="seeded_one_each",
                     anchor_rule="permanent_first_member",
                     removal_scope="purge_whole_pile")
        game = new_game(cfg, 7, self.cards, self.bps)
        first = game.board.piles["publicity"][0].card_id
        self.assertIn(first, game.permanent_cards)
        manual_turn(game)
        self.assertNotIn("remove:publicity", legal_actions(game, 0))
        self.assertIn("purge:publicity", legal_actions(game, 0))
        apply_action(game, 0, "purge:publicity")
        self.assertEqual(game.board.piles["publicity"], [])
        self.assertNotIn(first, game.permanent_cards)
        assert_invariants(game)

    def test_bind_and_keep_card_ids_are_debug_only(self):
        bind_card = card_id_of("publicity", self.cards)
        answer = card_id_of("publicity", self.cards, 1)
        bind_game = new_game(Config(num_players=2, member_effects="reworked_bind"),
                             1, self.cards, self.bps)
        bind_game.catalog = dict(bind_game.catalog)
        bind_game.catalog[bind_card] = Card(bind_card, "BINDER", "publicity", "bind")
        set_zones(bind_game, hands={0: [bind_card], 1: [answer]})
        advance_turn(bind_game)
        apply_action(bind_game, 0, f"place:{bind_card}")
        finish_turn(bind_game)
        self.assertEqual(bind_game.forced_bind, ("publicity", 0))
        for viewer in (0, 1):
            for event in get_player_view(bind_game, viewer)["events"]:
                self.assertNotIn(answer, json_key(event["detail"]))
                self.assertNotIn(answer, event["public_effect"])
        self.assertTrue(any(answer in json_key(e.to_dict(True))
                            for e in bind_game.events))

        cfg = Config(num_players=2, reveal_power="draw2_keep1",
                     victory_check="end_of_turn")
        keep_game = new_game(cfg, 1, self.cards, self.bps)
        keep_game.players[0].blueprint_id = "need_bp"
        set_zones(keep_game,
                  piles={"publicity": [card_id_of("publicity", self.cards)]})
        advance_turn(keep_game)
        apply_action(keep_game, 0, "pass")
        apply_action(keep_game, 0, "reveal")
        chosen = keep_game.pending_keep[0]
        apply_action(keep_game, 0, f"keep:{chosen}")
        for viewer in (0, 1):
            for event in get_player_view(keep_game, viewer)["events"]:
                self.assertNotIn(chosen, json_key(event["detail"]))
                self.assertNotIn(chosen, event["public_effect"])
        self.assertTrue(any(chosen in json_key(e.to_dict(True))
                            for e in keep_game.events))

    def test_anonymous_attribution_flushed_at_truncated_cap(self):
        cfg = Config(num_players=4, clock=1, turn_cap=6, hand_size=2,
                     placement_attribution="anonymous_round_end")
        bps = [Blueprint(f"b{i}", f"B{i}",
                         (Condition("need", "social_pressure", 99),),
                         reveal_power="extra_action") for i in range(4)]
        result = simulate_game(cfg, 3, place_policy, self.cards, bps)
        placements = [e for e in result.events if e.action.startswith("place:")]
        attributions = [e for e in result.events if e.action == "round_attribution"]
        self.assertGreater(len(placements), 0)
        placed = {e.detail["card_id"] for e in placements}
        attributed = {e.detail["card_id"] for e in attributions}
        self.assertTrue(placed <= attributed, f"missing {placed - attributed}")
        self.assertEqual(result.outcome.turn, 6)

    def test_anonymous_attribution_flushed_on_mid_round_victory(self):
        cfg = Config(num_players=4, placement_attribution="anonymous_round_end",
                     victory_check="start_of_turn", hand_size=0)
        bps = self.bps + [Blueprint(
            "fourth", "Fourth", (Condition("need", "leadership", 1),),
            reveal_power="extra_action")]
        game = new_game(cfg, 1, self.cards, bps)
        game.players[1].blueprint_id = "need_bp"
        soc = card_id_of("social_pressure", self.cards)
        pub = card_id_of("publicity", self.cards)
        set_zones(game, piles={"social_pressure": [soc], "publicity": [pub]})
        game.round_placements = [(0, soc, "social_pressure"),
                                 (3, pub, "publicity")]
        game.turn = 5
        game.seat = 0
        game.phase = E.PHASE_READY
        advance_turn(game)
        self.assertEqual(game.outcome.kind, "victory")
        self.assertEqual(game.outcome.reason, "start_of_turn")
        attributions = [e for e in game.events if e.action == "round_attribution"]
        self.assertEqual(len(attributions), 2)
        self.assertTrue(all("Round 2" in e.public_effect for e in attributions))
        self.assertEqual(game.round_placements, [])

    # LOW / API SAFETY

    def test_validate_config_loads_default_blueprints(self):
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=4,
                                   anchor_rule="permanent_first_member",
                                   purge_scope="up_to_3_members"))
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=4,
                                   anchor_rule="permanent_first_member",
                                   purge_scope="whole_pile_1_3"))
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=4,
                                   anchor_rule="pile_5_plus_immovable",
                                   purge_scope="whole_pile_1_3"))
        with self.assertRaises(ConfigError):
            new_game(Config(num_players=4,
                            anchor_rule="pile_5_plus_immovable",
                            purge_scope="whole_pile_1_3"),
                     1, self.cards, self.bps)
        # Other purge scopes can still reduce a 5+ pile, so they stay legal.
        for scope in ("whole_pile_any_height", "up_to_3_members"):
            self.assertEqual(validate_config(Config(
                num_players=4, anchor_rule="pile_5_plus_immovable",
                purge_scope=scope)), [])
        self.assertEqual(validate_config(Config(num_players=4)), [])

    def test_from_blueprint_reveal_powers_validated_before_setup(self):
        good = Blueprint("good", "G", (Condition("need", "social_pressure", 1),),
                         reveal_power="seal_one_department")
        bad = Blueprint("bad", "B", (Condition("need", "publicity", 1),),
                        reveal_power="bogus_power")
        cfg = Config(num_players=2, reveal_power="from_blueprint")
        self.assertEqual(validate_config(cfg, [good, self.bps[0]]), [])
        with self.assertRaises(ConfigError) as ctx:
            validate_config(cfg, [bad, self.bps[0]])
        self.assertIn("bad", str(ctx.exception))
        with self.assertRaises(ConfigError):
            new_game(cfg, 1, self.cards, [bad, self.bps[0]])

    def test_result_serialization_modes_are_explicit(self):
        cfg = Config(num_players=2, clock=1, hand_size=1)
        result = simulate_game(cfg, 1, pass_policy, self.cards, self.bps)
        public = result.to_dict()
        self.assertNotIn("view", public)
        self.assertNotIn("seed", json_key(public))
        self.assertEqual(public["outcome"], result.outcome.to_dict())
        self.assertFalse(any("hidden_effect" in e for e in public["events"]))
        player = result.to_player_dict(0)
        self.assertFalse(player["view"]["omniscient"])
        self.assertNotIn("seed", json_key(player))
        debug = result.to_debug_dict()
        self.assertIn("seed", json_key(debug))
        self.assertTrue(debug["view"]["omniscient"])

    def test_player_limits_and_threshold_retune_requirement(self):
        with self.assertRaises(ConfigError):
            Config(num_players=7)
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=3), self.bps[:2])
        with self.assertRaises(ConfigError):
            new_game(Config(num_players=3), 1, self.cards, self.bps[:2])
        with self.assertRaises(ConfigError):
            validate_config(Config(num_players=5))
        self.assertEqual(
            validate_config(Config(num_players=5,
                                   threshold_retune_pass="retune-2026-12")), [])

    def test_seal_targets_only_blueprint_capabilities(self):
        cfg = Config(num_players=2, reveal_power="seal_one_department",
                     victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        set_zones(game, piles={"publicity": [card_id_of("publicity", self.cards)]})
        advance_turn(game)
        apply_action(game, 0, "pass")
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_SEAL)
        options = legal_actions(game, 0)
        self.assertIn("seal:social_pressure", options)
        self.assertIn("seal:publicity", options)
        self.assertNotIn("seal:physical_control", options)
        with self.assertRaises(IllegalActionError):
            apply_action(game, 0, "seal:physical_control")


class TestReReviewFixes(EngineBase):
    """Regressions for ENGINE-ADVERSARIAL-REVIEW-2.md and contract review."""

    # HIGH — CONVERT vs anchors and seals

    def test_convert_cannot_move_permanent_first_member(self):
        cfg = Config(num_players=2, member_effects="all_six_legacy",
                     influence="enabled", capability_model="movable",
                     convert_counting="current_department",
                     anchor_rule="permanent_first_member")
        game = new_game(cfg, 1, self.cards, self.bps)
        conv = card_id_of("social_pressure", self.cards)
        victim = card_id_of("publicity", self.cards)
        game.catalog = dict(game.catalog)
        game.catalog[conv] = Card(conv, "CONVERTER", "social_pressure", "convert")
        set_zones(game, piles={"publicity": [victim]}, hands={0: [conv]})
        game.permanent_cards.add(victim)
        manual_turn(game)
        apply_action(game, 0, f"place:{conv}")
        self.assertEqual([e.card_id for e in game.board.piles["publicity"]],
                         [victim])
        self.assertIn(victim, game.permanent_cards)
        self.assertIn("convert_void", [e.action for e in game.events])
        assert_invariants(game)

    def test_convert_cannot_move_from_sealed_department(self):
        cfg = Config(num_players=2, member_effects="all_six_legacy",
                     influence="enabled", capability_model="movable",
                     convert_counting="current_department")
        game = new_game(cfg, 1, self.cards, self.bps)
        conv = card_id_of("social_pressure", self.cards)
        victim = card_id_of("publicity", self.cards)
        game.catalog = dict(game.catalog)
        game.catalog[conv] = Card(conv, "CONVERTER", "social_pressure", "convert")
        set_zones(game, piles={"publicity": [victim]}, hands={0: [conv]})
        game.sealed_departments["publicity"] = 1
        manual_turn(game)
        apply_action(game, 0, f"place:{conv}")
        self.assertEqual([e.card_id for e in game.board.piles["publicity"]],
                         [victim])
        self.assertIn("convert_void", [e.action for e in game.events])
        assert_invariants(game)

    # LOW — public state, metric fidelity, marker cleanup

    def test_player_view_exposes_public_timed_state(self):
        game = new_game(self.config, 1, self.cards, self.bps)
        game.protected_cards.add("c7")
        game.permanent_cards.add("c0")
        game.sealed_departments = {"publicity": 1}
        game.pending_binds = {1: [("social_pressure", 0)]}
        game.forced_bind = ("publicity", 1)
        view = get_player_view(game, 0)
        debug = get_debug_view(game)
        for key in ("protected_cards", "permanent_cards", "sealed_departments",
                    "pending_binds", "forced_bind"):
            self.assertEqual(json_key(view[key]), json_key(debug[key]))
        self.assertFalse(view["omniscient"])
        self.assertNotIn("seed", json_key(view))
        self.assertNotIn("deck", view)
        self.assertNotIn("hand", view["players"][1])

    def test_pending_keep_is_private_to_active_player(self):
        cfg = Config(num_players=2, reveal_trigger="any_time",
                     reveal_power="draw2_keep1", victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, self.bps)
        advance_turn(game)
        apply_action(game, 0, "pass")
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_KEEP)
        self.assertEqual(len(game.pending_keep), 2)
        chosen = game.pending_keep[0]
        own = get_player_view(game, 0)
        other = get_player_view(game, 1)
        self.assertEqual(own["pending_keep"], game.pending_keep)
        self.assertNotIn("pending_keep", other)
        self.assertNotIn(chosen, json_key(other))
        apply_action(game, 0, f"keep:{chosen}")
        self.assertNotIn("pending_keep", get_player_view(game, 0))

    def test_continuation_digest_ignores_seed_label(self):
        game = new_game(self.config, 111, self.cards, self.bps)
        clone = copy.deepcopy(game)
        clone.seed = 999
        first = continuation_key(game)
        second = continuation_key(clone)
        self.assertEqual(first["digest"], second["digest"])
        self.assertEqual(first["seed"], 111)
        self.assertEqual(second["seed"], 999)

    def test_continuation_key_tracks_config_owners_and_markers(self):
        game = self.game
        set_zones(game, piles={"social_pressure": [
            card_id_of("social_pressure", self.cards)]})
        base = continuation_key(game)["digest"]
        changed_config = copy.deepcopy(game)
        changed_config.config = replace(game.config,
                                        clock=game.config.clock + 1)
        self.assertNotEqual(continuation_key(changed_config)["digest"], base)
        changed_owner = copy.deepcopy(game)
        cap = "social_pressure"
        card_id = changed_owner.board.piles[cap][0].card_id
        changed_owner.board.piles[cap][0] = E.BoardCard(card_id, 1)
        self.assertNotEqual(continuation_key(changed_owner)["digest"], base)
        changed_marker = copy.deepcopy(game)
        changed_marker.convert_overrides[card_id] = cap
        self.assertNotEqual(continuation_key(changed_marker)["digest"], base)

    def test_post_purge_win_counts_the_action(self):
        cfg = Config(num_players=2)
        game = new_game(cfg, 5, self.cards, self.bps)
        game.players[0].blueprint_id = "refuse_bp"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "publicity": [card_id_of("publicity", self.cards)],
            "physical_control": [card_id_of("physical_control", self.cards)],
        })
        advance_turn(game)
        self.assertEqual(game.stats["actions"], 0)
        apply_action(game, 0, "purge:physical_control")
        self.assertEqual(game.outcome.reason, "post_purge")
        self.assertEqual(game.stats["actions"], 1)

    def test_convert_override_cleared_when_card_leaves_board(self):
        cfg = Config(num_players=2, member_effects="all_six_legacy",
                     influence="enabled", capability_model="movable",
                     convert_counting="printed_capability")
        game = new_game(cfg, 1, self.cards, self.bps)
        conv = card_id_of("social_pressure", self.cards)
        victim = card_id_of("publicity", self.cards)
        game.catalog = dict(game.catalog)
        game.catalog[conv] = Card(conv, "CONVERTER", "social_pressure", "convert")
        set_zones(game, piles={"publicity": [victim]}, hands={0: [conv]})
        manual_turn(game)
        apply_action(game, 0, f"place:{conv}")
        self.assertIn(victim, game.convert_overrides)
        game.players[1].influence = cfg.influence_pull_cost
        manual_turn(game, seat=1)
        apply_action(game, 1, "remove:social_pressure")
        self.assertNotIn(victim, game.convert_overrides)
        self.assertNotIn(victim, game.protected_cards)
        self.assertNotIn(victim, game.permanent_cards)
        assert_invariants(game)

        purge_game = new_game(Config(num_players=2,
                                     removal_scope="purge_whole_pile"),
                              1, self.cards, self.bps)
        purged = card_id_of("physical_control", self.cards)
        set_zones(purge_game, piles={"physical_control": [purged]})
        purge_game.convert_overrides[purged] = "physical_control"
        manual_turn(purge_game)
        apply_action(purge_game, 0, "purge:physical_control")
        self.assertNotIn(purged, purge_game.convert_overrides)
        self.assertNotIn(purged, purge_game.permanent_cards)
        assert_invariants(purge_game)

    # Seal cannot overwrite, and an exhausted target set finishes cleanly

    def test_seal_cannot_overwrite_existing_seal(self):
        cfg = Config(num_players=2, reveal_power="seal_one_department",
                     victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].blueprint_id = "need_bp"
        set_zones(game, piles={"publicity": [card_id_of("publicity", self.cards)]})
        game.sealed_departments["social_pressure"] = 1
        advance_turn(game)
        apply_action(game, 0, "pass")
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_SEAL)
        options = legal_actions(game, 0)
        self.assertNotIn("seal:social_pressure", options)
        self.assertIn("seal:publicity", options)
        with self.assertRaises(IllegalActionError):
            apply_action(game, 0, "seal:social_pressure")
        apply_action(game, 0, "seal:publicity")
        self.assertEqual(game.sealed_departments,
                         {"social_pressure": 1, "publicity": 0})

    def test_seal_with_no_legal_target_finishes_reveal(self):
        cfg = Config(num_players=2, reveal_power="seal_one_department",
                     victory_check="end_of_turn")
        single = Blueprint("single", "Single",
                           (Condition("need", "social_pressure", 1),))
        game = new_game(cfg, 1, self.cards, [single, self.bps[1]])
        game.players[0].blueprint_id = "single"
        game.sealed_departments["social_pressure"] = 1
        set_zones(game, piles={"social_pressure": [
            card_id_of("social_pressure", self.cards)]})
        advance_turn(game)
        apply_action(game, 0, "pass")
        apply_action(game, 0, "reveal")
        self.assertEqual(game.phase, E.PHASE_END)
        self.assertEqual(game.sealed_departments, {"social_pressure": 1})
        finish_turn(game)


class TestFinalFindings(EngineBase):
    """Regressions for ENGINE-ADVERSARIAL-REVIEW-3.md."""

    def test_wait_until_next_start_rejects_end_and_both_checks(self):
        for check in ("end_of_turn", "both"):
            cfg = Config(num_players=2, purge_same_turn_win=False,
                         victory_check=check)
            with self.assertRaises(ConfigError):
                validate_config(cfg)
            with self.assertRaises(ConfigError):
                new_game(cfg, 1, self.cards, self.bps)
        self.assertEqual(validate_config(Config(
            num_players=2, purge_same_turn_win=False,
            victory_check="start_of_turn")), [])

    def test_general_purge_does_not_get_special_post_purge_win(self):
        bp = Blueprint("out", "Out", (
            Condition("outnumber", type_a="social_pressure",
                      type_b="leadership", gap=1),
            Condition("need", "physical_control", 1),
        ))
        cfg = Config(num_players=2, removal_scope="purge_whole_pile",
                     purge_same_turn_win=True, victory_check="start_of_turn")
        game = new_game(cfg, 1, self.cards, [bp, self.bps[1]])
        game.players[0].blueprint_id = "out"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "leadership": [card_id_of("leadership", self.cards)],
            "physical_control": [card_id_of("physical_control", self.cards)],
        })
        advance_turn(game)
        self.assertIsNone(game.outcome)
        self.assertIn("purge:leadership", legal_actions(game, 0))
        apply_action(game, 0, "purge:leadership")
        self.assertIsNone(game.outcome)
        self.assertFalse(any(e.action == "victory" for e in game.events))
        assert_invariants(game)

        # An end-of-turn boundary may still win normally on the purge turn.
        cfg = replace(cfg, victory_check="end_of_turn")
        game = new_game(cfg, 1, self.cards, [bp, self.bps[1]])
        game.players[0].blueprint_id = "out"
        set_zones(game, piles={
            "social_pressure": [card_id_of("social_pressure", self.cards)],
            "leadership": [card_id_of("leadership", self.cards)],
            "physical_control": [card_id_of("physical_control", self.cards)],
        })
        advance_turn(game)
        apply_action(game, 0, "purge:leadership")
        self.assertIsNone(game.outcome)
        finish_turn(game)
        self.assertEqual(game.outcome.kind, "victory")
        self.assertEqual(game.outcome.reason, "end_of_turn")

    def test_draw_ability_drawn_card_id_is_debug_only(self):
        cfg = Config(num_players=2, member_effects="all_six_legacy",
                     influence="enabled", capability_model="movable",
                     convert_counting="current_department")
        game = new_game(cfg, 1, self.cards, self.bps)
        drawer = card_id_of("social_pressure", self.cards)
        drawn = card_id_of("publicity", self.cards)
        game.catalog = dict(game.catalog)
        game.catalog[drawer] = Card(drawer, "DRAWER", "social_pressure", "draw")
        set_zones(game, hands={0: [drawer]})
        game.deck = [c for c in game.deck if c != drawn] + [drawn]
        manual_turn(game)
        apply_action(game, 0, f"place:{drawer}")
        self.assertIn(drawn, game.players[0].hand)

        draw_events = [e for e in game.events if e.action == "ability:DRAW"]
        self.assertTrue(draw_events)
        for viewer in (0, 1):
            for event in get_player_view(game, viewer)["events"]:
                self.assertNotIn(drawn, event["public_effect"])
                self.assertNotIn(drawn, json_key(event["detail"]))
        result = SimulationResult(state=game,
                                  outcome=Result("draw", (), 0, ""),
                                  events=tuple(game.events))
        self.assertNotIn(drawn, json_key(result.to_dict()))
        self.assertIn(drawn, json_key(result.to_debug_dict()))

    def test_continuation_key_hashes_catalog_and_blueprint_content(self):
        game = new_game(self.config, 1, self.cards, self.bps)
        base = continuation_key(game)
        self.assertIn("catalog_hash", base["state"])
        self.assertIn("blueprint_hash", base["state"])

        changed_card = copy.deepcopy(game)
        card_id = sorted(changed_card.catalog)[0]
        changed_card.catalog[card_id] = replace(
            changed_card.catalog[card_id], keyword="bind")
        self.assertNotEqual(continuation_key(changed_card)["digest"],
                            base["digest"])

        changed_bp = copy.deepcopy(game)
        bp_id = sorted(changed_bp.blueprints)[0]
        changed_bp.blueprints[bp_id] = replace(
            changed_bp.blueprints[bp_id],
            conditions=(Condition("need", "publicity", 1),))
        self.assertNotEqual(continuation_key(changed_bp)["digest"],
                            base["digest"])

    def test_convert_cannot_reduce_pile_of_five(self):
        cfg = Config(num_players=2, member_effects="all_six_legacy",
                     influence="enabled", capability_model="movable",
                     convert_counting="current_department",
                     anchor_rule="pile_5_plus_immovable")
        game = new_game(cfg, 1, self.cards, self.bps)
        conv = card_id_of("social_pressure", self.cards)
        piles = [card_id_of("publicity", self.cards, i) for i in range(5)]
        game.catalog = dict(game.catalog)
        game.catalog[conv] = Card(conv, "CONVERTER", "social_pressure", "convert")
        set_zones(game, piles={"publicity": piles}, hands={0: [conv]})
        manual_turn(game)
        apply_action(game, 0, f"place:{conv}")
        self.assertEqual([e.card_id for e in game.board.piles["publicity"]], piles)
        self.assertIn("convert_void", [e.action for e in game.events])
        assert_invariants(game)

    def test_public_view_exposes_influence_overrides_and_recruit_state(self):
        cfg = Config(num_players=2, influence="enabled")
        game = new_game(cfg, 1, self.cards, self.bps)
        game.players[0].influence = 3
        game.players[1].influence = 4
        game.convert_overrides["c0"] = "publicity"
        game.recruit_granted_this_turn = 1
        view = get_player_view(game, 0)
        self.assertEqual([p["influence"] for p in view["players"]], [3, 4])
        self.assertEqual(view["convert_overrides"], {"c0": "publicity"})
        self.assertEqual(view["recruit_granted_this_turn"], 1)
        for key in ("deck", "discard", "pending_keep"):
            self.assertNotIn(key, view)
        self.assertNotIn("hand", view["players"][1])
        self.assertNotIn("seed", json_key(view))


if __name__ == "__main__":
    unittest.main()
