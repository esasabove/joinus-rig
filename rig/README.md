# JoinUs simulation rig

Local debugging/playable rig. The browser renders views from
`rig/server.py`, which uses the authoritative engine in `simulation/engine.py`
and server-side policies in `simulation/policies.py`. The rejected prototype
in `../browser/` is not used.

## Run

```bash
cd ~/opencode-home/projects/joinus
python3 rig/server.py --port 8765
# open http://127.0.0.1:8765/
```

Loopback only. Seats can be Human or Agent (per-seat policy selectable);
agent-only games start paused for Step/Run. Human pass-and-play shows a cover
screen before revealing the active player's hand/blueprint. The objective
panel shows live condition progress; clicking any card previews its
department, effect and Leader/Member flavour quotes; Hint ranks legal moves
with draw-help odds from public information only. The omniscient checkbox
shows a labelled debug view (all hands/blueprints/deck, agent rationale).

## Tests

```bash
python3 -m unittest discover -s simulation -p 'test_*.py'
~/opencode-home/job-search/.venv/bin/python rig/test_rig.py
python3 -m simulation.run_batch --seeds 200 --variants baseline,mixed_effects --mixes all_greedy
```

Latest results: `simulation/results/RESULTS.md` (mixed member effects
53.8% vs baseline 41.6% greedy victories at 1,000 seeds/cell).
