# JoinUs simulation contract

**Purpose:** shared contract for the rules engine, Monte Carlo runner, and HTML
debugging rig. The engine is the only authority for state transitions.

## Canonical design

- Seven fixed capabilities: `publicity`, `social_pressure`, `thought_reform`,
  `leadership`, `behaviour_modification`, `financial_extortion`,
  `physical_control`.
- A deck member's capability never changes. It joins the matching public
  department.
- The canonical cult starts empty; one first member creates each department.
- Leader blueprints remain private until their player reveals or wins.
- Hands remain private; the public cult and public actions are visible.
- A player wins if all conditions on their blueprint are true at the configured
  win-check boundary.
- A reveal activates a power but does not itself end the game.
- Every game has a finite round cap and an explicit timeout outcome.

The 84 member cards and nine blueprint candidates come from
`redesign/SOLUTION-CARDS.md` and `redesign/SOLUTION-BLUEPRINTS.md`. Their
thresholds are candidates, not validated for an empty start.

## Data schema

Member card:

```json
{
  "id": "lovebomber",
  "name": "THE LOVEBOMBER",
  "capability": "social_pressure",
  "keyword": "recruit",
  "leader_text": "...",
  "member_text": "..."
}
```

Blueprint:

```json
{
  "id": "north_star",
  "name": "North Star",
  "conditions": [
    {"kind": "need", "type": "social_pressure", "value": 6},
    {"kind": "need", "type": "publicity", "value": 2},
    {"kind": "refuse", "type": "physical_control"}
  ],
  "reveal_power": "extra_action"
}
```

Allowed condition kinds: `need` (`pile >= value`), `outnumber`
(`pile[type_a] >= pile[type_b] + gap`), and `refuse` (`pile == 0`).
Blueprint evaluation is a pure function of the blueprint and public board.

For the reveal trigger **positive condition met**, only `need` and `outnumber`
conditions count: a condition is positive exactly when its predicate is true.
`refuse` never counts as a positive condition. The `one condition short` trigger
means exactly two of the three blueprint conditions are true.

## Candidate ability semantics

These are testable interpretations, not final card rules:

- **RECRUIT:** after placement, may place one extra member from hand; at most
  one extra placement per player turn.
- **TAKE:** take one Influence from the player on the left; only legal when the
  Influence economy is enabled.
- **DRAW:** draw one member card.
- **BIND:** the next player in seat order must place a member of this
  capability if they have one after their turn-start draw; otherwise the effect
  is void. At most one unresolved BIND may exist per target; later BINDs are
  void and logged. No payment clause.
- **PROTECT:** the first attempt to remove or move this member, including during
  a purge, is canceled; then its protection is spent. A purge still removes
  unprotected members in the department, but leaves protected members in place.
  A canceled remove/replace action does not place the substitute. The attempt
  and protection state are public.
- **CONVERT:** excluded from the fixed-capability model. It can only be tested
  in a separate model variant that explicitly chooses whether a moved member
  counts by printed capability or current department.

Effects resolve once on placement except PROTECT, which waits for its first
removal/move attempt. Reject `all_six_legacy` with Influence disabled, and
reject CONVERT in the canonical fixed-capability model.

In the movable-capability variant, CONVERT may not move a permanent first
member, move a member from a pile of height 5 or more when the
`pile_5_plus_immovable` rule is active, or move a member into/out of a department
sealed against that player. If no eligible member/department exists, the ability
is a logged no-op. REFUSE evaluates the blueprint's scoring count: in movable
mode this uses the configured CONVERT counting rule, not raw physical pile
membership.

- **Seal one department:** the revealing player may permanently seal one
  department named on their Leader blueprint. Other players cannot place into,
  remove from, purge, or move members into/out of that department for the rest
  of the game; the revealer is not blocked by their own seal. An already sealed
  department cannot be targeted again.

## Engine surface

The implementation may use dataclasses internally, but must provide equivalent
operations:

- `new_game(config, seed, catalog, blueprints)` — deterministic setup.
- `legal_actions(game, player_id)` — legal choices for the current phase.
- `apply_action(game, player_id, action)` — validate and apply one choice.
- `advance_turn(game)` — resolve turn boundary, win timing, seat, and round cap.
- `get_player_view(game, viewer_id)` — player-safe serialized view; viewer ID
  is mandatory.
- `get_debug_view(game)` — explicitly omniscient view with no default path.
- `SimulationResult.to_dict()` — public outcome and public events only; it must
  not silently include any player's private view.
- `SimulationResult.to_player_dict(viewer_id)` — player-private output requires
  an explicit viewer ID.
- `SimulationResult.to_debug_dict()` — explicit omniscient serialization.
- `simulate_game(config, seed, policies, ...)` — run one game and return result
  plus structured events.

Win check semantics:

- `start_of_turn`: check the active player's blueprint before drawing.
- `end_of_turn`: check the active player's blueprint after the normal action,
  reveal decision, and all bonus effects.
