#!/usr/bin/env python3
"""White Wolf Dogs Chief of Staff — Daily Pack Report (V3)."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STORAGE_ROOT = PROJECT_ROOT / "storage"
REPORTS_ROOT = PROJECT_ROOT / "reports"
DB_PATH = PROJECT_ROOT / "config" / "frigate.db"
EVENTS_DB_PATH = PROJECT_ROOT / "event-engine" / "events.db"
CAMERA_NAME = "dogs1"

SOURCE_PRIORITY = {
    "event_clip": 0,
    "snapshot": 1,
    "review": 2,
    "export": 3,
    "recording": 4,
}


@dataclass
class MediaItem:
    source_type: str
    camera: str
    path: Path
    timestamp: datetime
    size_bytes: int
    duration_seconds: float | None = None
    label: str | None = None
    motion: int | None = None
    objects: int | None = None
    event_id: str | None = None
    score: float | None = None

    @property
    def priority(self) -> int:
        return SOURCE_PRIORITY.get(self.source_type, 99)

    @property
    def hour_key(self) -> str:
        return self.timestamp.strftime("%H:00")


@dataclass
class ReportContext:
    report_date: date
    camera: str
    items: list[MediaItem] = field(default_factory=list)
    db_events: list[dict] = field(default_factory=list)
    behavioral_events: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def analyze_clip_with_ai(file_path: Path) -> dict:
    """Delegate to content-engine/gemini_analyzer.py for batch analysis.

    Single-clip calls are not used in the nightly pipeline; run:
    `py content-engine/gemini_analyzer.py --date YYYY-MM-DD`
    """
    raise NotImplementedError(
        "Use content-engine/gemini_analyzer.py for Gemini analysis (requires GEMINI_API_KEY)."
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate the White Wolf Daily Pack Report from Frigate data."
    )
    parser.add_argument(
        "--date",
        help="Report date (YYYY-MM-DD). Defaults to today in local time.",
    )
    parser.add_argument(
        "--camera",
        default=CAMERA_NAME,
        help=f"Frigate camera name (default: {CAMERA_NAME}).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=REPORTS_ROOT,
        help="Directory for markdown reports.",
    )
    return parser.parse_args()


def local_day_bounds(report_date: date) -> tuple[datetime, datetime]:
    start = datetime.combine(report_date, time.min).astimezone()
    end = datetime.combine(report_date, time.max).astimezone()
    return start, end


def to_local_datetime(value: float | int) -> datetime:
    return datetime.fromtimestamp(float(value)).astimezone()


def storage_path_from_db(db_path: str) -> Path | None:
    prefix = "/media/frigate/"
    if db_path.startswith(prefix):
        return STORAGE_ROOT / db_path.removeprefix(prefix)
    candidate = STORAGE_ROOT / db_path.lstrip("/")
    return candidate if candidate.exists() else None


def probe_duration_seconds(path: Path) -> float | None:
    if not path.exists() or path.suffix.lower() not in {".mp4", ".mkv", ".mov"}:
        return None

    for command in (
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        ["docker", "exec", "frigate", "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", f"/media/frigate/{path.relative_to(STORAGE_ROOT).as_posix()}"],
    ):
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if result.returncode == 0 and result.stdout.strip():
                return round(float(result.stdout.strip()), 2)
        except (FileNotFoundError, subprocess.TimeoutExpired, ValueError):
            continue
    return None


def parse_recording_filename_timestamp(path: Path, report_date: date) -> datetime | None:
    # recordings/YYYY-MM-DD/HH/camera/MM.SS.mp4
    match = re.search(
        r"recordings[\\/](?P<day>\d{4}-\d{2}-\d{2})[\\/](?P<hour>\d{2})[\\/]"
        r"(?P<camera>[^\\/]+)[\\/](?P<minute>\d{2})\.(?P<second>\d{2})\.mp4$",
        path.as_posix(),
        re.IGNORECASE,
    )
    if not match:
        return None
    if match.group("day") != report_date.isoformat():
        return None
    hour = int(match.group("hour"))
    minute = int(match.group("minute"))
    second = int(match.group("second"))
    return datetime.combine(
        report_date,
        time(hour=hour, minute=minute, second=second),
    ).astimezone()


def connect_events_db() -> sqlite3.Connection | None:
    if not EVENTS_DB_PATH.exists():
        return None
    conn = sqlite3.connect(f"file:{EVENTS_DB_PATH.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_behavioral_events(
    conn: sqlite3.Connection,
    camera: str,
    start: datetime,
    end: datetime,
) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, event_type, camera, start_time, end_time, duration_seconds,
               confidence, source_frigate_event_ids, source_files, summary, metadata_json,
               priority_score, concern_score, content_score, novelty_score, concern_level,
               requires_review, alert_candidate
        FROM behavioral_events
        WHERE camera = ?
          AND start_time >= ?
          AND start_time <= ?
        ORDER BY start_time ASC
        """,
        (camera, start.timestamp(), end.timestamp()),
    ).fetchall()
    events = []
    for row in rows:
        event = dict(row)
        event["source_frigate_event_ids"] = json.loads(row["source_frigate_event_ids"] or "[]")
        event["source_files"] = json.loads(row["source_files"] or "[]")
        event["requires_review"] = bool(row["requires_review"])
        event["alert_candidate"] = bool(row["alert_candidate"])
        event["priority_score"] = int(row["priority_score"] or 0)
        event["concern_score"] = int(row["concern_score"] or 0)
        event["content_score"] = int(row["content_score"] or 0)
        event["novelty_score"] = int(row["novelty_score"] or 0)
        try:
            event["metadata"] = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            event["metadata"] = {}
        events.append(event)
    return events


