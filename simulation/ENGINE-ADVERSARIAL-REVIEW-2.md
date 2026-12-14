# Adversarial re-review #2 — Phase 1 JoinUs engine

Scope: `simulation/CONTRACT.md`, `simulation/engine.py`, `simulation/test_engine.py`,
`simulation/ENGINE-GAPS.md`, `simulation/ENGINE-ADVERSARIAL-REVIEW.md`.
Read-only; no code changed. All 54 tests pass; every finding below was reproduced
with a standalone script against the current `engine.py` (scripts in session temp
dir, not the project). Line refs are to the files as read in this review.

## Bottom line

**No BLOCKER remains.** The three prior blockers (B1 seed leak, B2 `draw2_keep1`
empty-deck deadlock, B3 PROTECT bypassed by purge) and all prior high/medium/low
findings are fixed **in code**, not only in tests — verification below.

Remaining concerns: one **HIGH** (a CONVERT interaction that breaks two advertised
variants), then three **LOW** concerns about metric fidelity and public-view
completeness. None affects the canonical baseline.

---

## Verification of prior findings (code-level)

| Prior | Status | Code evidence |
| --- | --- | --- |
| B1 seed leak | Fixed | `engine.py:756-759` setup public text is seed-free; seed/assignment/deck only in `hidden_effect` and `_assigned` detail (filtered). `get_player_view` (`1487-1528`) has no `seed` key. `Event.to_dict` (`307-321`) drops hidden text and `_`-prefixed detail by default. Reconstructing from any integer in a player view fails (`test_engine.py:809-827`). |
| B2 `draw2_keep1` empty deck | Fixed | `engine.py:1232-1242`: `game.phase = PHASE_KEEP if game.pending_keep else PHASE_END`. KEEP phase is never entered with an empty queue. |
| B3 PROTECT vs purge | Fixed | `engine.py:1146-1156` checks `protected_cards` per entry, spends protection, skips removal; win re-check at `1175-1180` sees resulting counts. |
| H1 multiple BINDs | Fixed | `engine.py:1045-1055` voids a second BIND to an occupied target with a `bind_void` event; `engine.py:1395-1400` logs any extra obligation void. Never silently cleared. |
| H2 replace + PROTECT | Fixed | `engine.py:1311-1318`: `_place` runs only if `_remove_one` returns `True`. |
| H3 BIND vs seal | Fixed | `engine.py:930-936` filters forced-bind cards by `_is_sealed_for`; `engine.py:1401-1406` voids an obligation whose cap is sealed. |
| M1 attrition purge/win | Fixed | `engine.py:879-900` excludes REFUSE caps under attrition; `engine.py:1177-1179` blocks post-purge win under attrition; `validate_config` `679-686` rejects the bad combos. |
| M2 seeded + permanent | Fixed | `engine.py:752-753` adds seeded ids to `permanent_cards` under `permanent_first_member`. |
| M3 private hand IDs in events | Fixed | bind/keep card ids moved to `_`-prefixed detail (`engine.py:1264`, `1287`); full event-detail audit below found no remaining leak. |
| M4 anonymous truncated cap | Fixed | `_flush_round_placements(force=True)` in `_record_victory` (`1350`) and `_record_timeout` (`1363`), plus lazy flush at `1440`. |
| L1 validate with `blueprints=None` | Fixed | `engine.py:663-666` loads default blueprints. |
| L2 from_blueprint validation | Fixed | `engine.py:671-677` validates every blueprint power before setup. |
| L3 `to_dict` implicit P0 view | Fixed | `engine.py:395-420`: `viewer_id` mandatory; `to_debug_dict()` explicit. |
| L4 BIND specific card | Fixed | `engine.py:934-936`, `1408-1416`: capability-based, any matching unsealed hand card. |

### Public-only view safety audit (explicit check requested)

I enumerated every `_log` detail dict (`engine.py:759, 1003, 1052, 1071, 1090,
1111, 1132, 1155, 1169, 1174, 1212, 1228, 1264, 1275, 1287, 1345, 1359, 1383,
1400, 1405, 1414, 1420, 1471-1475, 1678`). Every card id that appears in a
non-underscore key is a card **already on the public board or in public discard**
(placed/moved/removed cards). Private selections are correctly isolated:
`_assigned`, `_actor`, `_source`, `_matching`, `_card_id`, `_reason`, `_tie_break`,
`hidden_effect`, and `policy_rationale`. `get_player_view` exposes no seed, no
unrevealed opponent blueprint, and no opponent hand contents. **`SimulationResult`
serialization, `Event.to_dict`, `get_player_view`, and `legal_actions` are all
public-safe for a `public_only` policy.** The only concern is under-exposure
(F4 below), which is the opposite direction.

