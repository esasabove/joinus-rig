# Adversarial re-review #3 — Phase 1 JoinUs engine

Scope: `simulation/CONTRACT.md`, `simulation/engine.py`, `simulation/test_engine.py`,
`simulation/ENGINE-GAPS.md`, `simulation/ENGINE-ADVERSARIAL-REVIEW.md`,
`simulation/ENGINE-ADVERSARIAL-REVIEW-2.md`. Read-only; no code or data changed.
Line refs are to the files as read in this review. All 64 unit tests pass; every
finding below was reproduced with standalone scripts against the current
`engine.py` (scripts live in the session temp dir, not the project). A 252-run
fuzz sweep over 28 variant combinations × 3 reveal triggers × 3 seeds produced
zero invariant violations, zero exceptions and zero non-terminations.

## Bottom line

**No BLOCKER remains. One HIGH finding remains.** The review #2 H1 fix and all
four LOW fixes are present in code and independently reproduced as working.
The remaining HIGH is a variant-interaction defect: `purge_same_turn_win=False`
does **not** delay the win until the next start check when `victory_check` is
`end_of_turn` or `both` — the game ends on the purge turn instead. Two MEDIUM
findings (a non-REFUSE purge triggering the post-purge win, and a private drawn
card id published in public event text) plus several LOW metric/view gaps
follow. The canonical baseline (`victory_check=start_of_turn`,
`removal_scope=remove_1`, `member_effects=none`) is unaffected by all findings.

---

## Verification of review #2 fixes (code-level + independent repro)

| Prior | Status | Code evidence and repro result |
| --- | --- | --- |
| **H1** CONVERT vs anchors/seals | **Fixed** | `engine.py:1077-1086` restricts `others` to unsealed caps; `1084-1088` picks candidate via `_removable_entry` (skips `permanent_cards`); `1089-1094` voids a sealed destination; `1101-1109` spends PROTECT and cancels the move. Reproduced both shapes: permanent-first-member and opponent-sealed source pile each stay put, `convert_void` logged, `check_invariants` clean. |
| **L1** public timed state in view | **Fixed** | `engine.py:1569-1575` adds `protected_cards`, `permanent_cards`, `sealed_departments`, `pending_binds`, `forced_bind`; each equals the debug value in `get_player_view`. |
| **L2** seed in continuation digest | **Fixed** | `engine.py:1678-1681` computes digest from `state` only; `seed` returned as sibling label. Two states identical except `seed` produce equal digests (reproduced). |
| **L3** post-purge action count | **Fixed** | `engine.py:1344-1348` increments `stats["actions"]` on the early return. Reproduced `actions == 1`. |
| **L4** convert-override cleanup | **Fixed** | `engine.py:1005` (`_route_removed`) and `1196` (`_apply_purge`) pop `convert_overrides`. Reproduced: removed converted card has no stale override. |

Also re-verified from review #1: no seed in player view or public event text;
`draw2_keep1` with empty deck reaches the cap; PROTECT blocks purge; BIND
voids are explicit; attrition forbids REFUSE purge and post-purge win; seeded
first members are permanent; anonymous attribution flushes at truncated caps
and mid-round victories; `SimulationResult.to_dict()` has no view.

---

## HIGH

### H1 (new). `purge_same_turn_win=False` does not delay the win under end-of-turn / both checks

