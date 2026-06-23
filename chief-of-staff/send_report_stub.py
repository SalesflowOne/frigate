#!/usr/bin/env python3
"""Nightly report delivery stub — prints what would be sent (no actual delivery)."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORTS_ROOT = PROJECT_ROOT / "reports"
ENV_PATH = PROJECT_ROOT / ".env"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Preview nightly White Wolf report delivery (Telegram/email stub)."
    )
    parser.add_argument(
        "--date",
        help="Report date YYYY-MM-DD (default: today local).",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="Explicit report path (default: latest white-wolf-pack-report for date).",
    )
    return parser.parse_args()


def load_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def find_report(report_date: date, explicit: Path | None) -> Path:
    if explicit:
        if not explicit.exists():
            raise FileNotFoundError(f"Report not found: {explicit}")
        return explicit
    candidate = REPORTS_ROOT / f"white-wolf-pack-report-{report_date.isoformat()}.md"
    if candidate.exists():
        return candidate
    reports = sorted(REPORTS_ROOT.glob("white-wolf-pack-report-*.md"), reverse=True)
    if reports:
        return reports[0]
    raise FileNotFoundError(f"No report found in {REPORTS_ROOT}")


def build_telegram_preview(report_text: str, max_chars: int = 3500) -> str:
    lines = report_text.splitlines()
    title = next((line for line in lines if line.startswith("# ")), "White Wolf Daily Pack Report")
    summary_lines = []
    for line in lines:
        if line.startswith("## "):
            summary_lines.append(line.removeprefix("## ").strip())
    body = report_text if len(report_text) <= max_chars else report_text[: max_chars - 20] + "\n\n…(truncated)"
    sections = ", ".join(summary_lines[:8]) if summary_lines else "full report"
    return f"{title}\n\nSections: {sections}\n\n---\n{body}"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = parse_args()
    report_date = date.fromisoformat(args.date) if args.date else datetime.now().astimezone().date()

    try:
        report_path = find_report(report_date, args.report)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    report_text = report_path.read_text(encoding="utf-8")
    env = {**load_dotenv(ENV_PATH), **os.environ}

    telegram_token = env.get("TELEGRAM_BOT_TOKEN", "")
    telegram_chat = env.get("TELEGRAM_CHAT_ID", "")
    email_to = env.get("EMAIL_TO", "")

    print("=" * 60)
    print("White Wolf Nightly Delivery Stub (V3)")
    print("=" * 60)
    print(f"Report file: {report_path}")
    print(f"Report size: {len(report_text)} chars")
    print()

    print("[Telegram]")
    if telegram_token and telegram_chat:
        print(f"  Would send to chat_id={telegram_chat}")
        print(f"  Token: {'*' * 8}{telegram_token[-4:] if len(telegram_token) >= 4 else '****'}")
    else:
        print("  SKIPPED — set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
    print()
    print("  Message preview:")
    print("-" * 40)
    print(build_telegram_preview(report_text))
    print("-" * 40)
    print()

    print("[Email]")
    if email_to:
        print(f"  Would send to: {email_to}")
        print(f"  Subject: White Wolf Daily Pack Report — {report_date.isoformat()}")
        print(f"  Body: markdown attachment or inline ({len(report_text)} chars)")
    else:
        print("  SKIPPED — set EMAIL_TO in .env")
    print()
    print("No messages were sent (stub mode).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
