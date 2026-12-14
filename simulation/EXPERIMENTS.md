# JoinUs simulation experiment protocol

**Status:** protocol draft; do not run balance batches until the engine passes
the current adversarial review gate.

## What the simulator can establish

The simulator can measure termination, win/timeout rates, seat and blueprint
bias, denial frequency, and sensitivity to rule variants under declared bot
policies. It cannot establish that the game is fun or that real players behave
like the bots. Treat results as evidence about mechanics, then use the HTML rig
for human playtests.

## Candidate comparison baseline

Use the first comparison baseline in `CONTRACT.md`: empty cult, four players,
start-of-turn check with same-turn win after a REFUSE purge, one basic place or
remove action, shared discard, reveal after a positive condition, one immediate
bonus action, no member keywords, and a finite clock.

Four players and a 12-turn-per-player clock are experiment settings, not user
decisions. Use the nine blueprint candidates as a starting set; they were not
validated for an empty cult. Record all rule configuration and data hashes with
each run.

## Policies

Policies receive only `get_player_view` and sorted legal actions. Normal policy
runs must not access the seed, debug view, or opponents' unrevealed blueprints.
Policy selection is server-side.

1. **Random legal:** choose among legal actions without using blueprint
   information. Make the tie-break reproducible and independent of the hidden
   deal seed.
2. **Blueprint greedy:** choose the legal action with the greatest improvement
   in the acting player's own summed blueprint shortfall. Resolve ties by a
   deterministic, documented ordering.
3. **Opportunistic:** prioritize its own blueprint; when an action is equal in
   own progress, prefer one that does not make an unrevealed opponent's likely
   plan easier, using only public history and revealed blueprints.
4. **Public blocker:** first block a revealed opponent who is one condition from
   winning; otherwise use public actions to estimate the leading unrevealed
   threat. Record the estimate and rationale; do not access hidden blueprints.
5. **Public kingmaker stress policy:** deliberately favor the most publicly
   advanced rival when the policy's own blueprint is not competitive. This is a
   stress case, not a model of ordinary human behavior.
6. **Omniscient blocker upper bound:** may inspect hidden blueprints, but must be
   labelled `omniscient` and excluded from normal balance claims.

These are deterministic heuristics, not optimal solvers. Report policy identity,
knowledge mode, exact opponent mix, and tie-break behavior with every result.

## Experiment sequence

### A. Engine stress and finite-game check

- Run every compatible rules configuration through seeded, random-legal games.
- Sweep the configured round caps and both empty/seeded starting-board
  diagnostics.
- Include empty deck, exhausted reveal draws, forced BIND, protected purge,
  sealed departments, and anonymous partial-round endings.
- Stop the batch and fix the engine if any game raises, violates card-zone
  conservation, or fails to terminate by win or cap.

### B. Baseline behavior

Run 3-, 4-, 5-, and 6-player games as separate strata. For each, report blueprint
thresholds, hands/cards drawn per seat, deck-exhaustion turn, win/timeout rates,
and confidence intervals. The current thresholds are a 4-player candidate set;
5–6 player runs require their own named threshold-retune pass.

Compare:

- all blueprint-greedy;
- mixed table: one each random, greedy, and public blocker at four players;
- public kingmaker stress cases;
- omniscient blockers as an upper-bound diagnostic only.

Rotate blueprint assignments through seats using paired seeds. An unpaired
seat-win table is descriptive, not evidence of seat advantage.

### C. One-family-at-a-time variant screening

Keep the core data and policy mix fixed while screening:

- start/end/both victory checks and same-turn/wait purge resolution;
- reveal triggers and powers;
- one-card removal, purge scopes, mandatory substitution, and removal
  destinations;
- removable/permanent/dug-in anchors and reveal seals;
- no member effects, RECRUIT, PROTECT, BIND, mixed small set, and compatible
  legacy/movable-capability branch;
- named versus anonymous round-end attribution;
- clock limits and timeout outcomes.

Do not run the full Cartesian product. Screen 500 matched seeds per compatible
setting, then run 5,000 matched seeds for finalists. Test interaction pairs for
the top-performing and worst-performing variants, especially:

- purge resolution × victory timing;
- PROTECT × purge/substitution;
- seal × BIND/CONVERT;
- reveal power × clock;
- removal destination × blueprint type.

The fixed 8-card row/FLIP design is a different game model. Only implement and
compare it if the stacked-department model fails structural tests; do not blend
its results into the same tournament.

### D. Tuning

Change one mechanic family at a time and rerun matched seeds. Keep a table of
before/after results with data/config hashes. Tune player-count-specific
thresholds separately. Do not select a target game length on the model's behalf;
report distributions and ask Eric to choose a target before freezing a ruleset.

## Required report

For each setting, report:

- sample count, seed range, configuration, policy mix, and knowledge mode;
- victory, draw, and closest-blueprint timeout rates with Wilson 95% intervals;
- wins by blueprint and seat, with paired seat rotations;
- median and p25/p75 turns to end, split by ending type;
- reveal, place, remove, purge, RECRUIT, PROTECT, BIND, and DRAW rates;
- deck exhaustion turn and cards drawn per seat;
- public-board repeat counts, no-board-change streaks, and supply-insufficient
  flags;
- action sequences for any unexpectedly dominant or repetitive outcome.

Flag for investigation—not automatic rejection—any blueprint with zero wins in
5,000 games, any policy with a large advantage in the balanced mixed tournament,
any variant with frequent timeout, or any repeated no-board-change pattern.
These are diagnostics, not user-selected acceptance thresholds.

## Decision gate

Only proceed to the HTML rig when:

1. the engine and variant matrix pass adversarial review;
2. all tested games terminate by win or clock with no invariant failures;
3. results identify the fastest, slowest, and most denial-prone configurations;
4. balance claims are limited to tested policy mixes and player counts.

Simulation does not certify fun. The HTML rig must make it easy to run the same
ruleset with humans and bots, inspect hidden information in an explicit debug
view, and collect human feedback before calling the game fun or balanced.
