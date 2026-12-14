#!/usr/bin/env python3
"""Playwright smoke test for the JoinUs rig.

Run: ~/opencode-home/job-search/.venv/bin/python rig/test_rig.py
"""
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

PORT = 8773
BASE = f"http://127.0.0.1:{PORT}/"
ROOT = Path(__file__).resolve().parent.parent


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def main():
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "rig" / "server.py"), "--port", str(PORT)],
        cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(BASE, timeout=1)
                break
            except Exception:
                time.sleep(0.2)
        errors = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE)

            # Agent-only: start paused, run to a timeout outcome.
            for i in range(4):
                page.locator(f'[data-seat-kind="{i}"]').select_option("agent")
            page.get_by_test_id("seed").fill("42")
            page.get_by_test_id("start").click()
            page.wait_for_function(
                "() => document.getElementById('status').textContent.includes('Phase')")
            steps_before = page.locator("#log").inner_text()
            page.get_by_test_id("step").click()
            page.wait_for_function(
                "(before) => document.getElementById('log').innerText.length > before",
                arg=len(steps_before))
            page.get_by_test_id("run").click()
            page.wait_for_selector('[data-testid="outcome"]', timeout=30000)
            outcome = page.locator('[data-testid="outcome"]').inner_text()
            check("Game over" in page.locator("#status").inner_text(),
                  f"agent game did not finish: {outcome}")
            check(page.locator(".dept").count() == 7, "expected 7 departments")

            # Human seat: cover hides private info until revealed; legal action works.
            page.reload()
            page.get_by_test_id("start").click()
            page.wait_for_selector("#cover:not([hidden])", timeout=10000)
            check(not page.locator("#private").is_visible(),
                  "private hand/blueprint visible before reveal")
            page.get_by_test_id("revealhand").click()
            check(page.locator("#private").is_visible(), "private panel not shown after reveal")
            objective = page.locator('[data-testid="objective"]').inner_text()
            check("Your objective" in objective and "Distance to win" in objective,
                  f"objective panel incomplete: {objective[:200]!r}")

            # Card preview: flavour quotes + department badge, no longer tooltip-only.
            page.locator(".handcard").first.click()
            preview = page.locator('[data-testid="preview"]').inner_text()
            check("LEADER:" in preview and "MEMBER:" in preview,
                  f"preview missing flavour quotes: {preview[:200]!r}")
            check("→" in preview, "preview missing department badge")

            # Hint: ranked legal move + odds, without opponent hand cards.
            gid = page.evaluate("gameId")
            dbg = page.evaluate("""async (gid) => {
              const st = await (await fetch('/api/state?game=' + gid + '&debug=1')).json();
              const cat = await (await fetch('/api/catalog')).json();
              const names = {}; for (const c of cat.cards) names[c.id] = c.name;
              return st.view.players.filter(p => p.id !== st.view.seat)
                .flatMap(p => (p.hand || []).map(id => names[id]));
            }""", gid)
            page.get_by_test_id("hint").click()
            page.wait_for_selector("#hints div", timeout=10000)
            hints = page.locator('[data-testid="hints"]').inner_text()
            check("Distance to win" in hints and "%" in hints,
                  f"hint panel incomplete: {hints[:200]!r}")
            for name in dbg:
                check(name not in hints, f"hint leaked opponent hand card {name}")
                check(name not in page.locator("#playerslist").inner_text(),
                      f"player list leaked opponent hand card {name}")
            check("Place" in page.locator("#legal").inner_text(),
                  "legal actions are not human-readable")
            legal = page.locator("#legal button:not([disabled])")
            check(legal.count() >= 1, "human has no enabled legal action")
            legal.first.click()
            page.wait_for_function(
                "() => document.getElementById('status').textContent.includes('Turn')")
            check(not errors, f"JS errors: {errors}")
            browser.close()
    finally:
        proc.terminate()
    print("PASS: agent-only step/run finishes; human cover+reveal+legal action works; no JS errors")


if __name__ == "__main__":
    main()
