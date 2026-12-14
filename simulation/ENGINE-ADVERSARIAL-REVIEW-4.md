# Adversarial review #4 — Phase 1 JoinUs engine (post review-#3 fixes)

Scope: `simulation/CONTRACT.md`, `simulation/engine.py`, `simulation/test_engine.py`,
`simulation/ENGINE-GAPS.md`, `simulation/ENGINE-ADVERSARIAL-REVIEW-3.md`.
Read-only: **no project code or data was modified.** Line references are to the
files as read in this review.

## Method

- Read all five files end-to-end before judging any fix.
- Ran `python3 -m unittest discover -s simulation -p 'test_*.py'` from
  `/Users/ericschmidt/opencode-home/projects/joinus`: **70 tests, all pass**
  (0.106 s). Review #3 had 64; the six `TestFinalFindings` regressions are present.
- Wrote independent repro scripts in the session temp dir (not the project) and
  reproduced each fix without relying on the unit tests. All six pass.
- Fuzzed **340 variant combinations × 2 seeds** (victory check × refusal
  completion × purge-same-turn × purge scope × anchor × member effects ×
  capability model), plus a private-state leak sweep over a 48-turn four-player
  movable/influence/draw2-keep1 game and a high-recruit/persistent-extra
  termination stress game. Zero exceptions, zero invariant violations, zero
  non-terminations, zero cross-seat hand/keep leaks (exact card-id matching).

## Bottom line

**No BLOCKER and no HIGH finding.** All six review-#3 fixes are present in code,
covered by tests, and independently reproduced. No new high-impact defect was
introduced by the fixes: Monte Carlo evidence integrity, hidden-state privacy,
card-zone conservation and finite termination all hold across the probed variants.

One **LOW, pre-existing** config-validation gap remains (not introduced by these
fixes), plus one interpretation note. Neither affects the canonical baseline
(`start_of_turn`, `remove_1`, `member_effects=none`).

## Verification of the six review-#3 fixes

| Fix | Status | Code evidence and independent repro |
| --- | --- | --- |
| **Purge-wait vs end/both** | **Fixed** | `engine.py:700-708` rejects `purge_same_turn_win=False` with `victory_check in ("end_of_turn","both")` when `refusal_completion="purge"`. Reproduced rejection through all three entry points (`validate_config`, `new_game`, `simulate_game`) for both boundary values; `start_of_turn` still accepted. Test: `test_engine.py:1367-1377`. |
| **Post-purge win only for blueprint REFUSE department** | **Fixed** | `engine.py:1246-1250` gates the special check on `cap in _refused_capabilities(game, seat)` and `refusal_completion != "attrition"`. Reproduced: purging `leadership` under `removal_scope="purge_whole_pile"` completes an OUTNUMBER blueprint but produces no victory; purging `physical_control` on a REFUSE blueprint still yields `reason="post_purge"`. Under `end_of_turn`, the ordinary end check may still win after a general purge — correct. Test: `test_engine.py:1379-1416`. |
| **DRAW card-ID privacy** | **Fixed** | `engine.py:1068-1077` uses public text `"drew a member"`, places the drawn id in debug-only `_drawn`/`hidden_effect`. Reproduced: drawn id absent from `SimulationResult.to_dict()`, the opponent's `get_player_view`, and `continuation_key` public history; present for the drawer (own hand) and in `to_debug_dict()`. Test: `test_engine.py:1418-1443`. |
| **Catalog/blueprint fingerprints in continuation key** | **Fixed** | `engine.py:1663-1666,1690-1697` adds `catalog_hash` and `blueprint_hash` over full canonical card/blueprint content. Reproduced: changing a keyword or a NEED threshold changes the digest; changing only `seed` does not. Test: `test_engine.py:1445-1464`. |
| **CONVERT vs height-5 immovable piles** | **Fixed** | `engine.py:1102-1106` excludes piles of height ≥5 from CONVERT source selection when `anchor_rule="pile_5_plus_immovable"`. Reproduced in both `printed_capability` and `current_department` modes: height-5 pile unchanged, `convert_void` logged, invariants clean. Test: `test_engine.py:1466-1481`. |
| **Public policy visibility (Influence / overrides / recruit cap)** | **Fixed** | `engine.py:1578-1580` publishes every seat's Influence when enabled; `engine.py:1605-1607` publishes `convert_overrides` and `recruit_granted_this_turn` (cap itself is in `config`). Reproduced all three; no deck, discard, other hand or seed exposed. Test: `test_engine.py:1483-1497`. |

