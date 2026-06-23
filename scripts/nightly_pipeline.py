#!/usr/bin/env python3
"""Nightly White Wolf pipeline: health → engine → report → AI → export → delivery."""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def run_step(label: str, command: list[str], optional: bool = False) -> int:
    print(f"\n=== {label} ===")
    result = subprocess.run(command, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        msg = f"FAILED: {label} (exit {result.returncode})"
        if optional:
            print(f"Warning: {msg}", file=sys.stderr)
            return 0
        print(msg, file=sys.stderr)
    return result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Run nightly White Wolf intelligence pipeline.")
    parser.add_argument("--date", help="Process date YYYY-MM-DD (default: today).")
    parser.add_argument("--dry-run-delivery", action="store_true")
    parser.add_argument("--skip-delivery", action="store_true")
    parser.add_argument("--skip-gemini", action="store_true")
    parser.add_argument("--skip-export", action="store_true")
    args = parser.parse_args()

    py = sys.executable
    date_arg = args.date or datetime.now().astimezone().date().isoformat()
    date_flag = ["--date", date_arg]

    steps = [
        ("Frigate health check", [py, "check_frigate_health.py"], False),
        ("Event engine", [py, "event-engine/white_wolf_event_engine.py", *date_flag], False),
        ("Chief of Staff report", [py, "chief-of-staff/dogs_chief_of_staff.py", *date_flag], False),
    ]
    if not args.skip_gemini:
        steps.append(("Gemini clip analysis", [py, "content-engine/gemini_analyzer.py", *date_flag], True))
    if not args.skip_export:
        steps.append(("Highlight export", [py, "content-engine/export_highlights.py", *date_flag], True))

    for label, command, optional in steps:
        code = run_step(label, command, optional=optional)
        if code != 0 and not optional:
            return code

    if not args.skip_delivery:
        delivery_cmd = [py, "chief-of-staff/send_report.py", *date_flag]
        if args.dry_run_delivery:
            delivery_cmd.append("--dry-run")
        code = run_step("Report delivery", delivery_cmd, optional=True)
        if code != 0:
            print("Delivery skipped or failed (configure .env for Telegram/email).", file=sys.stderr)

    print(f"\nNightly pipeline complete for {date_arg}.")
    print(f"Dashboard: http://127.0.0.1:8787")
    return 0


if __name__ == "__main__":
    sys.exit(main())