---

## HIGH

### H1 (new). CONVERT bypasses `permanent_first_member` and `seal_one_department`

**Refs:** `engine.py:1056-1085` — specifically `others` at `1058-1059` (no
`_is_sealed_for` check), `candidate = game.board.piles[source][-1]` at `1063`
(no `permanent_cards` check), `pile.remove`/`append` at `1074-1075`. Contrast
`_removal_actions` `engine.py:862-867` (seal + anchor checks), `_removable_entry`
`engine.py:1115-1120`, `_is_sealed_for` `engine.py:850-852`.
`CONTRACT.md:90-93` ("Other players cannot place into, remove from, or purge
that department"), `CONTRACT.md:157` ("permanent first member except purge"),
`CONTRACT.md:199-200` (seal compatibility), `engine.py:20-22` (purge is the
stated exception to anchors). `ENGINE-GAPS.md:18-21`.

**Incorrect outcome (reproduced, two separate runs):**
1. `capability_model=movable, member_effects=all_six_legacy,
   convert_counting=current_department, anchor_rule=permanent_first_member`.
   Pile `publicity = [victim]` where `victim` is the marked permanent first
   member, and P0 holds a CONVERT card of another capability. After
   `place:converter`, `publicity` is **empty** and `victim` now sits in the other
   pile — the permanent first member was moved by CONVERT, not purge.
2. Same shape with `sealed_departments["publicity"] = 1` (P1 sealed it) instead
   of the anchor: P0's CONVERT empties the sealed department. PROTECT is checked
   on the candidate (`engine.py:1064`) but permanence and seals are not.

**Why it matters:** both are advertised variants. Moving a member out of a
department is a removal under `CONTRACT.md:90-93`, so a sealed pile must not be
emptied by an opponent's CONVERT. Anchored piles must not be emovable except by
purge. Either exploit can flip a REFUSE condition (count goes 1→0) and set up an
end-of-turn victory that the configured anchor/seal forbids. The `permanent_cards`
marker also follows the moved card to its new pile, so it silently becomes
unremovable there too.

**Minimal fix:** in the CONVERT branch, restrict `others` to
`not _is_sealed_for(game, seat, cap)`; choose the candidate with
`_removable_entry(game, source)` (or skip entries in `game.permanent_cards`) and
log an explicit `convert_void` event if no eligible candidate exists. Re-check
that the destination is not sealed for `seat` before appending.

**Minimal test:** for each config above, place a CONVERT card with only the
anchored/sealed pile populated; assert the source pile is unchanged, the
anchor/seal marker intact, a void event is logged, and `assert_invariants` passes.

---

## LOW

### L1 (new). `get_player_view` omits contractually-public protection/seal/bind/anchor state

**Refs:** `engine.py:1487-1528` (no `protected_cards`, `permanent_cards`,
`sealed_departments`, `pending_binds`, `forced_bind`), versus `get_debug_view`
`engine.py:1531-1567` (all present). `simulate_game` passes only
`get_player_view` to policies (`engine.py:1669-1670`). `CONTRACT.md:77-81`
("The attempt and protection state are public"), `CONTRACT.md:213-217`
(public-only information set), `CONTRACT.md:15`.

**Incorrect outcome:** in `one_shot_protect` / `seal_one_department` /
`reworked_bind` runs, a `public_only` policy cannot see the *current* protection,
seal, bind, or anchor state directly — it must reconstruct it by parsing every
past public event (`ability:PROTECT`, `protect_blocked`, `purge_blocked`,
canceled removes, `seal:`, `bind_void`, `bind`). This is derivable, so it is **not
a hidden-information leak**, but it means measured public-only vs omniscient
policy comparisons conflate policy quality with an extra bookkeeping burden the
contract says should not exist. "The attempt and protection state are public"
reads as current state, not only history.

**Minimal fix:** add public-safe copies to `get_player_view`: `protected_cards`
and `permanent_cards` (ids are on the public board), `sealed_departments`,
`pending_binds` as `{seat: [(capability, source_seat)]}` (no card ids), and
`forced_bind` as `[capability, source_seat]`. Do **not** add deck order, seed,
or unrevealed hands/blueprints.

**Minimal test:** assert these keys exist in a player view and equal the debug
values; re-assert no hidden hand/blueprint/seed appears.

### L2 (new). `seed` in `continuation_key` suppresses exact-state repeats across seeds

**Refs:** `engine.py:1585` (`"seed": game.seed`), digest at `1616-1618`.
`CONTRACT.md:240-243` lists PRNG state, not seed, in the exact continuation key.

**Incorrect outcome (reproduced):** two games with byte-identical board, deck,
discard, hands, and PRNG state but seeds 111 and 999 produce **different**
digests. Identical continuation states are therefore not counted as repeats;
the "exact state-configuration repeats" metric under-reports whenever two seeds
converge to the same state (their futures are identical by construction).

**Minimal fix:** drop `seed` from the hashed state (keep `prng_state`). If a
reproducibility label is wanted, return it as a sibling field outside `digest`.

**Minimal test:** build two states identical except `seed`; assert equal digests.

### L3 (new). Post-purge victory does not increment `stats["actions"]`

**Refs:** `engine.py:1300-1309` — the purge branch returns at `1305-1306` before
`_consume_action` / `_after_main_action`; `stats["actions"]` is incremented only
in `_after_main_action` (`engine.py:1183-1184`); victory triggered at
`engine.py:1177-1180`.

**Incorrect outcome (reproduced):** a normal end-of-turn win records
`stats["actions"] == 1`; a post-purge win on the same shape records `0`.
"Actions to ending" is undercounted for every REFUSE purge win, biasing that
Monte Carlo metric toward purge-heavy configurations.

**Minimal fix:** increment `stats["actions"]` in the purge branch before the
early return (or unconditionally in `_apply_purge`).

**Minimal test:** after `apply_action(... "purge:physical_control")` that wins,
assert `stats["actions"] >= 1`.

### L4 (new). `convert_overrides` is not cleaned when a card leaves a pile

**Refs:** set at `engine.py:1076-1078`; `_route_removed` cleans only
`protected_cards` and `permanent_cards` (`engine.py:987-988`); purge path cleans
the same two (`engine.py:1158-1159`). `ENGINE-GAPS.md:37-41` states "Markers are
cleared when a card actually leaves a pile."

**Incorrect outcome (reproduced):** after a CONVERT-moved card is removed,
`convert_overrides` still contains `{card_id: printed_capability}`. Counting is
benign in `printed_capability` mode (a re-placed card returns to its printed
pile), but the stale marker appears in `get_debug_view` (`engine.py:1558-1559`)
and `continuation_key` (`engine.py:1604-1605`), so two physically identical
states can hash differently — the same class of metric error as L2.

**Minimal fix:** `game.convert_overrides.pop(entry.card_id, None)` in both
`_route_removed` and the `_apply_purge` removal path.

**Minimal test:** after removing/purging a converted card, assert its id is
absent from `convert_overrides`, `protected_cards`, and `permanent_cards`.

---

## Not findings (checked and clean)

- **Seed/assignment reconstruction** from any player-visible field: not possible
  after B1 fix; verified over all public integers plus `0, 1, -1`.
- **Anonymous attribution** at truncated caps, mid-round start wins, end wins,
  and post-purge wins: all flush pending placements; no duplicates because the
  queue is cleared.
- **BIND draw ordering**: obligation resolves after the turn-start draw
  (`engine.py:1464-1477`); a card drawn that turn can answer it; seal and
  no-match both log explicit voids; at most one obligation per target, with
  extras voided.
- **Attrition + every victory timing**: REFUSE purge forbidden, post-purge win
  forbidden, end/both checks still work as diagnostics; validation rejects the
  incompatible combos.
- **Seeded setup + ownership**: seeded cards have `owner=None`, so `owner_hand`
  correctly sends them to discard; permanent marking applied; invariants hold.
- **Reveal + empty deck + cap**: `draw2_keep1` skips KEEP on empty draws; DRAW
  ability logs a no-effect; normal draw logs failure; games reach the cap.
- **Finite-game guarantee**: every terminal phase has a legal escape
  (`pass` in MAIN/REVEAL, `keep:` from a non-empty queue, `seal:` from a
  non-empty blueprint capability set), so `simulate_game` cannot deadlock.
- **Config validation**: 2–6 players, blueprint count, 5–6 retune label,
  `all_six_legacy`↔influence/movable, `current_department`↔movable,
  `owner_hand`↔named attribution, permutation of `purge_scope` height variants,
  and `permanent_first_member`↔REFUSE whole-pile purge are all enforced.
- **Zone conservation**: `assert_invariants` passes on every path exercised,
  including the CONVERT exploits (they move, not duplicate or destroy, cards).

## Suggested order of work

1. H1 — add seal/anchor guards to CONVERT (only defect affecting a variant's
   correctness).
2. L2/L3/L4 — cheap metric-fidelity fixes; batch into one patch.
3. L1 — decide whether derived public state belongs in `get_player_view`; if
   yes, add the five public-safe fields and re-run policy comparisons.
