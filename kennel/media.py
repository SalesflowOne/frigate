"""Find continuous recording segments and playable media for events."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRIGATE_DB = PROJECT_ROOT / "config" / "frigate.db"
STORAGE_ROOT = PROJECT_ROOT / "storage"


def storage_path_from_db(db_path: str) -> Path | None:
    prefix = "/media/frigate/"
    if db_path.startswith(prefix):
        return STORAGE_ROOT / db_path.removeprefix(prefix)
    candidate = STORAGE_ROOT / db_path.lstrip("/")
    return candidate if candidate.exists() else None


def find_recording_segment(camera: str, timestamp: float) -> dict[str, Any] | None:
    if not FRIGATE_DB.exists():
        return None
    conn = sqlite3.connect(f"file:{FRIGATE_DB.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            """
            SELECT camera, path, start_time, end_time, duration, motion, objects
            FROM recordings
            WHERE camera = ?
              AND start_time <= ?
              AND end_time >= ?
            ORDER BY (end_time - start_time) ASC
            LIMIT 1
            """,
            (camera, timestamp, timestamp),
        ).fetchone()
        if not row:
            return None
        path = storage_path_from_db(row["path"])
        if path is None:
            return None
        offset = max(0.0, timestamp - float(row["start_time"]))
        return {
            "path": str(path.relative_to(PROJECT_ROOT)),
            "absolute_path": str(path),
            "start_time": float(row["start_time"]),
            "end_time": float(row["end_time"]),
            "offset_seconds": round(offset, 2),
            "duration_seconds": float(row["duration"]) if row["duration"] else None,
        }
    finally:
        conn.close()


def enrich_event_media(event: dict[str, Any]) -> dict[str, Any]:
    """Attach recording segment and primary snapshot path."""
    segment = find_recording_segment(event["camera"], event["start_time"])
    snapshot = next(
        (f for f in event.get("source_files", []) if f.lower().endswith((".jpg", ".jpeg", ".png"))),
        None,
    )
    clip = next(
        (f for f in event.get("source_files", []) if f.lower().endswith((".mp4", ".mkv"))),
        None,
    )
    event["media"] = {
        "snapshot": snapshot,
        "clip": clip,
        "recording": segment,
        "frigate_live_url": f"https://127.0.0.1:8971/{event['camera']}",
        "frigate_review_url": "https://127.0.0.1:8971/review",
    }
    return event
