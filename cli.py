#!/usr/bin/env python3
"""Command line entry point - the same pipeline the web UI drives.

    python cli.py --url https://www.saucedemo.com \
                  --user standard_user --password secret_sauce \
                  --requirements samples/login_requirements.txt \
                  --excel samples/test_data.xlsx
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from backend.config import settings
from backend.models import RunConfig
from backend.pipeline import run_pipeline

COLORS = {"stage": "\033[36m", "err": "\033[31m", "ok": "\033[32m", "off": "\033[0m"}


def main() -> int:
    p = argparse.ArgumentParser(description="AI-driven Playwright test automation")
    p.add_argument("--url", required=True, help="application under test")
    p.add_argument("--user", default="", help="test username")
    p.add_argument("--password", default="", help="test password")
    p.add_argument("--requirements", default="", help="requirement text, or a path to a .txt/.md file")
    p.add_argument("--excel", default="", help="path to an .xlsx of test cases / data sets")
    p.add_argument("--browser", default=settings.browser, choices=["chromium", "firefox", "webkit"])
    p.add_argument("--headed", action="store_true", help="show the browser window")
    p.add_argument("--dry-run", action="store_true", help="generate the spec but do not execute")
    p.add_argument("--screenshots", default="every-step", choices=["every-step", "on-failure", "off"])
    args = p.parse_args()

    requirements = args.requirements
    if requirements and Path(requirements).exists():
        requirements = Path(requirements).read_text(encoding="utf-8")
    if not requirements.strip() and not args.excel:
        p.error("provide --requirements and/or --excel")

    def on_event(event: dict) -> None:
        if event["type"] == "stage":
            print(f"\n{COLORS['stage']}▸ {event['message']}{COLORS['off']}")
        elif event["type"] == "log":
            msg = event["message"]
            color = COLORS["err"] if "ERROR" in msg or "failed" in msg.lower() else ""
            print(f"  {color}{msg}{COLORS['off'] if color else ''}")

    config = RunConfig(
        base_url=args.url,
        username=args.user,
        password=args.password,
        requirements=requirements,
        excel_path=args.excel or None,
        headless=not args.headed,
        browser=args.browser,
    )
    summary = run_pipeline(config, on_event=on_event, execute=not args.dry_run, screenshots=args.screenshots)

    run_dir = settings.runs_dir / summary.run_id
    print("\n" + "=" * 66)
    print(f"  {summary.status.upper()}  ·  {summary.passed}/{summary.total} passed  ·  "
          f"{summary.duration_ms / 1000:.1f}s")
    if summary.error:
        print(f"  error: {summary.error}")
    print(f"  report      {run_dir / 'report.html'}")
    print(f"  spreadsheet {run_dir / 'results.xlsx'}")
    print(f"  spec        {run_dir / 'generated.spec.ts'}")
    print("=" * 66)
    return 0 if summary.status == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
