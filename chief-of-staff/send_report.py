#!/usr/bin/env python3
"""Deliver White Wolf Daily Pack Report via Telegram and/or email."""

from __future__ import annotations

import argparse
import os
import smtplib
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORTS_ROOT = PROJECT_ROOT / "reports"
ENV_PATH = PROJECT_ROOT / ".env"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deliver White Wolf nightly report.")
    parser.add_argument("--date", help="Report date YYYY-MM-DD (default: today).")
    parser.add_argument("--report", type=Path, help="Explicit report path.")
    parser.add_argument("--dry-run", action="store_true", help="Preview only; do not send.")
    return parser.parse_args()


def load_env() -> dict[str, str]:
    values = dict(os.environ)
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values.setdefault(key.strip(), value.strip())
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


def build_summary(report_text: str, max_chars: int = 3500) -> str:
    lines = report_text.splitlines()
    title = next((line for line in lines if line.startswith("# ")), "White Wolf Daily Pack Report")
    sections = [line.removeprefix("## ").strip() for line in lines if line.startswith("## ")]
    body = report_text if len(report_text) <= max_chars else report_text[: max_chars - 20] + "\n\n…(truncated)"
    return f"{title}\n\nSections: {', '.join(sections[:8])}\n\n---\n{body}"


def send_telegram(token: str, chat_id: str, text: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    request = urllib.request.Request(url, data=payload, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        if response.status >= 400:
            raise RuntimeError(f"Telegram API HTTP {response.status}")


def send_email(
    host: str,
    port: int,
    user: str,
    password: str,
    to_addr: str,
    subject: str,
    body: str,
    use_tls: bool = True,
) -> None:
    msg = MIMEMultipart()
    msg["From"] = user
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain", "utf-8"))

    if use_tls:
        context = ssl.create_default_context()
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.starttls(context=context)
            if user and password:
                server.login(user, password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            if user and password:
                server.login(user, password)
            server.send_message(msg)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args()
    report_date = date.fromisoformat(args.date) if args.date else datetime.now().astimezone().date()
    env = load_env()

    try:
        report_path = find_report(report_date, args.report)
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    report_text = report_path.read_text(encoding="utf-8")
    summary = build_summary(report_text)

    telegram_token = env.get("TELEGRAM_BOT_TOKEN", "")
    telegram_chat = env.get("TELEGRAM_CHAT_ID", "")
    email_to = env.get("EMAIL_TO", "")
    smtp_host = env.get("SMTP_HOST", "")
    smtp_port = int(env.get("SMTP_PORT", "587"))
    smtp_user = env.get("SMTP_USER", "")
    smtp_password = env.get("SMTP_PASSWORD", "")

    print(f"Report: {report_path} ({len(report_text)} chars)")

    if args.dry_run:
        print("DRY RUN — nothing sent.")
        print(summary[:1200])
        return 0

    sent = False
    if telegram_token and telegram_chat:
        try:
            send_telegram(telegram_token, telegram_chat, summary)
            print(f"Telegram sent to chat_id={telegram_chat}")
            sent = True
        except (urllib.error.URLError, RuntimeError) as exc:
            print(f"Telegram failed: {exc}", file=sys.stderr)
    else:
        print("Telegram skipped (set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)")

    if email_to and smtp_host:
        try:
            send_email(
                smtp_host,
                smtp_port,
                smtp_user,
                smtp_password,
                email_to,
                f"White Wolf Daily Pack Report — {report_date.isoformat()}",
                report_text,
            )
            print(f"Email sent to {email_to}")
            sent = True
        except OSError as exc:
            print(f"Email failed: {exc}", file=sys.stderr)
    else:
        print("Email skipped (set EMAIL_TO and SMTP_HOST)")

    if not sent:
        print("No delivery channels configured or all failed.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
