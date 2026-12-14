"""Tests for Phase 2 policies and batch runner."""
import json
import unittest

from simulation.engine import Config, get_player_view, new_game, legal_actions, advance_turn
from simulation.policies import make_policy, rank_hints
from simulation.run_batch import run_one, wilson


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(num_players=4, clock=3, hand_size=5)
        self.game = new_game(self.cfg, 42)
        advance_turn(self.game)
        self.view = get_player_view(self.game, self.game.seat)
        self.legal = legal_actions(self.game, self.game.seat)

    def test_all_public_policies_choose_legal_actions(self):
        for name in ("random", "greedy", "opportunistic", "blocker", "kingmaker"):
            policy = make_policy(name, self.game.seat, self.game.catalog, 42)
            self.assertEqual(policy.knowledge, "public_only")
            choice = policy(self.view, self.legal)
            self.assertIn(choice.action, self.legal)

    def test_unknown_policy_rejected(self):
        with self.assertRaises(ValueError):
            make_policy("nope", 0, self.game.catalog, 1)

    def test_run_one_terminates_with_metrics(self):
        result = run_one(Config(num_players=4, clock=3), 7,
                         ("greedy", "random", "blocker", "opportunistic"))
        self.assertIn(result["outcome_kind"], {"victory", "draw", "closest_blueprint"})
        self.assertLessEqual(result["turn"], 12)
        self.assertEqual(len(result["blueprints"]), 4)
        self.assertIn("final_counts", result)

    def test_omniscient_policy_labelled(self):
        policy = make_policy("omniscient_blocker", 0, self.game.catalog, 1)
        self.assertEqual(policy.knowledge, "omniscient")

    def test_rank_hints_legal_sorted_and_private(self):
        out = rank_hints(self.view, self.legal, self.game.catalog)
        self.assertTrue(out["hints"])
        gains = [h["gain"] for h in out["hints"]]
        self.assertEqual(gains, sorted(gains, reverse=True))
        for hint in out["hints"]:
            self.assertIn(hint["action"], self.legal)
        self.assertGreaterEqual(out["odds"]["probability"], 0.0)
        self.assertLessEqual(out["odds"]["probability"], 1.0)
        blob = json.dumps(out)
        for player in self.game.players:
            if player.id != self.game.seat:
                for card_id in player.hand:
                    self.assertNotIn(card_id, blob)

    def test_wilson_bounds(self):
        rate, lo, hi = wilson(50, 100)
        self.assertAlmostEqual(rate, 0.5)
        self.assertLess(lo, rate)
        self.assertLess(rate, hi)


if __name__ == "__main__":
    unittest.main()
