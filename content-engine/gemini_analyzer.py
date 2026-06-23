#!/usr/bin/env python3
"""Analyze top content snapshots with Gemini (optional, cost-capped)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STORAGE_ROOT = PROJECT_ROOT / "storage"
ENV_PATH = PROJECT_ROOT / ".env"

sys.path.insert(0, str(PROJECT_ROOT))
from kennel.database import get_events, save_clip_analysis  # noqa: E402


def load_env() -> dict[str, str]:
    values = dict(os.environ)
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values.setdefault(key.strip(), value.strip())
    chief_env = PROJECT_ROOT / "chief-of-staff" / ".env"
    if chief_env.exists():
        for line in chief_env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("GEMINI_API_KEY="):
                values.setdefault("GEMINI_API_KEY", line.split("=", 1)[1].strip())
    return values


def snapshot_path(event: dict) -> Path | None:
    for rel in event.get("source_files") or []:
        if rel.lower().endswith((".jpg", ".jpeg", ".png")):
            path = STORAGE_ROOT / rel.replace("storage/", "").replace("storage\\", "").lstrip("/\\")
            if path.exists():
                return path
    return None


def analyze_image(api_key: str, image_path: Path, event: dict) -> dict:
    import google.generativeai as genai

    genai.configure(api_key=api_key)
    model = genai.GenerativeModel("gemini-2.0-flash")
    prompt = (
        "You analyze kennel camera snapshots for White Wolf Shepherds (dog breeding brand). "
        f"Event type: {event['event_type']}. Summary: {event['summary']}. "
        "Return JSON only with keys: caption (one sentence), tags (array of 3-5 strings), "
        "story_seed (2 sentences max, narrative tone, name dogs only if visible/marked), "
        "content_score_boost (0-15 integer for how content-worthy this moment is)."
    )
    uploaded = genai.upload_file(str(image_path))
    response = model.generate_content([prompt, uploaded])
    text = response.text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
    return json.loads(text)


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemini analysis for top content events.")
    parser.add_argument("--date", help="YYYY-MM-DD (default: today)")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    report_date = date.fromisoformat(args.date) if args.date else datetime.now().astimezone().date()
    env = load_env()
    api_key = env.get("GEMINI_API_KEY", "")
    if not api_key or api_key.startswith("your_"):
        print("GEMINI_API_KEY not set — skipping AI clip analysis.")
        return 0

    events = get_events(report_date)
    ranked = sorted(events, key=lambda e: (-e.get("content_score", 0), -e.get("novelty_score", 0)))
    candidates = [e for e in ranked if snapshot_path(e)][: args.limit]

    if not candidates:
        print("No snapshot-backed content events to analyze.")
        return 0

    analyzed = 0
    for event in candidates:
        image = snapshot_path(event)
        if image is None:
            continue
        print(f"Analyzing {event['event_type']} @ {event['id']} — {image.name}")
        if args.dry_run:
            analyzed += 1
            continue
        try:
            result = analyze_image(api_key, image, event)
            save_clip_analysis(
                event_id=event["id"],
                model="gemini-2.0-flash",
                caption=result.get("caption", ""),
                tags=result.get("tags", []),
                story_seed=result.get("story_seed", ""),
                content_score_boost=int(result.get("content_score_boost", 0)),
            )
            analyzed += 1
        except Exception as exc:
            print(f"  Failed: {exc}", file=sys.stderr)

    print(f"Gemini analyzed {analyzed} clip(s) for {report_date.isoformat()}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