- `both`: perform both checks.
- `purge_same_turn_win=true`: after a legal purge, check the purging player's
  blueprint immediately only when the purged department is one of that
  blueprint's REFUSE conditions. This is the only way a static REFUSE blueprint
  may win under a start-only check. A general purge of another department does
  not receive a special post-purge win check.
- `purge_same_turn_win=false`: the REFUSE purge does not cause a victory on the
  purge turn. This “wait until next start check” variant is compatible only
  with `victory_check=start_of_turn`; reject it with end-of-turn or both-boundary
  checks, which would otherwise collapse it into a same-turn win.
- Keep `start_of_turn` without purge as a labelled attrition diagnostic, not
  evidence that the game is balanced.
- `refusal_completion=attrition` forbids purging a REFUSE department and
  requires `purge_same_turn_win=false`. Other purge variants may be tested only
  on non-REFUSE departments and may not trigger the special immediate
  post-purge victory check. Configured start/end boundary checks still apply
  normally.

The player whose turn it is is the only player checked at a boundary; there is
no automatic win for an inactive player. Each game logs a public victory event
and ends as soon as the configured check succeeds.

Every event records turn, player, action, public effect, and any hidden effect
without exposing hidden fields in a player view. Policy actions also record a
debug-only rationale. Policy selection and tie-breaking remain server-side.

Automatic victory checks are the first version's contract; there is no false
claim or challenge rule unless a separately named variant adds one. Record the
win as a public `victory` event. A human interface may show the winning player
their proof/reveal screen before showing the result to everyone.

## Candidate variants

All variants must be explicit configuration values; do not bury them in
heuristics. The current working baseline is in **bold**; it remains a
testable proposal, not user-approved final rules.

| Area | Candidate values |
| --- | --- |
| Starting cult | **empty**; seeded-one-each diagnostic control |
| Victory check | **start of active turn**; end of active turn after all effects; both boundaries |
| Refusal completion | **purge the refused department**; one-card attrition only (diagnostic); purge only at pile height 1–3 |
| Purge resolution | **same-turn win check after purge**; wait until next start check |
| Reveal trigger | **at least one positive condition met**; any time; exactly one condition short |
| Positive condition | `need` is positive at `pile >= value`; `outnumber` at `a >= b + gap`; `refuse` is never positive |
| Reveal power | **one immediate extra basic action**; draw 2 keep 1; persistent extra action; none; seal one named department |
| Main action | **place 1**; remove 1 |
| Removal rule | **remove 1 to shared discard**; purge whole eligible department; mandatory substitute one removed + one placed; remove 1 to original placer’s hand |
| Anchor / pile growth | removable anchor; permanent first member except purge; pile of 5+ cannot be removed |
| Member effects | none; capped recruit; one-shot protect; reworked bind; mixed small set; legacy effects only in compatible economy variants |
| Influence economy | disabled; enabled with income 1/turn, cap 5, pull cost 2 |
| Placement attribution | **public named turn**; simultaneous anonymous round-end reveal |
| Clock | 8, 10, 12, or 15 turns per player; timeout is draw or closest blueprint |
| Denial safeguard | none; mandatory substitution; reveal seals one named department |
| Alternative core | stacked departments; separate fixed 8-card row/FLIP model, only if the stacked model fails structural tests |

First comparison baseline: empty start; one main placement or removal action;
shared discard for removed members; purge the whole refused department as a
separate main action; a same-turn victory check after purge; start-of-turn win
checks otherwise; reveal after one positive condition with one immediate bonus
action; no member keywords; finite clock. These are experimental defaults, not
approved final rules.

`closest blueprint` distance is the sum of condition shortfalls:

- NEED: `max(0, required - actual)`.
- OUTNUMBER: `max(0, denominator + gap - numerator)`.
- REFUSE: number of members in the refused department.

At timeout, lowest distance wins; tied players share the result. Report timeout
winners separately from players who satisfy their full blueprint.

Use fractional experiments: screen variants one family at a time, then test
important interactions. Do not run or interpret the full Cartesian product as
if it were a controlled experiment. Mark start-check/attrition-only runs as
diagnostics, not balance evidence: with REFUSE conditions, they are expected to
be highly vulnerable to re-addition unless a same-turn purge win is enabled.

### Compatibility constraints

- `all_six_legacy` requires Influence. `convert` is not valid while capability
  remains the fixed department identity; do not include it in a canonical
  six-keyword game.
- Original-placer return requires recording member ownership. It is a named
  test variant, not the shared-discard default.
- Distinguish `purge_pile_height_1_3` (whole pile may be purged only when its
  height is 1–3) from `purge_up_to_3_members` (remove up to three cards).
- `permanent_first_member` is compatible with REFUSE only when
  `purge_scope=whole_pile_any_height`; a pile-height-limited purge cannot clear
  a REFUSE department after it grows beyond its limit.
