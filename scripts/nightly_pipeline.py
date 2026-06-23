#!/usr/bin/env python3
"""Nightly White Wolf pipeline: health → engine → report → delivery."""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def run_step(label: str, command: list[str]) -> int:
    print(f"\n=== {label} ===")
    result = subprocess.run(command, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        print(f"FAILED: {label} (exit {result.returncode})", file=sys.stderr)
    return result.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description="Run nightly White Wolf intelligence pipeline.")
    parser.add_argument("--date", help="Process date YYYY-MM-DD (default: today).")
    parser.add_argument("--dry-run-delivery", action="store_true", help="Preview delivery only.")
    parser.add_argument("--skip-delivery", action="store_true")
    args = parser.parse_args()

    py = sys.executable
    date_arg = args.date or datetime.now().astimezone().date().isoformat()
    date_flag = ["--date", date_arg]

    steps = [
        ("Frigate health check", [py, "check_frigate_health.py"]),
        ("Event engine", [py, "event-engine/white_wolf_event_engine.py", *date_flag]),
        ("Chief of Staff report", [py, "chief-of-staff/dogs_chief_of_staff.py", *date_flag]),
    ]

    for label, command in steps:
        code = run_step(label, command)
        if code != 0 and label == "Frigate health check":
            print("Warning: Frigate health check failed; continuing pipeline.", file=sys.stderr)

    if not args.skip_delivery:
        delivery_cmd = [py, "chief-of-staff/send_report.py", *date_flag]
        if args.dry_run_delivery:
            delivery_cmd.append("--dry-run")
        code = run_step("Report delivery", delivery_cmd)
        if code != 0:
            return code

    print(f"\nNightly pipeline complete for {date_arg}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