Also re-verified from earlier reviews: seed absent from player views/public
events; `draw2_keep1` with an empty deck still reaches the cap; PROTECT blocks
purge and CONVERT and rechecks victory; BIND voids are explicit and
capability-based; attrition forbids REFUSE purge and post-purge win; permanent
first members survive all but a whole-pile purge; anonymous attribution flushes
on truncation and mid-round victory; `to_dict()` has no view and the other two
serializers require explicit intent.

## Findings

### LOW (pre-existing, not introduced by these fixes). `permanent_first_member` + `purge_scope="whole_pile_1_3"` can make REFUSE unwinnable

**Refs:** `engine.py:714-720` (`validate_config`), `CONTRACT.md:212-215`
("`permanent_first_member` is compatible with REFUSE only when purge can remove
the entire refused department"), `engine.py:885-906` and `engine.py:909-930`
(purge height gating).

**Reproduced:** `Config(num_players=2, anchor_rule="permanent_first_member",
purge_scope="whole_pile_1_3")` with a REFUSE blueprint and a refused pile of
height 4 whose first card is permanent. `validate_config` returns `[]` (accepts
it). `legal_actions` offers `remove:physical_control` but **no purge action**.
Removal always skips the permanent first member, CONVERT also skips it, so
`refuse` can never become true.

**Why it matters:** any Monte Carlo cell using this combination silently
measures an unwinnable blueprint — inflated timeout/draw rates and distorted
"turns to ending". It is a config-validation gap, not a transition bug; the
canonical baseline and all six fixed areas are unaffected.

**Minimal fix:** in `validate_config`, when any blueprint has a REFUSE
condition, reject `anchor_rule="permanent_first_member"` unless
`purge_scope="whole_pile_any_height"` (currently `whole_pile_1_3` is also
allowed). Alternatively mark such runs as labelled diagnostics with an explicit
warning.

### Interpretation note (informational, no action required)

REFUSE is evaluated with `pile_counts`, i.e. by *scoring* capability after
CONVERT overrides, not by physical pile membership (`engine.py:611-619,
622-630`). In movable+CONVERT games a card physically in a pile can count for a
different capability, so a REFUSE condition can be satisfied with a non-empty
physical pile or blocked by an override in another pile. This is pre-existing,
internally consistent, matched by the public `convert_overrides` field, and
documented in `ENGINE-GAPS.md`; it only needs a named decision if Phase 2 runs
REFUSE blueprints in movable-capability variants.

## Not findings (checked and clean)

- **Termination:** all 340 fuzz combos × 2 seeds and the stress game hit a win
  or the configured cap; no `EngineError`, no `max_steps` trip, no phase loop.
- **Zone conservation:** `check_invariants` clean at every probed step and at
  every terminal state; no duplicate or missing card.
- **Privacy:** no opponent hand id, pending-keep id, deck id, discard contents
  or seed appears in a player view; the active player alone sees `pending_keep`.
- **Monte Carlo integrity:** continuation digest still depends on catalog and
  blueprint content, all zones, board-card owners, PRNG state and public
  history; the seed remains a non-hashed label.
- **Serialization:** `to_dict()` public-only; `to_player_dict(viewer_id)` and
  `to_debug_dict()` explicit; `Event.to_dict(False)` drops hidden text and
  `_`-prefixed detail.
- **Post-purge accounting:** the early-return victory still counts the purge
  as one action (`engine.py:1377-1381`).

## Suggested order of work

1. **Optional LOW** — close the `permanent_first_member` + `whole_pile_1_3`
   validation gap if Phase 2 plans to enumerate that cell; otherwise document
   it as a forbidden/diagnostic combination in `ENGINE-GAPS.md`.
2. **Optional** — name the REFUSE-counting interpretation before running
   movable+REFUSE batches.
3. Otherwise **ship Phase 1 as-is**; there is no blocker to Monte Carlo evidence
   from the review-#3 fixes.
