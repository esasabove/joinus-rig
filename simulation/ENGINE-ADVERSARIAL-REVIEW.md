# Adversarial review — Phase 1 JoinUs engine

Scope: `simulation/CONTRACT.md`, `simulation/engine.py`, `simulation/test_engine.py`,
`simulation/data/cards.json`, `simulation/data/blueprints.json`. Read-only; no code changed.

All 36 existing tests pass. That is not sufficient: every finding below was reproduced
with a standalone script against the current engine. Repro scripts live only in the
session temp dir, not in the project.

## BLOCKERS

### B1. Player view exposes the seed (twice), enabling full reconstruction of hidden state

**Refs:** `engine.py:1352` (`"seed": game.seed` in `get_player_view`); `engine.py:702`
(setup event `public_effect` = `f"Game {seed} started..."`); deterministic setup at
`engine.py:655-704`; `CONTRACT.md:15`, `CONTRACT.md:195-199`, `CONTRACT.md:249-252`,
`CONTRACT.md:252-255`.

**Exploit (reproduced):** a player calls `get_player_view(game, 0)`, reads `view["seed"]`,
then runs `new_game(Config(**view["config"]), view["seed"])`. The reconstructed game has
byte-identical hands for **every** seat and the exact blueprint assignment. Verified with
seed 12345: reconstructed P1/P2 hands and P1 blueprint matched the real game exactly.
The seed also appears in the public `setup` event text (`view["events"]`), so deleting only
the top-level field is not enough.

**Why it invalidates evidence:** `simulate_game` passes `get_player_view(...)` to policies
(`engine.py:1510`). A policy declaring `knowledge="public_only"` can reconstruct all hidden
state from its own view, making public-only vs omniscient comparisons (`CONTRACT.md:191-199`,
`CONTRACT.md:230-238`) meaningless.

**Minimal fix:** remove `"seed"` from `get_player_view` and from the setup `public_effect`
(keep it only in `get_debug_view`). Audit all public event text for seed/assignment leaks
(`engine.py:703` hidden_effect/detail are already filtered correctly).

**Missing test:** assert `view["seed"]` absent and no event `public_effect`/public `detail`
contains the seed; assert a player view cannot reconstruct an opponent's hand or blueprint
by calling `new_game`.

### B2. `draw2_keep1` with an exhausted deck crashes the simulation instead of reaching the round cap

**Refs:** `engine.py:1114-1122` (reveal sets `phase=KEEP` even when `pending_keep` is empty);
`engine.py:850-851` (KEEP legal actions are only `keep:<card>` from `pending_keep` → empty
tuple); `engine.py:1506-1507` (`simulate_game` raises `EngineError("no legal action...")`);
`CONTRACT.md:242-245` (finite-game guarantee).

**Exploit (reproduced):** `Config(num_players=2, hand_size=0, clock=1,
reveal_trigger="any_time", reveal_power="draw2_keep1")`, 2-card catalog. P0 draws the last
card, passes, reveals, keeps it. P1's turn: deck empty, pass → REVEAL → reveal draws 0 cards
→ `phase=KEEP`, `pending_keep=[]`, `legal_actions=()`, `simulate_game` raises
`EngineError: no legal action in phase 'keep'`. The game never reaches its configured cap.

**Minimal fix:** in the reveal branch, if `not game.pending_keep` after draws, go straight to
`PHASE_END`; alternatively make `pass` legal in KEEP as an escape. Add `assert_invariants`
coverage for the empty-deck path.

**Missing test:** full `simulate_game` run with `draw2_keep1` and a deck smaller than
`num_players * 2`; assert it terminates at `max_turns` with a draw/closest outcome.

### B3. PROTECT is bypassed by purge, producing a false immediate victory

**Refs:** `engine.py:1041-1063` (`_apply_purge` removes entries with no `protected_cards`
check; win check at `engine.py:1060-1062`); protection handled only in `_remove_one`
(`engine.py:1026-1032`); `CONTRACT.md:75-76`.

**Incorrect outcome (reproduced):** P1 places a PROTECTED `physical_control` member.
P0's blueprint needs social+publicity and REFUSEs physical_control. P0 purges
`physical_control`: the protected card is removed (protection remains armed in
`protected_cards` even though the card is in discard), and `_apply_purge` records
`victory / post_purge`. CONTRACT says the first removal attempt must be canceled. The
purge also leaves an uncompletable REFUSE condition for the defender if the card is re-placed.

**Minimal fix:** in `_apply_purge`, check each `entry.card_id` against `protected_cards`;
on a protected entry, discard the protection, skip removal, log the canceled attempt, and
re-evaluate the win check against the resulting counts.

**Missing test:** protected member in a refused pile + `purge:cap` → member stays, protection
spent, no victory (or re-evaluated outcome); assert no protected card remains flagged after
it has left the board.

