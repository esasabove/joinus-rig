# Simulation results (first screen)

Engine: empty cult, 4 players, 12 turns each (48-turn cap), candidate
blueprint thresholds, server-side policies in `simulation/policies.py`.
Rates are for the tested bot mixes only — not human balance or fun.

## Baseline vs mixed member effects (1,000 seeds/cell, all-greedy)

| Variant | Victory before cap | Wilson 95% CI | Median end turn |
| --- | --- | --- | --- |
| baseline (`member_effects=none`) | 41.6% | 38.6–44.7% | 48 (cap) |
| `mixed_effects` (RECRUIT+PROTECT+BIND) | 53.8% | 50.7–56.9% | 46 |

Source: `confirm-1000.json`. CIs do not overlap under this bot mix; mixed
effects are the rig's default. Timeout outcome in the rig defaults to
"closest blueprint", so capped games still produce a winner.

## Variant screen (100 seeds/cell)

Source: `screen-variants-100.json`.

| Variant | all_greedy victory | mixed4 victory | Median (greedy) |
| --- | --- | --- | --- |
| baseline | 49% | 49% | 48 |
| end_check | 51% | 50% | 47.5 |
| both_checks | 51% | 50% | 47.5 |
| purge_wait | 45% | 47% | 48 |
| closest_timeout | 49% | 49% | 48 |
| mixed_effects | 60% | 54% | 39.5 |

## Baseline policy mixes (200 seeds/cell)

Source: `screen.json`: all_greedy 47.0%, mixed4 43.0%, all_random 1.0%
victory before cap; every game terminated by win or the 48-turn cap.

## Interpretation limits

- Bots are deterministic heuristics, not optimal or human play.
- 100-seed cells are screening only (±~10pp) — recheck the 1,000-seed result.
- Most baseline games reach the cap; thresholds/clock still need a human-
  chosen target and playtest before freezing rules.
- No infinite games observed in these batches.