- `pile_5_plus_immovable` + REFUSE + `purge_scope=whole_pile_1_3` is rejected:
  at height ≥5 removal/CONVERT are blocked while that purge cannot apply. Other
  purge scopes can reduce such a pile and remain legal.
- Reject incompatible config combinations explicitly before starting a game.
- `seal_one_department` may target only a capability named in the revealing
  player's blueprint; seals also block forced BIND placement.
- Blueprint thresholds calibrated for four players must not be reused at five
  or six players without a separate, named retune pass. Report deck exhaustion
  and per-seat draw counts at every player count.
- Anonymous round-end reveal changes attribution only; each card's capability
  still determines its department.
- The fixed-row/FLIP model is a distinct rules branch, not a balance parameter
  for stacked departments; report it separately.

## Agent policies

At minimum: random legal action, own-blueprint greedy, opportunistic,
public-information blocker, public-information kingmaker, and an explicitly
omniscient blocker upper-bound policy. Each policy declares `knowledge` as
`public_only` or `omniscient`; normal balance batches use `public_only`.
Policies may use public event history, own hand, own blueprint, and revealed
blueprints only unless the run is labelled omniscient. Each policy returns a
debug-only reason and deterministic tie-break key with its action.

## Required metrics

- Wins by blueprint and seat; draws and timeout rate.
- Turns and actions to ending; reveal timing and usage.
- Placements, removals, purges, and ability use.
- Exact state-configuration repeats (board, hands, deck/discard, actor, phase,
  reveal/economy state) and public-board repeats, reported separately.
- Longest streak of consecutive turns with no change to public department
  counts; “deadlock” means no legal non-pass action before the round cap.
- Supply-insufficient flags: at turn `t`, remaining copies of a required type
  in deck plus all hands are fewer than the player's remaining NEED shortfall.
  This is a supply flag, not proof the blueprint was unreachable.
- Policy advantage in a fixed, named mixed tournament; paired seat rotations
  keep blueprint/seat effects separate. Report the mix and knowledge model.
- Kingmaking proxy: record when a non-winner's action completes the winner's
  final unmet condition; do not present this as proof of intent.
- Results split by policy mix, player count, rule variant, and seed range.
- Cards drawn per seat and the turn/round when the draw deck is exhausted.
- Sample count and Wilson 95% confidence intervals for rates.
- Cross-process deterministic replay, using sorted action lists and stable JSON
  serialization.
- Exact continuation-state keys include public board, every card zone, current
  player, turn and round counters, phase, timed effects, economy/reveal state,
  board-card ownership, full configuration, policy-relevant public-history
  digest, PRNG state, and stable content hashes for the card catalog and
  blueprints. Do not include the original seed in the digest: the current PRNG
  state and card order determine continuation. Report public-board repeats
  separately; do not call those exact-state loops.

Paired seat testing rotates the same blueprint assignment through each seat for
the same seed. Unpaired seat win rates are descriptive only.

The primary comparison is a fixed, named mixed tournament with balanced policy
seats. For four players, evaluate a focal policy against one each of random,
greedy, and public-information blocker; rotate seats and blueprint assignments
for every seed. Run a round-robin comparison separately. For other player counts,
rotate the same policy pool as evenly as possible and publish the exact mix.
Report policy win shares and confidence intervals; do not infer a dominant
strategy from games against all-random opponents. Track kingmaking proxies
separately from win rate: notably, whether a non-winner's action supplied the
winner's final unmet condition. This does not establish intent.

## Finite game guarantee

Every game ends at a win or configured round cap. Policies cannot prevent
`advance_turn` from reaching that cap, and invalid actions are rejected without
changing state. No timeout result is described as a win unless that timeout
variant explicitly defines one.

## Browser privacy

- A player view contains that player's hand and blueprint only, plus public
  state.
- Public state includes current protection/anchor markers, sealed departments,
  and pending/forced BIND capability and source-seat information. During a
  private keep phase, only the active player sees their pending keep choices.
- When enabled, Influence is public for every player. Public views also include
  capability-count overrides and the current RECRUIT-per-turn cap state needed
  by public-information policies.
- An unrevealed opponent's hand and blueprint never appear in player-safe JSON.
- Player HTTP endpoints must call only `get_player_view(game, viewer_id)`.
- `get_debug_view(game)` is the only omniscient path and is clearly labelled in
  the UI.
- Never send omniscient state to the browser and filter it in JavaScript.
- Player views and public event text must not contain the RNG seed or other
  setup material that would let a player reconstruct hidden deals. Seed belongs
  only in debug output and experiment records.
- Event details must not expose card IDs selected from another player's private
  hand or a private keep choice. Publish capability/action information only;
  include those card IDs in debug-only fields.
- Pass-and-play must cover the screen before handing control to another human.
- In anonymous-placement games, publish pending attribution at game end even
  when the final turn cap truncates a round or a victory occurs mid-round.
