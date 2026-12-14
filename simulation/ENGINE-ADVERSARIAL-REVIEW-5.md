# Adversarial review #5 — targeted verification of the REFUSE compatibility guard

Scope: `simulation/CONTRACT.md`, `simulation/engine.py`, `simulation/test_engine.py`,
`simulation/ENGINE-GAPS.md`, `simulation/ENGINE-ADVERSARIAL-REVIEW-4.md`.
Read-only: **no project code, data or docs were modified.** Repro scripts were
written to the session temp dir. Line refs are to the files as read here.

## Bottom line

**No BLOCKER remains from the change under review.** Review #4's LOW finding
(`permanent_first_member` + `purge_scope="whole_pile_1_3"` silently allowing an
unwinnable REFUSE blueprint) is closed: the config is now rejected through all
three entry points, every accepted `permanent_first_member`+REFUSE config can
clear the refused pile, and the 70-test suite passes.

One **pre-existing LOW of the same class** survives in a *different* anchor cell
(`pile_5_plus_immovable` + `whole_pile_1_3`). It was not introduced by this
guard, does not touch the canonical baseline, and does not block Phase 2 unless
that variant cell is enumerated (see Findings).

## What changed (confirmed against review #4)

- `engine.py:714-722` — `validate_config`: when `anchor_rule == "permanent_first_member"`
  and any blueprint has a REFUSE condition, require `refusal_completion == "purge"`
  **and** `purge_scope == "whole_pile_any_height"`; otherwise `ConfigError`. The
  `blueprints is None` default-blueprint load at `engine.py:674-679` is intact, so
  the guard cannot be skipped by omitting the blueprint list (original review L1).
- `test_engine.py:1102-1111` — `test_validate_config_loads_default_blueprints`
  now asserts rejection of both `up_to_3_members` and `whole_pile_1_3` under
  `permanent_first_member`, using the default REFUSE-bearing blueprints.
- `CONTRACT.md:216-218` and `ENGINE-GAPS.md:41-43` state the same constraint.
- No transition code changed; the guard only rejects configs before setup.

## Verification

- **Suite:** `python3 -m unittest discover -s simulation -p 'test_*.py'` from the
  project root: **70 tests, OK, 0.106 s** — same count as review #4 (the fix
  clarified an existing test rather than adding one). Guard test passes in isolation.
- **Review-4 repro rejected** via `validate_config`, `new_game` and
  `simulate_game` with an explicit REFUSE blueprint: all three raise `ConfigError`.
- **Reachability (independent greedy action search, refused piles of height 4 and 5):**
  every accepted `permanent_first_member`+REFUSE config clears the pile — full
  purge removes the permanent first member (`engine.py:1224-1227`), including under
  `seeded_one_each`, `purge_same_turn_win=False`, and either arrival boundary.
  All accepted configs with *no* REFUSE blueprint remain accepted.
- **Fuzz:** 432 axis combinations (anchor × purge scope × refusal completion ×
  purge-same-turn × victory check × starting cult × removal scope), 184 accepted,
  ×2 seeds: all terminated, `check_invariants` clean, no exceptions.
- **Contradiction scan:** no new contradiction. The guard matches `CONTRACT.md`
  and `ENGINE-GAPS.md` verbatim in substance, and does not reject the canonical
  baseline (`anchor_rule="removable_anchor"`).

## Finding — LOW, pre-existing (not introduced by the guard)

`anchor_rule="pile_5_plus_immovable"` + `purge_scope="whole_pile_1_3"` +
`refusal_completion="purge"` is **accepted** (`validate_config` raises nothing),
but a REFUSE pile that reaches height 5 has **no legal reducing action**:
`_purge_actions_for` (`engine.py:926-928`) refuses purges above height 3, normal
removal skips piles ≥5 (`engine.py:896-897`), and CONVERT also excludes ≥5 piles
(`engine.py:1107-1108`). Verified at height 5, empty and seeded starts, with both
`removal_scope="remove_1"` and `removal_scope="purge_whole_pile"`, and with
`purge_same_turn_win` true/false: zero reducing actions, blueprint permanently
unreachable. Same shape as review #4's finding, but it predates and is untouched
by this guard; canonical baseline unaffected.

Related, expected: `pile_5_plus_immovable` + `refusal_completion="attrition"` also
leaves a ≥5 REFUSE pile unreachable, but attrition is already a labelled
diagnostic (`labelled_diagnostic=True`, `refusal_completion="attrition"`), so this
is a known limitation rather than a silent cell.

If Phase 2 plans to enumerate the `pile_5_plus_immovable` × `whole_pile_1_3` cell,
extend the same guard to any anchor that can make a pile unremovable, or label
that cell a diagnostic. No code change was made here.

Also informational (deliberate, not a finding): a `seal_one_department` by another
player on the REFUSE capability blocks the refused player's purge entirely —
the contract defines seals as blocking purges by other players.

## Verdict

Ship Phase 1 / proceed to Phase 2: **no blocker remains from the reviewed fix.**
Review #4's LOW is closed and no new contradiction or regression was found. The
residual `pile_5_plus_immovable` + `whole_pile_1_3` LOW should be handled only if
that specific variant cell is scheduled for measurement.