## HIGH

### H1. Multiple BIND obligations are silently discarded; only the first is enforced

**Refs:** `engine.py:1295-1308` (loop `break`s at the first satisfiable bind, then blanket
`pending_binds[seat] = []`); `engine.py:859-860`; `CONTRACT.md:73-74`.

**Incorrect outcome (reproduced with `member_effects="mixed_small_set"`):** P0 places two
BIND cards in one turn (3 normal actions, or RECRUIT/reveal bonus), binding P1 twice —
`pending_binds[1] = [('social_pressure',0), ('publicity',0)]`. At P1's turn only the first
matching obligation becomes `forced_bind`; the second is cleared with **no** `bind` event at
all (not even a void message). The same happens with two binds of the same capability: two
placements are owed, one is enforced.

**Minimal fix:** decide and document semantics. Either queue obligations across turns (do
not clear unfulfilled ones; resolve one per turn and requeue), or log an explicit `void`
event for every dropped obligation. Never silently clear.

**Missing test:** two binds with different capabilities and both cards in hand → both
resolved or both explicitly logged void; check event count equals obligation count.

### H2. `replace_1_with_1` ignores PROTECT cancellation and grants a free extra placement

**Refs:** `engine.py:1188-1194` (`_remove_one(...)` return value discarded, `_place(...)`
always runs); `engine.py:1026-1032`; `CONTRACT.md:75-76`, `CONTRACT.md:140`.

**Incorrect outcome (reproduced):** pile `[old]` where `old` is protected, hand has `new`;
`replace:new:cap`. Protection is canceled and toasted, but `new` is still placed, leaving
`[old, new]` — the pile grew by one and the "removal" never happened. Zone conservation
(`assert_invariants`) still passes, so the bug is invisible to existing checks.

