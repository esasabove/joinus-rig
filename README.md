# JoinUs — testing rig

Cards-only social-deception game prototype: secret Leader blueprints,
member cards building a public cult by department, place/remove/purge,
reveal-for-power, hints with draw odds. This repo contains the deterministic
rules engine (`simulation/`), server-side bot policies + batch runner, and
the HTML testing rig (`rig/`) that renders player views from the engine.

## Test it from anywhere

### Option 1 — GitHub Codespaces (easiest, private)
1. Open this repo on GitHub → **Code → Codespaces → Create codespace**.
2. In the codespace terminal:
   ```bash
   python3 rig/server.py --port 8765
   ```
3. Open the forwarded **JoinUs testing rig** port (8765) preview in your
   browser or phone. Access requires your GitHub login.

### Option 2 — Any container host (Render / Fly.io / Railway…)
Deploy from this repo using the included `Dockerfile`. The host sets `PORT`;
binds `0.0.0.0`. Set `JOINUS_ALLOW_DEBUG=1` only if access is otherwise
restricted — the omniscient debug view is refused on non-loopback binds by
default.

```bash
docker build -t joinus-rig .
docker run -p 8765:8765 joinus-rig   # then http://localhost:8765/
```

### Option 3 — Local
```bash
python3 rig/server.py --port 8765    # http://127.0.0.1:8765/
```

## Verify
```bash
python3 -m unittest discover -s simulation -p 'test_*.py'
python3 -m simulation.run_batch --seeds 200 --variants baseline,mixed_effects --mixes all_greedy
~/opencode-home/job-search/.venv/bin/python rig/test_rig.py   # Playwright; local path only
```
