"""Capture README screenshots of the review UI with Playwright.

Usage: start the API and UI, run the agent on the queue, then
    python scripts/screenshots.py --base http://localhost:3000 --item WI-E02
"""

from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent.parent / "docs" / "img"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://localhost:3000")
    ap.add_argument("--item", default="WI-E02", help="a work item that is pending approval")
    ap.add_argument("--done", default="WI-E13", help="an item whose trace shows a guardrail block")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1480, "height": 960}, device_scale_factor=2)
        page.goto(f"{args.base}/", wait_until="networkidle")
        page.wait_for_selector("table tbody tr")
        page.screenshot(path=str(OUT / "queue.png"), full_page=True)
        page.goto(f"{args.base}/items/{args.item}", wait_until="networkidle")
        page.wait_for_selector(".trace li")
        page.screenshot(path=str(OUT / "item.png"))
        page.get_by_role("button", name="invoice:INV-", exact=False).first.click()
        page.wait_for_selector(".drawer table")
        page.screenshot(path=str(OUT / "evidence.png"))
        page.goto(f"{args.base}/items/{args.done}", wait_until="networkidle")
        page.wait_for_selector(".trace li")
        blocked = page.locator(".trace li.fail").first
        if blocked.count():
            blocked.scroll_into_view_if_needed()
        page.locator(".panel:has(.trace)").screenshot(path=str(OUT / "trace.png"))
        page.goto(f"{args.base}/activity", wait_until="networkidle")
        page.screenshot(path=str(OUT / "activity.png"))
        browser.close()
    print(f"wrote screenshots to {OUT}")


if __name__ == "__main__":
    main()