**Minimal fix:** only call `_place` when `_remove_one` returns `True`; on cancellation,
consume the action (or don't) per contract, but do not place a substitute.

**Missing test:** protected target + replace → pile unchanged, protection spent, invariants OK.

### H3. A forced BIND placement bypasses `seal_one_department`

**Refs:** `engine.py:859-860` (`legal_actions` forced bind returns only `place:<card>`, with
no `_is_sealed_for` check); `engine.py:864-866` (seal filter applied only to ordinary
placements); `engine.py:1157-1168` (`_place` has no seal check); `engine.py:783-785`;
`CONTRACT.md:138`, `CONTRACT.md:74`.

**Incorrect outcome (reproduced):** P0 seals `social_pressure`; P0 also binds P1 to
`social_pressure`. At P1's turn `legal_actions(P1) == ('place:<social card>',)` even though
the department is sealed for P1, and applying it places the card. This is reachable in
`mixed_small_set` + `reveal_power="seal_one_department"` (place BIND, then reveal/seal).

**Minimal fix:** filter forced-bind cards by `_is_sealed_for`; if the bound card's capability
is sealed for that player, void the obligation with an event. Alternatively, make forced
placement reject sealed caps at apply time.

**Missing test:** bound player holds a card in a department sealed by another player → no
forced placement legal; void event logged.

## MEDIUM

### M1. `refusal_completion="attrition"` still offers purge and a same-turn win

**Refs:** `engine.py:834-840` (`_purge_actions` adds purges for all caps whenever
`removal_scope="purge_whole_pile"`, regardless of `refusal_completion`); `engine.py:1060-1062`;
`engine.py:625-628` (warning claims the flag "has no effect"); `CONTRACT.md:134`,
`CONTRACT.md:153`, `CONTRACT.md:181-182`.

**Incorrect outcome (reproduced):** `Config(refusal_completion="attrition",
removal_scope="purge_whole_pile", purge_same_turn_win=True, victory_check="end_of_turn")`
— `purge:physical_control` is legal and produces `victory / post_purge`, so the labelled
attrition diagnostic can win by the very purge it is meant to exclude. `validate_config`
also emits the factually wrong warning `"purge_same_turn_win has no effect without
refusal_completion=purge"`.

**Minimal fix:** purge actions from `removal_scope` must never target a `refuse` capability
when `refusal_completion="attrition"`; make the warning conditional on the effective set of
purge actions. Reject the combination in `validate_config` if attrition is meant to be strict.

**Missing test:** attrition + purge_whole_pile → no purge on the refused cap; win must come
only from one-card removal; warning text matches actual behaviour.

### M2. `seeded_one_each` + `permanent_first_member` leaves the seeded member removable

**Refs:** `engine.py:671-677` (seeded cards appended directly to piles, never added to
`permanent_cards`); `engine.py:997-999` and `engine.py:1014-1019` (permanence only from
normal placement into an empty pile via `permanent_cards`); `CONTRACT.md:141`.

**Incorrect outcome (reproduced):** `Config(starting_cult="seeded_one_each",
anchor_rule="permanent_first_member")` → `game.permanent_cards == set()`,
`remove:publicity` is legal and removes the seeded (first) member, emptying the pile.

**Minimal fix:** when seeding, add the seeded card's id to `game.permanent_cards` under
`anchor_rule="permanent_first_member"`.

**Missing test:** seeded + permanent config → first member cannot be removed via `remove:cap`
but can be removed by a whole-pile purge (per contract exception).

### M3. Player-safe events expose private hand card IDs

**Refs:** `engine.py:1300-1303` (bind event public `detail={"card_id": ...}` selects a card
currently in the bound player's hand); `engine.py:1140-1143` (keep event public
`detail={"card_id": ...}` for the card added to the revealing player's private hand);
`engine.py:290-304` (filter drops only `_`-prefixed detail keys, and these are not prefixed);
`CONTRACT.md:249-252`.

**Incorrect outcome (reproduced):** `get_player_view(game, 0)` contains a `bind` event whose
public detail is `{"capability": "social_pressure", "card_id": "c1"}`, where `c1` is in P1's
hand. This contradicts the care taken elsewhere (`engine.py:1009`, `engine.py:1314` hide
hand contents in `hidden_effect`). The `keep:` detail likewise reveals which drawn card was
kept. Whether "draw 2 keep 1" draws are face-up is unspecified, so leaking the exact kept
card is at minimum inconsistent with the rest of the engine.

**Minimal fix:** move `card_id` into `hidden_effect` or an underscore-prefixed detail key for
both events; keep only `capability` public.

**Missing test:** for every event in `get_player_view`, assert no card id belonging to an
unrevealed opponent's hand appears in public fields.

### M4. Anonymous round attribution is lost when `turn_cap` is not a multiple of `num_players`

**Refs:** `engine.py:1242-1243` (flush only when `turn % num_players == 0`);
`engine.py:1270` (flush occurs before timeout check); `CONTRACT.md:186-187`.

**Incorrect outcome (reproduced):** `num_players=4, turn_cap=6,
placement_attribution="anonymous_round_end"`. A placement in turn 5 is pending in
`round_placements`; the game times out at turn 6 with **no** `round_attribution` event, so
that card's actor is never published. Any partial final round is silently unattributed.

**Minimal fix:** flush pending placements at `_record_timeout` (and before any start-of-turn
victory) regardless of the modulo, using the actual round label from `game.round`.

**Missing test:** anonymous mode with `turn_cap` not divisible by player count → every
placement has a corresponding attribution event.

## LOW

- **L1** `engine.py:633-642`: `validate_config` skips the `permanent_first_member` + REFUSE
  whole-pile-purge check when `blueprints is None` (all 9 default blueprints contain REFUSE),
  so `validate_config(Config(anchor_rule="permanent_first_member"))` returns `[]` while
  `new_game` raises. Load default blueprints when `blueprints is None`.
- **L2** `engine.py:768-772`, `engine.py:1128-1131`: `reveal_power="from_blueprint"` does not
  validate the blueprint's `reveal_power`; an invalid value raises `ConfigError` *after*
  mutating `revealed=True` and `stats["reveals"]` mid-action. Validate all blueprint reveal
  powers in `validate_config` / `_coerce_blueprints`.
- **L3** `engine.py:377-385`: `SimulationResult.to_dict(include_debug=False)` hardcodes
  `get_player_view(state, 0)`. Any consumer of serialized results receives P0's private hand
  and blueprint. Make the viewer id an explicit argument with no default.
- **L4** `engine.py:1296-1299`, `engine.py:859-860`: BIND forces a *specific* card
  (`sorted(...)[0]`) rather than "a member of this capability" (`CONTRACT.md:73-74`). This
  changes which keyword/owner is placed when several matching cards are held. Allow any card
  of the bound capability (or document and test the deterministic-card interpretation).

## Test-suite gaps (highest value first)

1. Seed/privacy reconstruction test (B1); exhaustive public-event whitelist (B1, M3).
2. `simulate_game` termination with empty deck + `draw2_keep1` (B2); empty-deck PURGE/REMOVE/reveal paths.
3. PROTECT vs purge, PROTECT vs replace, protected-card cleanup (B3, H2).
4. Multiple BIND obligations and BIND vs seal (H1, H3).
5. attrition + purge_whole_pile, seeded + permanent, turn_cap truncation (M1, M2, M4).
6. Config validation with `blueprints is None`; blueprint reveal-power validation; result serialization viewer id (L1-L3).

**Bottom line:** blockers exist. B1 (seed-based hidden-state reconstruction) and B3 (false
victory over a protected member) make player-safe evidence and member-effect runs invalid;
B2 breaks the finite-game guarantee for a documented variant.
