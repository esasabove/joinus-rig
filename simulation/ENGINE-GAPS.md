# Engine gaps and interpretation notes (Phase 1)

The engine implements the shared `CONTRACT.md`. The items below record the
remaining implementation choices and metric details; each is covered by
`test_engine.py`. None is a canonical rule claim beyond the contract.

- **Exact continuation-state metric.** Supported by `engine.continuation_key(game)`.
  The hashed state includes the full configuration, stable content hashes of
  the card catalog (id/capability/keyword) and blueprints (conditions/reveal
  power), board-card owners, public board, every card zone (deck, discard,
  hands, pending keep), actor, turn and round counters, phase, timed effects
  (binds, protection, permanence, pending seal choice, CONVERT overrides),
  economy/reveal state, a public-event-history
  digest and the full `random.Random` state (version, 625-word internal state
  and the cached Gaussian). The setup seed is *not* hashed; it is returned as a
  sibling label, since identical PRNG state and card order imply identical
  continuations regardless of seed. Public-board repeats remain a separate,
  coarser metric. Phase 2 can reuse this key as-is or derive a narrower
  "policy-relevant" digest from the events; the engine does not choose the
  policy information set.
- **Public-history digest.** Chosen as SHA-256 over public event fields
  (`turn`, `player`, `action`, `phase`, non-underscore detail). Debug-only
  rationale and hidden effects are excluded.
- **`seal_one_department` reveal power.** A permanent lock: the revealing
  player names a department on their own blueprint that no other player may
  place into, remove from, purge or CONVERT members into/out of for the rest of
  the game. An already sealed department cannot be targeted again. If every
  blueprint capability is already sealed, the reveal finishes without entering
  the seal phase, so the turn cannot hang. A seal also blocks forced BIND
  placement into that department.
- **CONVERT.** Exists only in `capability_model=movable`. With
  `convert_counting=printed_capability` the moved card keeps counting for its
  printed capability; with `current_department` it counts where it now sits.
  As a removal it cannot move a permanent first member, move out of a pile of
  height 5 or more when `anchor_rule=pile_5_plus_immovable` is active, or move
  into/out of a department sealed against the player; with no eligible
  source/destination it logs a `convert_void` event. PROTECT still cancels the
  first move attempt.
- **REFUSE in movable mode.** The condition evaluates scoring counts after the
  configured CONVERT override, not whether the physical pile is empty.
- **Permanent first member + REFUSE.** Config validation requires
  `purge_scope=whole_pile_any_height`; a 1–3-height-only purge cannot guarantee
  clearing a larger pile that contains an unremovable first member.
- **Immovable 5+ piles + REFUSE.** `whole_pile_1_3` purge is rejected with
  `pile_5_plus_immovable` and a REFUSE blueprint: at height ≥5 neither removal
  nor that purge can reduce the pile. Any-height and up-to-3-member purges can.
- **`mixed_small_set`.** Chosen as reworked BIND + capped RECRUIT + one-shot
  PROTECT, matching the member-ability audit's recommended small set.
- **Outnumber JSON shape.** The contract gives no explicit outnumber example;
  `type_a`/`type_b`/`gap` is accepted as canonical, with `type`/`against`/
  `value` aliases for compatibility with the data file.
- **5–6 player thresholds.** `Config.threshold_retune_pass` records the name of
  a retune pass; `validate_config` now raises `ConfigError` (not a warning) when
  5 or 6 players are used without one. The engine does not retune thresholds
  itself. `Config` also rejects fewer than 2 or more than 6 players, and
  `validate_config` rejects more players than distinct blueprints supplied.
- **BIND resolution.** Resolved once, after the target's turn-start draw. At
  most one obligation per target is kept; later BINDs log `bind_void`. The
  forced placement is capability-based (any matching unsealed card in hand),
  not a preselected card id. A seal on the bound department or no matching
  card logs an explicit void; obligations are never silently cleared.
- **PROTECT.** Cancels the first removal, replacement or CONVERT move attempt,
  spends the protection, and leaves the member in place. A purge skips
  protected members, spends their protection, logs the blocked attempt and
  re-checks the win against the resulting counts. A canceled replace does not
  place the substitute. Protection, permanence and CONVERT overrides are
  cleared when a card actually leaves a pile.
- **Purge resolution and attrition.** The special `post_purge` check fires only
  when the purged pile is one of the active player's REFUSE conditions.
  `purge_same_turn_win=False` (wait until the next start check) is valid only
  with `victory_check=start_of_turn`; an end-of-turn or both-boundary check on
  the purge turn would collapse it into a same-turn win, so `validate_config`
  rejects that combination. A general purge may hit non-REFUSE piles and may
  still satisfy an ordinary configured end-of-turn check, but never the special
  post-purge win. `refusal_completion=attrition` never offers purge on a REFUSE
  department and requires `purge_same_turn_win=False` plus
  `labelled_diagnostic=True`. A post-purge victory still counts the purge as
  one action for the ending metrics.
- **Serialization and privacy.** Player views and their events never contain
  the RNG seed; only `get_debug_view` does. Player views include current public
  protection/anchor markers, seals, BIND capability/source state, enabled
  Influence for every seat, capability-count overrides and the per-turn
  RECRUIT cap state, but never deck order, discard contents or other players'
  keep choices. Card ids chosen from a private hand (BIND answers,
  draw-two-keep choices, DRAW-ability draws) are debug-only detail keys;
  during `PHASE_KEEP` only the active player's view includes `pending_keep`.
  `SimulationResult.to_dict()` is public-only with no
  view; `to_player_dict(viewer_id)` and `to_debug_dict()` are explicit.
  Anonymous placement attribution is flushed on any terminal outcome,
  including a truncated final round or mid-round victory.
- **Policies.** Not implemented in Phase 1, as assigned. `simulate_game`
  accepts any callable returning an action string or a `PolicyChoice(action,
  reason, tie_break)`; the engine records the reason only in debug events.