def connect_db() -> sqlite3.Connection | None:
    if not DB_PATH.exists():
        return None
    conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_db_events(conn: sqlite3.Connection, camera: str, start: datetime, end: datetime) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, label, camera, start_time, end_time, top_score, has_clip, has_snapshot
        FROM event
        WHERE camera = ?
          AND start_time >= ?
          AND start_time <= ?
        ORDER BY start_time ASC
        """,
        (camera, start.timestamp(), end.timestamp()),
    ).fetchall()
    return [dict(row) for row in rows]


def load_db_recordings(conn: sqlite3.Connection, camera: str, start: datetime, end: datetime) -> list[MediaItem]:
    rows = conn.execute(
        """
        SELECT camera, path, start_time, end_time, duration, objects, motion
        FROM recordings
        WHERE camera = ?
          AND start_time >= ?
          AND start_time <= ?
        ORDER BY start_time ASC
        """,
        (camera, start.timestamp(), end.timestamp()),
    ).fetchall()

    items: list[MediaItem] = []
    for row in rows:
        path = storage_path_from_db(row["path"])
        if path is None or not path.exists():
            continue
        items.append(
            MediaItem(
                source_type="recording",
                camera=row["camera"],
                path=path,
                timestamp=to_local_datetime(row["start_time"]),
                size_bytes=path.stat().st_size,
                duration_seconds=float(row["duration"]) if row["duration"] is not None else None,
                motion=int(row["motion"] or 0),
                objects=int(row["objects"] or 0),
            )
        )
    return items


def clip_timestamp_from_name(path: Path, report_date: date) -> datetime | None:
    # Common Frigate clip names include unix timestamps.
    stem = path.stem
    for part in re.split(r"[-_]", stem):
        if part.isdigit() and len(part) >= 10:
            ts = int(part[:10])
            dt = to_local_datetime(ts)
            if dt.date() == report_date:
                return dt
    modified = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    return modified if modified.date() == report_date else None


def discover_clip_files(camera: str, report_date: date, start: datetime, end: datetime) -> list[MediaItem]:
    items: list[MediaItem] = []
    clip_roots = [
        (STORAGE_ROOT / "clips", "event_clip", {".mp4", ".mkv"}),
        (STORAGE_ROOT / "clips", "snapshot", {".jpg", ".jpeg", ".png"}),
        (STORAGE_ROOT / "clips" / "review", "review", {".mp4", ".jpg", ".jpeg", ".png"}),
        (STORAGE_ROOT / "clips" / "export", "export", {".mp4", ".mkv"}),
    ]

    for root, source_type, suffixes in clip_roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in suffixes:
                continue
            if camera not in path.as_posix().lower() and source_type != "event_clip":
                # Event clip filenames are event ids; include all mp4 clips for the day.
                if source_type == "event_clip" and path.suffix.lower() not in {".mp4", ".mkv"}:
                    continue
            ts = clip_timestamp_from_name(path, report_date)
            if ts is None:
                continue
            if ts < start or ts > end:
                continue
            items.append(
                MediaItem(
                    source_type=source_type,
                    camera=camera,
                    path=path,
                    timestamp=ts,
                    size_bytes=path.stat().st_size,
                    duration_seconds=probe_duration_seconds(path),
                )
            )
    return items


def event_rows_to_media_items(events: list[dict]) -> list[MediaItem]:
    items: list[MediaItem] = []
    for event in events:
        event_id = event["id"]
        ts = to_local_datetime(event["start_time"])
        duration = None
        if event.get("end_time"):
            duration = round(float(event["end_time"]) - float(event["start_time"]), 2)

        clip_path = STORAGE_ROOT / "clips" / f"{event_id}.mp4"
        snapshot_path = STORAGE_ROOT / "clips" / f"{event_id}.jpg"
        camera_snapshot = STORAGE_ROOT / "clips" / f"{event['camera']}-{event_id}.jpg"

        if event.get("has_clip") and clip_path.exists():
            items.append(
                MediaItem(
                    source_type="event_clip",
                    camera=event["camera"],
                    path=clip_path,
                    timestamp=ts,
                    size_bytes=clip_path.stat().st_size,
                    duration_seconds=probe_duration_seconds(clip_path) or duration,
                    label=event.get("label"),
                    event_id=event_id,
                    score=float(event["top_score"]) if event.get("top_score") is not None else None,
                )
            )
        if event.get("has_snapshot") and snapshot_path.exists():
            items.append(
                MediaItem(
                    source_type="snapshot",
                    camera=event["camera"],
                    path=snapshot_path,
                    timestamp=ts,
                    size_bytes=snapshot_path.stat().st_size,
                    label=event.get("label"),
                    event_id=event_id,
                    score=float(event["top_score"]) if event.get("top_score") is not None else None,
                )
            )
        elif event.get("has_snapshot") and camera_snapshot.exists():
            items.append(
                MediaItem(
                    source_type="snapshot",
                    camera=event["camera"],
                    path=camera_snapshot,
                    timestamp=ts,
                    size_bytes=camera_snapshot.stat().st_size,
                    label=event.get("label"),
                    event_id=event_id,
                    score=float(event["top_score"]) if event.get("top_score") is not None else None,
                )
            )
    return items


def discover_recording_files(camera: str, report_date: date) -> list[MediaItem]:
    day_dir = STORAGE_ROOT / "recordings" / report_date.isoformat()
    if not day_dir.exists():
        return []

    items: list[MediaItem] = []
    for path in day_dir.rglob("*.mp4"):
        if f"/{camera}/" not in path.as_posix().replace("\\", "/"):
            continue
        ts = parse_recording_filename_timestamp(path, report_date)
        if ts is None:
            ts = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
        items.append(
            MediaItem(
                source_type="recording",
                camera=camera,
                path=path,
                timestamp=ts,
                size_bytes=path.stat().st_size,
                duration_seconds=probe_duration_seconds(path),
            )
        )
    return items


def dedupe_items(items: Iterable[MediaItem]) -> list[MediaItem]:
    best_by_path: dict[str, MediaItem] = {}
    for item in items:
        key = str(item.path.resolve())
        existing = best_by_path.get(key)
        if existing is None or item.priority < existing.priority:
            best_by_path[key] = item
    return sorted(best_by_path.values(), key=lambda item: item.timestamp)


def prefer_event_sources(items: list[MediaItem]) -> list[MediaItem]:
    preferred = [item for item in items if item.source_type != "recording"]
    if preferred:
        return preferred
    return items


def group_by_hour(items: list[MediaItem]) -> dict[str, list[MediaItem]]:
    grouped: dict[str, list[MediaItem]] = defaultdict(list)
    for item in items:
        grouped[item.hour_key].append(item)
    return dict(sorted(grouped.items()))


def format_bytes(num_bytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024 or unit == "GB":
            return f"{num_bytes:.1f} {unit}" if unit != "B" else f"{num_bytes} B"
        num_bytes /= 1024
    return f"{num_bytes:.1f} GB"


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    minutes, secs = divmod(int(round(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {secs}s"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def total_duration(items: list[MediaItem]) -> float:
    return sum(item.duration_seconds or 0 for item in items)


def behavioral_type_label(event_type: str) -> str:
    return event_type.replace("_", " ").title()


PERIMETER_EVENT_TYPES = {
    "gate_activity",
    "fence_investigation",
    "dog_house_activity",
    "night_activity",
}
ZONE_NAMES = {"gate_zone", "fence_zone", "dog_house_zone", "play_zone"}


def format_scored_event_line(event: dict, include_scores: bool = True) -> str:
    start = to_local_datetime(event["start_time"]).strftime("%H:%M:%S")
    end = to_local_datetime(event["end_time"]).strftime("%H:%M:%S")
    files = event.get("source_files") or []
    file_note = f" — `{files[0]}`" if files else ""
    scores = ""
    if include_scores:
        scores = (
            f" [P:{event.get('priority_score', 0)} "
            f"C:{event.get('concern_score', 0)} "
            f"Ct:{event.get('content_score', 0)} "
            f"Nv:{event.get('novelty_score', 0)}]"
        )
    return (
        f"- **{behavioral_type_label(event['event_type'])}** {start}–{end}{scores}: "
        f"{event['summary']}{file_note}"
    )


def build_top_scored_events(
    ctx: ReportContext,
    score_key: str,
    limit: int = 5,
    event_types: set[str] | None = None,
) -> str:
    pool = ctx.behavioral_events
    if event_types:
        pool = [event for event in pool if event["event_type"] in event_types]
    ranked = sorted(
        pool,
        key=lambda e: (-e.get(score_key, 0), -e.get("confidence", 0)),
    )
    if not ranked:
        return "- No scored events for this date."
    lines = [format_scored_event_line(event) for event in ranked[:limit]]
    return "\n".join(lines)


def build_zone_activity_summary(ctx: ReportContext) -> str:
    zone_counts: dict[str, int] = defaultdict(int)
    zone_events: dict[str, list[str]] = defaultdict(list)

    for event in ctx.behavioral_events:
        zones = event.get("metadata", {}).get("zones") or []
        for zone in zones:
            zone_counts[zone] += 1
            zone_events[zone].append(event["event_type"])

    if not zone_counts:
        return "\n".join(
            [
                "- No zone-tagged events today.",
                "- Frigate zones are configured (`gate_zone`, `fence_zone`, `dog_house_zone`, `play_zone`).",
                "- Adjust zone polygons in Frigate UI (Settings → dogs1 → Zones) as the yard layout becomes clear.",
            ]
        )

    lines = []
    for zone in sorted(zone_counts, key=lambda z: (-zone_counts[z], z)):
        types = sorted(set(zone_events[zone]))
        type_note = ", ".join(behavioral_type_label(t) for t in types[:4])
        lines.append(f"- **{zone}**: {zone_counts[zone]} event(s) — {type_note}")
    return "\n".join(lines)


def build_human_entries(ctx: ReportContext) -> str:
    entries = events_by_type(ctx, {"human_entered_area"})
    if not entries:
        return "- No human entry events inferred today."
    return "\n".join(format_scored_event_line(event) for event in sorted(entries, key=lambda e: -e.get("priority_score", 0)))


def build_perimeter_activity(ctx: ReportContext) -> str:
    perimeter = events_by_type(ctx, PERIMETER_EVENT_TYPES)
    if not perimeter:
        return "- No gate, fence, or dog-house zone activity inferred today."
    return "\n".join(
        format_scored_event_line(event)
        for event in sorted(perimeter, key=lambda e: -e.get("priority_score", 0))
    )


HUMAN_EVENT_TYPES = {
    "human_entered_area",
    "human_dog_interaction",
    "human_interaction",
    "gate_activity",
}
CONCERN_EVENT_TYPES = {
    "rough_play_possible_fight",
    "possible_distress",
    "lone_wolf_possible_concern",
    "dog_isolation",
    "night_activity",
}
CONTENT_EVENT_TYPES = {
    "pack_play",
    "rapid_movement",
    "zoomies",
    "pack_gathering",
    "general_pack_activity",
    "fence_investigation",
    "dog_house_activity",
    "human_arrival_response",
}
HIGH_CONCERN_SCORE = 50


def events_by_type(ctx: ReportContext, types: set[str]) -> list[dict]:
    return [event for event in ctx.behavioral_events if event["event_type"] in types]


def build_pack_activity_summary(ctx: ReportContext, items: list[MediaItem]) -> str:
    dog_detections = sum(1 for event in ctx.db_events if event.get("label") == "dog")
    person_detections = sum(1 for event in ctx.db_events if event.get("label") == "person")
    operational = len([e for e in ctx.behavioral_events if e["event_type"] not in CONTENT_EVENT_TYPES])
    content = len([e for e in ctx.behavioral_events if e["event_type"] in CONTENT_EVENT_TYPES])
    rapid_count = len(events_by_type(ctx, {"rapid_movement"}))
    review_count = sum(1 for event in ctx.behavioral_events if event.get("requires_review"))

    lines = [
        f"- Report date: **{ctx.report_date.isoformat()}**",
        f"- Camera: **{ctx.camera}**",
        f"- Frigate raw detections: **{len(ctx.db_events)}** (dog: {dog_detections}, person: {person_detections})",
        f"- Inferred events: **{len(ctx.behavioral_events)}** (operational: {operational}, content: {content})",
        f"- Rapid movement events: **{rapid_count}**",
        f"- Events needing review: **{review_count}**",
        f"- Media files reviewed: **{len(items)}**",
    ]
    if not ctx.behavioral_events and ctx.db_events:
        lines.append("- Run `py event-engine\\white_wolf_event_engine.py` to refresh operational intelligence.")
    return "\n".join(lines)


def build_human_activity(ctx: ReportContext) -> str:
    human_events = events_by_type(ctx, HUMAN_EVENT_TYPES)
    person_detections = [event for event in ctx.db_events if event.get("label") == "person"]

    lines: list[str] = []
    if person_detections:
        lines.append(
            f"- **{len(person_detections)} person detection(s)** logged by Frigate today (factual)."
        )
    for event in sorted(human_events, key=lambda e: -e.get("priority_score", 0)):
        start = to_local_datetime(event["start_time"]).strftime("%H:%M:%S")
        end = to_local_datetime(event["end_time"]).strftime("%H:%M:%S")
        files = event.get("source_files") or []
        file_note = f" — `{files[0]}`" if files else ""
        lines.append(
            f"- **{behavioral_type_label(event['event_type'])}** {start}–{end} "
            f"(priority {event.get('priority_score', 0)}): {event['summary']}{file_note}"
        )
    if not lines:
        if person_detections:
            lines.append("- Person detections exist but no human activity events were inferred yet.")
        else:
            lines.append("- No person detections in the dogs1 view today.")
    return "\n".join(lines)


def build_possible_concerns(ctx: ReportContext) -> str:
    lines: list[str] = []
    concerns = events_by_type(ctx, CONCERN_EVENT_TYPES)
    high_concern_rapid = [
        event
        for event in events_by_type(ctx, {"rapid_movement"})
        if event.get("concern_score", 0) >= HIGH_CONCERN_SCORE
    ]
    alerts = [event for event in ctx.behavioral_events if event.get("alert_candidate")]

    for event in sorted(concerns, key=lambda e: -e.get("priority_score", 0)):
        start = to_local_datetime(event["start_time"]).strftime("%H:%M:%S")
        lines.append(
            f"- **{behavioral_type_label(event['event_type'])}** at {start} "
            f"(priority {event.get('priority_score', 0)}): {event['summary']}"
        )

    for event in sorted(high_concern_rapid, key=lambda e: -e.get("concern_score", 0)):
        start = to_local_datetime(event["start_time"]).strftime("%H:%M:%S")
        lines.append(
            f"- **{behavioral_type_label(event['event_type'])}** at {start} "
            f"(concern {event.get('concern_score', 0)}): {event['summary']}"
        )

    if alerts and not concerns:
        for event in sorted(alerts, key=lambda e: -e.get("priority_score", 0))[:5]:
            if event["event_type"] in HUMAN_EVENT_TYPES:
                start = to_local_datetime(event["start_time"]).strftime("%H:%M:%S")
                lines.append(
                    f"- **Alert candidate** — {behavioral_type_label(event['event_type'])} at {start}: "
                    f"{event['summary']}"
                )

    for warning in ctx.warnings:
        lines.append(f"- {warning}")

    if not lines:
        lines.append("- No operational concerns flagged for this date.")
    return "\n".join(lines)


def build_noise_barking_status() -> str:
    return "\n".join(
        [
            "- **Barking/noise detection: inactive** in V2.",
            "- Frigate visual detection alone cannot reliably detect barking.",
            "- `barking_or_noise_event` is configured in `event-engine/rules.yml` but disabled until audio analysis is added.",
        ]
    )


def build_events_needing_review(ctx: ReportContext) -> str:
    review_events = [event for event in ctx.behavioral_events if event.get("requires_review")]
    if not review_events:
        return "- No events flagged for manual review today."

    lines = []
    for event in sorted(review_events, key=lambda e: (-e.get("concern_score", 0), -e.get("priority_score", 0))):
        lines.append(format_scored_event_line(event))
    return "\n".join(lines)


def build_content_opportunities(ctx: ReportContext, items: list[MediaItem]) -> str:
    content_events = events_by_type(ctx, CONTENT_EVENT_TYPES)
    lines: list[str] = []

    for event in sorted(content_events, key=lambda e: (-e.get("content_score", 0), -e.get("confidence", 0))):
        lines.append(format_scored_event_line(event))

    behavioral_files = {
        path for event in content_events for path in event.get("source_files", [])
    }
    clip_items = [item for item in items if str(item.path.relative_to(PROJECT_ROOT)) in behavioral_files]

    if clip_items:
        lines.append("")
        lines.append("**Linked clip/snapshot candidates:**")
        for item in clip_items[:6]:
            label = item.label or item.source_type.replace("_", " ")
            lines.append(
                f"- **{label}** at {item.timestamp.strftime('%H:%M:%S')} — `{item.path.name}`"
            )

    if not lines:
        return "- No content opportunity events inferred today."
    return "\n".join(lines)


def build_most_active_periods(
    ctx: ReportContext,
    items: list[MediaItem],
    grouped: dict[str, list[MediaItem]],
) -> str:
    hour_scores: dict[str, float] = defaultdict(float)
    hour_counts: dict[str, int] = defaultdict(int)

    for hour, hour_items in grouped.items():
        hour_counts[hour] = len(hour_items)
        hour_scores[hour] += sum(item.motion or 0 for item in hour_items)

    for event in ctx.behavioral_events:
        hour = to_local_datetime(event["start_time"]).strftime("%H:00")
        hour_scores[hour] += 50 * float(event.get("confidence", 0))
        hour_counts[hour] += 1

    if not hour_counts:
        return "- No hourly activity recorded for this date."

    ranked = sorted(hour_counts, key=lambda hour: (hour_scores[hour], hour_counts[hour]), reverse=True)
    lines = []
    for hour in ranked[:5]:
        lines.append(
            f"- **{hour}** — {hour_counts[hour]} media files, behavioral score {hour_scores[hour]:.0f}"
        )
    return "\n".join(lines)


def build_source_files_reviewed(ctx: ReportContext, items: list[MediaItem]) -> str:
    lines: list[str] = []

    if ctx.behavioral_events:
        lines.append("**Behavioral event sources:**")
        for event in ctx.behavioral_events[:15]:
            start = to_local_datetime(event["start_time"]).strftime("%H:%M:%S")
            files = event.get("source_files") or []
            file_note = ", ".join(f"`{path}`" for path in files[:3]) if files else "_no clip files_"
            lines.append(f"- `{event['event_type']}` at {start} — {file_note}")
        if len(ctx.behavioral_events) > 15:
            lines.append(f"- _…and {len(ctx.behavioral_events) - 15} more behavioral events_")
        lines.append("")

    lines.append("**Media files reviewed:**")
    if not items:
        lines.append("- None")
        return "\n".join(lines)

    for item in items[:40]:
        rel_path = item.path.relative_to(PROJECT_ROOT)
        lines.append(
            f"- `{rel_path}` — {item.source_type}, {item.timestamp.strftime('%Y-%m-%d %H:%M:%S')}, "
            f"{format_bytes(item.size_bytes)}, duration {format_duration(item.duration_seconds)}"
        )
    if len(items) > 40:
        lines.append(f"- _…and {len(items) - 40} more files_")
    return "\n".join(lines)


def build_recommendations(ctx: ReportContext, items: list[MediaItem]) -> str:
    lines = [
        "- Run the nightly pipeline: `py scripts\\nightly_pipeline.py`",
        "- Review **Events needing review** before assuming fights, distress, or barking occurred.",
        "- Open the kennel dashboard: `py run_kennel_dashboard.py` → http://127.0.0.1:8787",
    ]
    if events_by_type(ctx, {"human_entered_area", "human_dog_interaction"}):
        lines.append("- Human activity was detected — confirm whether expected visitors or staff were on site.")
    if events_by_type(ctx, CONCERN_EVENT_TYPES):
        lines.append("- Open Frigate clips for concern candidates; Gemini captions appear when GEMINI_API_KEY is set.")
    if not ctx.behavioral_events and ctx.db_events:
        lines.append("- Detections exist but no inferred events — review `event-engine\\rules.yml` thresholds.")
    return "\n".join(lines)


def build_ai_insights(ctx: ReportContext) -> str:
    try:
        sys.path.insert(0, str(PROJECT_ROOT))
        from kennel.database import get_clip_analyses, get_trends

        analyses = get_clip_analyses(ctx.report_date)
        trends = get_trends(ctx.report_date)
    except Exception as exc:
        return f"- AI insights unavailable: {exc}"

    lines: list[str] = []
    if trends.get("days", 0) > 1:
        lines.append(
            f"- **7-day baseline:** avg {trends['avg_events']} events/day "
            f"({trends['days']} days recorded)."
        )
        today_count = len(ctx.behavioral_events)
        avg = trends["avg_events"]
        if avg and today_count > avg * 1.5:
            lines.append(f"- Today ({today_count} events) is above the recent average — extra activity day.")
        elif avg and today_count < avg * 0.5:
            lines.append(f"- Today ({today_count} events) is quieter than usual.")

    if not analyses:
        lines.append("- No Gemini clip captions for this date (set `GEMINI_API_KEY` and run nightly pipeline).")
        return "\n".join(lines)

    lines.append(f"- **{len(analyses)} AI-analyzed clip(s)** from top content candidates:")
    for row in analyses[:8]:
        event = next((e for e in ctx.behavioral_events if e["id"] == row["event_id"]), None)
        label = event["event_type"] if event else row["event_id"]
        tags = ", ".join(row.get("tags") or [])
        lines.append(f"  - `{label}` — _{row['caption']}_")
        if row.get("story_seed"):
            lines.append(f"    Story seed: {row['story_seed']}")
        if tags:
            lines.append(f"    Tags: {tags}")
    return "\n".join(lines)


def build_highlight_exports(ctx: ReportContext) -> str:
    export_dir = STORAGE_ROOT / "exports" / ctx.report_date.isoformat()
    if not export_dir.exists():
        return "- No highlight exports for this date (run `py content-engine\\export_highlights.py`)."

    files = sorted(export_dir.iterdir())
    if not files:
        return "- Export directory exists but is empty."

    lines = [f"- Export folder: `{export_dir.relative_to(PROJECT_ROOT)}`"]
    for path in files:
        if path.is_file():
            lines.append(f"  - `{path.name}` ({format_bytes(path.stat().st_size)})")
    return "\n".join(lines)


def render_report(ctx: ReportContext, items: list[MediaItem]) -> str:
    grouped = group_by_hour(items)
    generated_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")

    return f"""# White Wolf Daily Pack Report