**Refs:** `engine.py:1478-1481` (end-of-turn win check in `advance_turn`),
`engine.py:1214-1217` (post-purge check gated only by `purge_same_turn_win` and
`refusal_completion`), `engine.py:1344-1348` (purge early-return),
`CONTRACT.md:126-132` and `CONTRACT.md:158` ("Purge resolution: same-turn win
check after purge; **wait until next start check**").

**Reproduced (exact):** 2 players, `victory_check="end_of_turn"` (or `"both"`),
`purge_same_turn_win=False`, active player holds the REFUSE blueprint; board has
social_pressure=1, publicity=1, physical_control=1. At turn 1 the player purges
`physical_control`. Output:

```
[purge_wait vc=end_of_turn] purge at turn=1; immediate=None;
  after P0 end turn=1 outcome=end_of_turn   <-- win at turn 1
[purge_wait vc=both]       purge at turn=1; immediate=None;
  after P0 end turn=1 outcome=end_of_turn   <-- win at turn 1
[purge_wait vc=start_of_turn] purge at turn=1; immediate=None;
  after P0 end turn=2 outcome=start_of_turn <-- correct: waits
```

Only the canonical `start_of_turn` value implements "wait until next start
check". With `end_of_turn`/`both`, the end boundary fires on the very same turn
the purge happened, so the documented purge-resolution variant silently
collapses into the same-turn-win variant.

**Why it invalidates Phase 2 evidence:** any Monte Carlo batch comparing
"same-turn win after purge" against "wait until next start check" while running
an end/both victory check measures no difference in purge timing. Turn counts,
win rates and "turns to ending" are biased toward the early win.

**Minimal fix:** in `validate_config`, reject
`purge_same_turn_win=False` with `victory_check in ("end_of_turn","both")`
(the "wait" variant is defined only for the start-check boundary), matching the
contract's "reject incompatible config combinations explicitly" clause.
Alternative: record `last_purge_turn`/seat and suppress the end-of-turn check
for that player on that turn, clearing at their next start check.

**Minimal test:** for both `end_of_turn` and `both`, assert either a `ConfigError`
from `validate_config` or that a winning purge at turn `t` produces no outcome
until that player's next start check at turn `t + num_players`.

---

## MEDIUM

### M1 (new). General purge (`removal_scope=purge_whole_pile`) triggers a post-purge victory

**Refs:** `engine.py:918-924` (`_purge_actions` adds every capability when
`removal_scope="purge_whole_pile"`), `engine.py:1214-1217` (the post-purge win
check applies to *any* purge, not only a REFUSE-completion purge),
`CONTRACT.md:132` ("Other purge variants … may not trigger a post-purge
victory check").

**Reproduced:** `Config(removal_scope="purge_whole_pile", purge_same_turn_win=True)`
(default `refusal_completion="purge"`, `victory_check="start_of_turn"`). Active
blueprint `outnumber(social_pressure >= leadership + 1)` + `need(physical_control,1)`;
board social=1, leadership=1, physical=1. `purge:leadership` is legal and
produces `outcome.reason == "post_purge"` at once — even though leadership is
not a REFUSE capability.

**Why it matters:** the contract reserves the immediate post-purge check for
the REFUSE-completion purge; general-purge variants are meant to be tested
without it. Runs of the "purge whole eligible department" removal variant
therefore over-report wins and under-report turns.

**Minimal fix:** gate `_apply_purge`'s win check on `cap in
_refused_capabilities(game, seat)` (i.e. only a REFUSE-completion purge can
produce `post_purge`), or reject `purge_same_turn_win=True` together with
`removal_scope="purge_whole_pile"` in `validate_config`.

**Minimal test:** `Config(removal_scope="purge_whole_pile",
purge_same_turn_win=True)`; purge a non-REFUSE pile that completes an OUTNUMBER
condition; assert no `victory` event and no immediate outcome.

### M2 (new). DRAW ability publishes the drawn card id in public event text

**Refs:** `engine.py:1050-1052` (`effect = f"drew {drawn}"`),
`engine.py:1124-1126` (`public_effect = f"{card.name}: {effect}"`),
`CONTRACT.md:15` ("Hands remain private"), `CONTRACT.md:289-291`
("Publish capability/action information only; include those card IDs in
debug-only fields").

**Reproduced:** `member_effects="all_six_legacy"` (movable + influence), a
card with keyword `draw` is placed while the deck holds `c0`. The public event
is:

```
action = "ability:DRAW"
public_effect = "DRAWER: drew c0"       <-- c0 is now in the private hand
public_detail = {"keyword": "DRAW", "card_id": "c1"}   (c1 = placed DRAWER, public)
```

`get_player_view(game, 1)` (the opponent) contains `c0` through that event,
and `SimulationResult.to_dict()` publishes it too. Every ordinary turn draw is
correctly private (`engine.py:1512-1515`), so this is an inconsistency limited
to the DRAW member ability.

**Why it matters:** in `all_six_legacy` batches a `public_only` policy sees a
card id that belongs to another player's hand, contaminating public-only vs
omniscient comparisons.

**Minimal fix:** in the DRAW branch set `effect = "drew a member"` (or just
"drew") for the public effect, and put `drawn` only in `hidden_effect` (or an
underscore-prefixed detail key). Keep the public `detail` capability-only.

**Minimal test:** place a DRAW card, then assert the drawn card id never appears
in `get_player_view(game, opponent_id)`, in `Event.to_dict(False)`, or in
`SimulationResult.to_dict()`; assert it does appear in `to_debug_dict()`.

---

## LOW

### L1 (new). `continuation_key` omits catalog content, blueprint content and derived metrics

**Refs:** `engine.py:1626-1681` (`state` dict and digest), `CONTRACT.md:226-252`
("exact continuation-state keys include … full configuration …" and
"public-board repeats separately").

**Reproduced:** two `GameState`s with identical config, zones, PRNG and history
but (a) one card's keyword changed in `catalog`, (b) a blueprint's NEED
threshold changed, or (c) `draws_by_seat` / `deck_exhaustion_turn` changed all
produce byte-identical digests. Catalog keywords drive `_resolve_member_effect`
and blueprint conditions drive `blueprint_met`, so two states with the same
digest can have different continuations. `draws_by_seat`/exhaustion are metrics,
not continuation inputs, so (c) is harmless if `public_history` remains hashed.

**Minimal fix:** add a stable hash of the catalog (`id → capability, keyword`)
and of each blueprint (`conditions`, `reveal_power`) to `state`. Phase 2 uses a
fixed data set per experiment, so this is a cross-experiment/replay concern,
not an in-run false-repeat source.

### L2 (new). CONVERT ignores `anchor_rule="pile_5_plus_immovable"`

**Refs:** `engine.py:1077-1086` (CONVERT candidate selection lacks the
`len(pile) >= 5` guard that `_removal_actions` has at `engine.py:879-881`),
`engine.py:20-22` and `CONTRACT.md:164,90-93`.

**Reproduced:** movable model, `anchor_rule="pile_5_plus_immovable"`,
`publicity` pile at height 5, active player holds a CONVERT card. After placing
it the pile has height 4 — CONVERT moved a member out of a pile the anchor rule
declares unremovable. Ordinary `remove:publicity` is correctly absent from
`legal_actions`. Zone conservation still holds.

**Severity note:** the contract's CONVERT paragraph names only permanent first
members and seals, and the engine doc (`engine.py:54-56`) mirrors that, so this
is an interpretation gap rather than a clear contract violation. Log a
`convert_void` if no eligible source exists once the height guard is applied.

**Minimal fix:** in the `others` comprehension add
`and not (anchor_rule == "pile_5_plus_immovable" and len(pile) >= 5)`; reuse
the existing no-candidate void event.

### L3 (new). Remaining public-state under-exposure in `get_player_view`

**Refs:** `engine.py:1534-1584` versus `get_debug_view` `engine.py:1587-1623`.

**Reproduced:** a player view omits opponents' `influence` (only the viewer's
own is shown, and only when the economy is enabled), plus `convert_overrides`
and `recruit_granted_this_turn`. These are not hidden-deal information; they
are derivable from public history, so this is completeness, not a leak.

**Minimal fix:** only if Phase 2 policies need them, add public-safe copies of
the same fields (no deck order, seed, or unrevealed hands/blueprints). If
omitted by design, document the choice in `ENGINE-GAPS.md` so public-only
policies are not credited with less information than intended.

---

## Not findings (checked and clean)

- Review #2 H1 and L1–L4: fixed in code, independently reproduced (table above).
- Review #1 blockers B1/B2/B3 and H/M/L items: remain fixed.
- **Zone conservation / termination:** 252 fuzz runs over 28 variant
  combinations (including movable + all keywords, every purge scope, sealed,
  permanent, seeded, anonymous attribution, truncated caps) produced no
  invariant violation, no exception and no non-termination.
- **CONVERT with permanent first members and seals:** source pile unchanged,
  marker/protection retained, `convert_void`/`protect_blocked` logged.
- **PROTECT vs purge:** first attempt canceled, protection spent, protected
  member left in pile; win re-check uses the resulting counts (no false win).
- **Attrition:** REFUSE purge absent, post-purge win absent, end-check win via
  one-card removal works as a labelled diagnostic; invalid combos rejected.
- **Anonymous attribution:** flushed at truncated caps (`turn_cap <
  num_players`), mid-round start wins, post-purge wins; no duplicates.
- **Serialization:** `to_dict()` public-only with no `view`/seed;
  `to_player_dict(viewer_id)` requires a viewer; `to_debug_dict()` explicit;
  `Event.to_dict(False)` drops hidden text and `_`-prefixed detail.
- **No seed-based reconstruction** from any player-visible integer (review #1
  B1 test still passes); `get_player_view` rejects a bool viewer id;
  `advance_turn` after an outcome is idempotent.

## Suggested order of work

1. **HIGH H1** — close the purge-resolution leak (validate_config rejection is
   the smallest honest patch).
2. **MEDIUM M1, M2** — restrict the post-purge win to REFUSE purges; move the
   DRAW card id out of public text.
3. **LOW L1–L3** — batch into one patch only if Phase 2 reports depend on them;
   otherwise document the interpretation in `ENGINE-GAPS.md`.
