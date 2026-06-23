#!/usr/bin/env python3
"""Export a daily highlight reel from top content snapshots/clips."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STORAGE_ROOT = PROJECT_ROOT / "storage"
EXPORTS_DIR = STORAGE_ROOT / "exports"

sys.path.insert(0, str(PROJECT_ROOT))
from kennel.database import get_clip_analyses, get_events  # noqa: E402


def media_file(event: dict) -> Path | None:
    for rel in event.get("source_files") or []:
        lower = rel.lower()
        if lower.endswith((".mp4", ".mkv", ".jpg", ".jpeg", ".png")):
            path = PROJECT_ROOT / rel.replace("\\", "/")
            if not path.exists():
                path = STORAGE_ROOT / rel.replace("storage/", "").lstrip("/\\")
            if path.exists():
                return path
    return None


def export_slideshow(image_paths: list[Path], output: Path, seconds_per: float = 3.0) -> bool:
    if not shutil.which("ffmpeg"):
        return False
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as handle:
        list_path = Path(handle.name)
        for image in image_paths:
            handle.write(f"file '{image.as_posix()}'\n")
            handle.write(f"duration {seconds_per}\n")
        if image_paths:
            handle.write(f"file '{image_paths[-1].as_posix()}'\n")

    cmd = [
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
        "-vf", "scale=1280:-2", "-pix_fmt", "yuv420p", "-r", "30",
        str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    list_path.unlink(missing_ok=True)
    return result.returncode == 0 and output.exists()


def export_manifest(events: list[dict], output_dir: Path) -> Path:
    manifest = output_dir / "manifest.json"
    lines = []
    for index, event in enumerate(events, start=1):
        media = media_file(event)
        lines.append(
            {
                "rank": index,
                "event_id": event["id"],
                "event_type": event["event_type"],
                "content_score": event.get("content_score"),
                "summary": event["summary"],
                "media": str(media) if media else None,
            }
        )
    manifest.write_text(__import__("json").dumps(lines, indent=2), encoding="utf-8")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Export daily highlight reel.")
    parser.add_argument("--date", help="YYYY-MM-DD")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()

    report_date = date.fromisoformat(args.date) if args.date else datetime.now().astimezone().date()
    events = get_events(report_date)
    analyses = {row["event_id"]: row for row in get_clip_analyses(report_date)}

    def sort_key(event: dict) -> tuple:
        boost = analyses.get(event["id"], {}).get("content_score_boost", 0)
        return (-(event.get("content_score", 0) + boost), -event.get("novelty_score", 0))

    ranked = sorted(events, key=sort_key)[: args.limit]
    ranked = [e for e in ranked if media_file(e)]

    if not ranked:
        print("No media-backed events for highlight export.")
        return 0

    day_dir = EXPORTS_DIR / report_date.isoformat()
    day_dir.mkdir(parents=True, exist_ok=True)
    export_manifest(ranked, day_dir)

    images = [p for p in (media_file(e) for e in ranked) if p and p.suffix.lower() in {".jpg", ".jpeg", ".png"}]
    videos = [p for p in (media_file(e) for e in ranked) if p and p.suffix.lower() in {".mp4", ".mkv"}]

    output_mp4 = day_dir / f"white-wolf-highlights-{report_date.isoformat()}.mp4"
    if videos and shutil.which("ffmpeg"):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as handle:
            list_path = Path(handle.name)
            for video in videos[:10]:
                handle.write(f"file '{video.as_posix()}'\n")
        cmd = [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_path),
            "-c", "copy", str(output_mp4),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        list_path.unlink(missing_ok=True)
        if result.returncode == 0:
            print(f"Highlight reel: {output_mp4}")
            return 0

    if images and export_slideshow(images, output_mp4):
        print(f"Highlight slideshow: {output_mp4}")
        return 0

    for index, event in enumerate(ranked, start=1):
        src = media_file(event)
        if src:
            dest = day_dir / f"{index:02d}-{event['event_type']}{src.suffix}"
            shutil.copy2(src, dest)
    print(f"Exported {len(ranked)} files to {day_dir} (ffmpeg unavailable or concat failed).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