_Generated: {generated_at}_  
_Camera: {ctx.camera}_  
_Date: {ctx.report_date.isoformat()}_

## Pack activity summary

{build_pack_activity_summary(ctx, items)}

## Top priority events

{build_top_scored_events(ctx, "priority_score")}

## Top concern events

{build_top_scored_events(ctx, "concern_score")}

## Top content candidates

{build_top_scored_events(ctx, "content_score")}

## Zone activity summary

{build_zone_activity_summary(ctx)}

## Human entries

{build_human_entries(ctx)}

## Gate / fence / dog-house activity

{build_perimeter_activity(ctx)}

## Human activity

{build_human_activity(ctx)}

## Possible concerns

{build_possible_concerns(ctx)}

## Noise / barking status

{build_noise_barking_status()}

## Events needing review

{build_events_needing_review(ctx)}

## Content opportunities

{build_content_opportunities(ctx, items)}

## AI insights

{build_ai_insights(ctx)}

## Highlight exports

{build_highlight_exports(ctx)}

## Most active periods

{build_most_active_periods(ctx, items, grouped)}

## Recommended actions for tomorrow

{build_recommendations(ctx, items)}

## Source files reviewed

{build_source_files_reviewed(ctx, items)}
"""


def collect_media(ctx: ReportContext, start: datetime, end: datetime) -> list[MediaItem]:
    items: list[MediaItem] = []

    conn = connect_db()
    if conn is None:
        ctx.warnings.append(f"Frigate database not found at `{DB_PATH}`. Falling back to filesystem scan only.")
    else:
        try:
            ctx.db_events = load_db_events(conn, ctx.camera, start, end)
            items.extend(event_rows_to_media_items(ctx.db_events))
            items.extend(load_db_recordings(conn, ctx.camera, start, end))
        finally:
            conn.close()

    events_conn = connect_events_db()
    if events_conn is None:
        ctx.warnings.append(
            f"Behavioral events database not found at `{EVENTS_DB_PATH}`. Run the event engine first."
        )
    else:
        try:
            ctx.behavioral_events = load_behavioral_events(events_conn, ctx.camera, start, end)
        finally:
            events_conn.close()

    items.extend(discover_clip_files(ctx.camera, ctx.report_date, start, end))
    items.extend(discover_recording_files(ctx.camera, ctx.report_date))

    deduped = dedupe_items(items)
    return prefer_event_sources(deduped)


def main() -> int:
    args = parse_args()
    report_date = date.fromisoformat(args.date) if args.date else datetime.now().astimezone().date()
    start, end = local_day_bounds(report_date)

    ctx = ReportContext(report_date=report_date, camera=args.camera)
    items = collect_media(ctx, start, end)
    report = render_report(ctx, items)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    output_path = args.output_dir / f"white-wolf-pack-report-{report_date.isoformat()}.md"
    output_path.write_text(report, encoding="utf-8")

    print(f"Report written to {output_path}")
    print(f"Files reviewed: {len(items)}")
    print(f"Frigate events: {len(ctx.db_events)}")
    print(f"Behavioral events: {len(ctx.behavioral_events)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
