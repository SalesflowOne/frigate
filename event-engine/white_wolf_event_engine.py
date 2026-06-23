#!/usr/bin/env python3
"""White Wolf Event Engine V3.1 — behavioral inference with scoring and rapid movement."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENGINE_ROOT = Path(__file__).resolve().parent
FRIGATE_DB = PROJECT_ROOT / "config" / "frigate.db"
EVENTS_DB = ENGINE_ROOT / "events.db"
RULES_PATH = ENGINE_ROOT / "rules.yml"
STORAGE_ROOT = PROJECT_ROOT / "storage"

CONTENT_EVENT_PRIORITY = [
    "pack_play",
    "rapid_movement",
    "fence_investigation",
    "dog_house_activity",
    "human_interaction",
    "lone_wolf_possible_concern",
    "general_pack_activity",
]


@dataclass
class FrigateDetection:
    id: str
    label: str
    camera: str
    start_time: float
    end_time: float | None
    zones: list[str]
    has_clip: bool
    has_snapshot: bool
    score: float | None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActivityCluster:
    camera: str
    events: list[FrigateDetection]
    start_time: float
    end_time: float
    max_concurrent_dogs: int
    max_concurrent_persons: int
    max_concurrent_cats: int
    zones: set[str]
    motion_sum: int
    person_dog_overlap_seconds: float
    source_files: list[str] = field(default_factory=list)

    @property
    def duration_seconds(self) -> float:
        return max(0.0, self.end_time - self.start_time)

    @property
    def frigate_event_ids(self) -> list[str]:
        return [event.id for event in self.events]

    @property
    def dog_events(self) -> list[FrigateDetection]:
        return [event for event in self.events if event.label == "dog"]

    @property
    def person_events(self) -> list[FrigateDetection]:
        return [event for event in self.events if event.label == "person"]

    @property
    def dog_events_per_minute(self) -> float:
        if self.duration_seconds <= 0:
            return 0.0
        return len(self.dog_events) / self.duration_seconds * 60.0


@dataclass
class BehavioralEvent:
    event_type: str
    camera: str
    start_time: float
    end_time: float
    duration_seconds: float
    confidence: float
    source_frigate_event_ids: list[str]
    source_files: list[str]
    summary: str
    metadata: dict[str, Any]
    priority_score: int = 0
    concern_score: int = 0
    content_score: int = 0
    novelty_score: int = 0
    concern_level: str = "info"
    requires_review: bool = False
    alert_candidate: bool = False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Infer White Wolf behavioral and operational events from Frigate detections."
    )
    parser.add_argument("--date", help="Process date YYYY-MM-DD (default: today local).")
    parser.add_argument("--camera", help="Camera name override (default: camera from rules.yml).")
    parser.add_argument("--rules", type=Path, default=RULES_PATH, help="Path to rules.yml")
    return parser.parse_args()


def load_rules(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def local_day_bounds(report_date: date) -> tuple[float, float]:
    start = datetime.combine(report_date, time.min).astimezone()
    end = datetime.combine(report_date, time.max).astimezone()
    return start.timestamp(), end.timestamp()


def event_end(event: FrigateDetection, missing_end_seconds: float) -> float:
    if event.end_time is not None and event.end_time >= event.start_time:
        return float(event.end_time)
    return float(event.start_time) + missing_end_seconds


def parse_zones(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, list):
        return [str(zone) for zone in parsed]
    return []


def connect_frigate_db() -> sqlite3.Connection:
    if not FRIGATE_DB.exists():
        raise FileNotFoundError(f"Frigate database not found: {FRIGATE_DB}")
    conn = sqlite3.connect(f"file:{FRIGATE_DB.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def migrate_events_db(conn: sqlite3.Connection) -> None:
    sys.path.insert(0, str(PROJECT_ROOT))
    from kennel.database import migrate

    migrate(conn)


def load_frigate_detections(
    conn: sqlite3.Connection,
    camera: str,
    start_ts: float,
    end_ts: float,
) -> list[FrigateDetection]:
    rows = conn.execute(
        """
        SELECT id, label, camera, start_time, end_time, zones, has_clip, has_snapshot, top_score, score, data
        FROM event
        WHERE camera = ?
          AND start_time >= ?
          AND start_time <= ?
          AND label IN ('dog', 'person', 'cat')
        ORDER BY start_time ASC
        """,
        (camera, start_ts, end_ts),
    ).fetchall()

    detections: list[FrigateDetection] = []
    for row in rows:
        score = row["top_score"] if row["top_score"] is not None else row["score"]
        detections.append(
            FrigateDetection(
                id=row["id"],
                label=row["label"],
                camera=row["camera"],
                start_time=float(row["start_time"]),
                end_time=float(row["end_time"]) if row["end_time"] is not None else None,
                zones=parse_zones(row["zones"]),
                has_clip=bool(row["has_clip"]),
                has_snapshot=bool(row["has_snapshot"]),
                score=float(score) if score is not None else None,
                data=parse_event_data(row["data"]),
            )
        )
    return detections


def motion_for_window(
    conn: sqlite3.Connection,
    camera: str,
    start_ts: float,
    end_ts: float,
) -> int:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(motion), 0) AS motion_sum
        FROM recordings
        WHERE camera = ?
          AND end_time >= ?
          AND start_time <= ?
        """,
        (camera, start_ts, end_ts),
    ).fetchone()
    return int(row["motion_sum"] if row else 0)


def max_concurrent(events: list[FrigateDetection], label: str, missing_end_seconds: float) -> int:
    relevant = [event for event in events if event.label == label]
    if not relevant:
        return 0

    timeline: list[tuple[float, int]] = []
    for event in relevant:
        timeline.append((event.start_time, 1))
        timeline.append((event_end(event, missing_end_seconds), -1))
    timeline.sort(key=lambda item: (item[0], item[1]))

    current = 0
    peak = 0
    for _, delta in timeline:
        current += delta
        peak = max(peak, current)
    return peak


def person_dog_overlap_seconds(
    events: list[FrigateDetection],
    missing_end_seconds: float,
) -> float:
    dogs = [event for event in events if event.label == "dog"]
    persons = [event for event in events if event.label == "person"]
    if not dogs or not persons:
        return 0.0

    boundaries = sorted(
        {event.start_time for event in dogs + persons}
        | {event_end(event, missing_end_seconds) for event in dogs + persons}
    )

    overlap = 0.0
    for index in range(len(boundaries) - 1):
        seg_start = boundaries[index]
        seg_end = boundaries[index + 1]
        if seg_end <= seg_start:
            continue
        midpoint = (seg_start + seg_end) / 2
        dog_present = any(
            event.start_time <= midpoint <= event_end(event, missing_end_seconds) for event in dogs
        )
        person_present = any(
            event.start_time <= midpoint <= event_end(event, missing_end_seconds) for event in persons
        )
        if dog_present and person_present:
            overlap += seg_end - seg_start
    return round(overlap, 2)


def collect_source_files(events: list[FrigateDetection]) -> list[str]:
    files: list[str] = []
    clips_dir = STORAGE_ROOT / "clips"
    for event in events:
        candidates = [
            clips_dir / f"{event.id}.mp4",
            clips_dir / f"{event.id}.jpg",
            clips_dir / f"{event.camera}-{event.id}.jpg",
            clips_dir / f"{event.camera}-{event.id}.mp4",
        ]
        for path in candidates:
            if path.exists():
                files.append(str(path.relative_to(PROJECT_ROOT)))
        if clips_dir.exists():
            for path in clips_dir.glob(f"*{event.id}*"):
                if path.is_file() and path.suffix.lower() in {".mp4", ".jpg", ".jpeg", ".png"}:
                    files.append(str(path.relative_to(PROJECT_ROOT)))
    return sorted(set(files))


def build_clusters(
    detections: list[FrigateDetection],
    rules: dict[str, Any],
    frigate_conn: sqlite3.Connection,
) -> list[ActivityCluster]:
    if not detections:
        return []

    gap_seconds = float(rules["clustering"]["gap_seconds"])
    missing_end_seconds = float(rules["clustering"]["missing_end_time_seconds"])
    camera = detections[0].camera

    sorted_events = sorted(detections, key=lambda event: event.start_time)
    grouped: list[list[FrigateDetection]] = []
    current: list[FrigateDetection] = []
    cluster_end = 0.0

    for event in sorted_events:
        end = event_end(event, missing_end_seconds)
        if not current:
            current = [event]
            cluster_end = end
            continue
        if event.start_time <= cluster_end + gap_seconds:
            current.append(event)
            cluster_end = max(cluster_end, end)
        else:
            grouped.append(current)
            current = [event]
            cluster_end = end
    if current:
        grouped.append(current)

    clusters: list[ActivityCluster] = []
    for group in grouped:
        start = min(event.start_time for event in group)
        end = max(event_end(event, missing_end_seconds) for event in group)
        zones = {zone for event in group for zone in event.zones}
        cluster = ActivityCluster(
            camera=camera,
            events=group,
            start_time=start,
            end_time=end,
            max_concurrent_dogs=max_concurrent(group, "dog", missing_end_seconds),
            max_concurrent_persons=max_concurrent(group, "person", missing_end_seconds),
            max_concurrent_cats=max_concurrent(group, "cat", missing_end_seconds),
            zones=zones,
            motion_sum=motion_for_window(frigate_conn, camera, start, end),
            person_dog_overlap_seconds=person_dog_overlap_seconds(group, missing_end_seconds),
            source_files=collect_source_files(group),
        )
        clusters.append(cluster)
    return clusters


def zones_match(cluster_zones: set[str], configured: list[str]) -> bool:
    if not cluster_zones or not configured:
        return False
    configured_lower = {zone.lower() for zone in configured}
    return any(zone.lower() in configured_lower for zone in cluster_zones)


def motion_level(motion_sum: int, rules: dict[str, Any]) -> str:
    if motion_sum >= int(rules["motion"].get("distress_threshold", 800)):
        return "distress"
    if motion_sum >= int(rules["motion"]["high_threshold"]):
        return "high"
    if motion_sum >= int(rules["motion"]["moderate_threshold"]):
        return "moderate"
    return "low"


def motion_requirement_met(level_required: str, motion_sum: int, rules: dict[str, Any]) -> bool:
    if level_required in {"none", None, ""}:
        return True
    actual = motion_level(motion_sum, rules)
    if level_required == "moderate":
        return actual in {"moderate", "high", "distress"}
    if level_required == "high":
        return actual in {"high", "distress"}
    if level_required == "distress":
        return actual == "distress"
    return True


def rule_is_active(rules: dict[str, Any], event_type: str) -> bool:
    priority = rules.get("priorities", {}).get(event_type)
    if priority == "inactive":
        return False
    rule = rules.get("rules", {}).get(event_type, {})
    if rule.get("enabled") is False:
        return False
    return True


def rule_priority(rules: dict[str, Any], event_type: str) -> int:
    priority = rules.get("priorities", {}).get(event_type, 0)
    if priority == "inactive":
        return 0
    return int(priority or 0)


def concern_level_from_score(score: int) -> str:
    if score >= 75:
        return "high"
    if score >= 50:
        return "moderate"
    return "info"


def clamp_score(value: int) -> int:
    return min(100, max(1, int(value)))


def apply_scoring(
    rules: dict[str, Any],
    event_type: str,
    cluster: ActivityCluster | None = None,
    confidence: float = 0.5,
) -> dict[str, Any]:
    scoring = rules.get("scoring", {}).get(event_type, {})
    rule = rules.get("rules", {}).get(event_type, {})

    priority = scoring.get("priority", rule_priority(rules, event_type))
    concern = scoring.get("concern", 30)
    content = scoring.get("content", 30)

    if cluster and event_type == "pack_play":
        play_zones = rules.get("zones", {}).get("play", [])
        if zones_match(cluster.zones, play_zones):
            content = min(100, int(content) + 10)
        elif play_zones and cluster.zones:
            content = max(1, int(content) - 5)

    priority = clamp_score(int(priority) + int((confidence - 0.5) * 10))
    novelty = int(scoring.get("novelty", 35))
    if event_type in {"possible_distress", "rough_play_possible_fight", "lone_wolf_possible_concern"}:
        novelty = min(100, novelty + 10)
    if event_type in {"zoomies", "pack_gathering", "human_arrival_response"}:
        novelty = min(100, novelty + 15)

    return {
        "priority_score": priority,
        "concern_score": clamp_score(concern),
        "content_score": clamp_score(content),
        "novelty_score": clamp_score(novelty),
        "concern_level": concern_level_from_score(clamp_score(concern)),
        "requires_review": bool(
            scoring.get("requires_review", rule.get("requires_review", False))
        ),
        "alert_candidate": bool(
            scoring.get("alert_candidate", rule.get("alert_candidate", False))
        ),
    }


def rule_flags(
    rules: dict[str, Any],
    event_type: str,
    cluster: ActivityCluster | None = None,
    confidence: float = 0.5,
) -> dict[str, Any]:
    return apply_scoring(rules, event_type, cluster, confidence)


def make_event(
    cluster: ActivityCluster,
    rules: dict[str, Any],
    event_type: str,
    confidence: float,
    summary: str,
    metadata: dict[str, Any],
    source_events: list[FrigateDetection] | None = None,
) -> BehavioralEvent:
    flags = rule_flags(rules, event_type, cluster, confidence)
    events = source_events or cluster.events
    source_files = collect_source_files(events) or cluster.source_files
    duration = max(0.0, cluster.end_time - cluster.start_time)
    return BehavioralEvent(
        event_type=event_type,
        camera=cluster.camera,
        start_time=cluster.start_time,
        end_time=cluster.end_time,
        duration_seconds=round(duration, 2),
        confidence=round(min(max(confidence, 0.0), 1.0), 2),
        source_frigate_event_ids=[event.id for event in events],
        source_files=source_files,
        summary=summary,
        metadata=metadata,
        priority_score=flags["priority_score"],
        concern_score=flags["concern_score"],
        content_score=flags["content_score"],
        novelty_score=flags["novelty_score"],
        concern_level=flags["concern_level"],
        requires_review=flags["requires_review"],
        alert_candidate=flags["alert_candidate"],
    )


def base_metadata(cluster: ActivityCluster, rules: dict[str, Any]) -> dict[str, Any]:
    return {
        "max_concurrent_dogs": cluster.max_concurrent_dogs,
        "max_concurrent_persons": cluster.max_concurrent_persons,
        "max_concurrent_cats": cluster.max_concurrent_cats,
        "motion_sum": cluster.motion_sum,
        "motion_level": motion_level(cluster.motion_sum, rules),
        "dog_events_per_minute": round(cluster.dog_events_per_minute, 2),
        "zones": sorted(cluster.zones),
        "person_dog_overlap_seconds": cluster.person_dog_overlap_seconds,
    }


def parse_event_data(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def path_displacement(path_data: list[Any]) -> float:
    if not path_data or len(path_data) < 2:
        return 0.0
    total = 0.0
    for index in range(1, len(path_data)):
        point_prev = path_data[index - 1]
        point_curr = path_data[index]
        if not isinstance(point_prev, list) or not isinstance(point_curr, list):
            continue
        if len(point_prev) < 1 or len(point_curr) < 1:
            continue
        pos_prev = point_prev[0]
        pos_curr = point_curr[0]
        if not isinstance(pos_prev, list) or not isinstance(pos_curr, list):
            continue
        if len(pos_prev) < 2 or len(pos_curr) < 2:
            continue
        total += math.hypot(float(pos_curr[0]) - float(pos_prev[0]), float(pos_curr[1]) - float(pos_prev[1]))
    return total


def compute_rapid_movement_signal(
    cluster: ActivityCluster,
    rules: dict[str, Any],
) -> dict[str, Any]:
    rm_rule = rules.get("rules", {}).get("rapid_movement", {})
    min_epm = float(rm_rule.get("min_dog_events_per_minute", 5))
    extreme_epm = float(rm_rule.get("extreme_dog_events_per_minute", 10))
    min_path = float(rm_rule.get("min_path_displacement", 1.0))
    min_motion = str(rm_rule.get("min_motion_score", "moderate"))

    max_speed = 0.0
    path_displacement_sum = 0.0
    for event in cluster.dog_events:
        speed = float(event.data.get("average_estimated_speed", 0) or 0)
        max_speed = max(max_speed, speed)
        path_displacement_sum += path_displacement(event.data.get("path_data") or [])

    epm = cluster.dog_events_per_minute
    motion_ok = motion_requirement_met(min_motion, cluster.motion_sum, rules)
    level = motion_level(cluster.motion_sum, rules)
    frequent_detections = epm >= min_epm
    path_signal = path_displacement_sum >= min_path

    is_rapid = motion_ok and cluster.max_concurrent_dogs >= int(rm_rule.get("min_dogs", 1)) and (
        frequent_detections or path_signal
    )
    is_extreme = is_rapid and (
        epm >= extreme_epm
        or level == "distress"
        or max_speed > 0.15
        or path_displacement_sum >= min_path * 2
    )
    rough_play_hint = (
        is_rapid
        and cluster.max_concurrent_dogs == 2
        and level in {"high", "distress"}
    )

    return {
        "rapid_movement": is_rapid,
        "extreme": is_extreme,
        "rough_play_hint": rough_play_hint,
        "dog_events_per_minute": round(epm, 2),
        "max_estimated_speed": round(max_speed, 4),
        "path_displacement": round(path_displacement_sum, 3),
        "motion_level": level,
    }


def peak_dog_events_per_minute(
    dog_events: list[FrigateDetection],
    window_start: float,
    window_end: float,
    missing_end_seconds: float,
) -> float:
    if window_end <= window_start:
        return 0.0
    count = sum(
        1
        for event in dog_events
        if window_start <= event.start_time <= window_end
    )
    duration = window_end - window_start
    if duration <= 0:
        return 0.0
    return count / duration * 60.0


def find_best_rapid_window(
    cluster: ActivityCluster,
    rules: dict[str, Any],
    frigate_conn: sqlite3.Connection,
    missing_end_seconds: float,
) -> tuple[float, float, dict[str, Any]] | None:
    rm_rule = rules.get("rules", {}).get("rapid_movement", {})
    min_dur = float(rm_rule.get("min_duration_seconds", 5))
    max_dur = float(rm_rule.get("max_duration_seconds", 90))
    min_epm = float(rm_rule.get("min_dog_events_per_minute", 5))
    min_motion = str(rm_rule.get("min_motion_score", "moderate"))

    dog_events = cluster.dog_events
    if not dog_events:
        return None

    best: tuple[float, float, dict[str, Any]] | None = None
    best_epm = 0.0
    anchors = sorted({event.start_time for event in dog_events})

    for anchor in anchors:
        win_start = anchor
        win_end = min(win_start + max_dur, cluster.end_time)
        if win_end - win_start < min_dur:
            continue

        epm = peak_dog_events_per_minute(dog_events, win_start, win_end, missing_end_seconds)
        motion_sum = motion_for_window(frigate_conn, cluster.camera, win_start, win_end)
        motion_ok = motion_requirement_met(min_motion, motion_sum, rules)
        if not motion_ok or epm < min_epm:
            continue

        window_max_dogs = max_concurrent(
            [
                event
                for event in dog_events
                if event.start_time <= win_end
                and event_end(event, missing_end_seconds) >= win_start
            ],
            "dog",
            missing_end_seconds,
        )
        if window_max_dogs < int(rm_rule.get("min_dogs", 1)):
            continue

        path_displacement_sum = 0.0
        max_speed = 0.0
        for event in dog_events:
            if win_start <= event.start_time <= win_end:
                max_speed = max(max_speed, float(event.data.get("average_estimated_speed", 0) or 0))
                path_displacement_sum += path_displacement(event.data.get("path_data") or [])

        level = motion_level(motion_sum, rules)
        extreme_epm = float(rm_rule.get("extreme_dog_events_per_minute", 10))
        min_path = float(rm_rule.get("min_path_displacement", 1.0))
        signal = {
            "rapid_movement": True,
            "extreme": (
                epm >= extreme_epm
                or level == "distress"
                or max_speed > 0.15
                or path_displacement_sum >= min_path * 2
            ),
            "rough_play_hint": window_max_dogs == 2 and level in {"high", "distress"},
            "dog_events_per_minute": round(epm, 2),
            "max_estimated_speed": round(max_speed, 4),
            "path_displacement": round(path_displacement_sum, 3),
            "motion_level": level,
            "window_start": win_start,
            "window_end": win_end,
        }

        if epm > best_epm:
            best_epm = epm
            best = (win_start, win_end, signal)

    return best


def window_pack_play_conditions(
    max_dogs: int,
    duration: float,
    motion_sum: int,
    rules: dict[str, Any],
) -> bool:
    pack_rule = rules["rules"]["pack_play"]
    return (
        max_dogs >= int(pack_rule["min_dogs"])
        and duration >= float(pack_rule["min_duration_seconds"])
        and motion_requirement_met(str(pack_rule["require_motion"]), motion_sum, rules)
    )


def classify_rapid_movement_event(
    cluster: ActivityCluster,
    rules: dict[str, Any],
    rapid_signal: dict[str, Any],
    window_start: float | None = None,
    window_end: float | None = None,
) -> BehavioralEvent:
    start = window_start if window_start is not None else cluster.start_time
    end = window_end if window_end is not None else cluster.end_time
    duration = max(0.0, end - start)
    dogs = cluster.max_concurrent_dogs
    if window_start is not None and window_end is not None:
        missing_end = float(rules["clustering"]["missing_end_time_seconds"])
        window_dogs = [
            event
            for event in cluster.dog_events
            if event.start_time <= end and event_end(event, missing_end) >= start
        ]
        dogs = max_concurrent(window_dogs, "dog", missing_end) if window_dogs else dogs

    meta = base_metadata(cluster, rules)
    meta["rapid_movement_signal"] = rapid_signal
    if window_start is not None:
        meta["rapid_window_start"] = window_start
        meta["rapid_window_end"] = window_end
    level = rapid_signal.get("motion_level", meta["motion_level"])

    if rapid_signal.get("rough_play_hint"):
        summary = (
            f"Rapid movement may indicate rough play — {dogs} dogs, {level} motion for "
            f"{duration:.0f}s (not a confirmed fight)."
        )
        confidence = 0.65 + min(rapid_signal.get("dog_events_per_minute", 0) / 20.0, 0.2)
    else:
        summary = (
            f"Rapid movement detected: up to {dogs} dog(s) moving quickly for "
            f"{duration:.0f}s with {level} motion."
        )
        confidence = 0.55 + min(rapid_signal.get("dog_events_per_minute", 0) / 15.0, 0.25)

    flags = rule_flags(rules, "rapid_movement", cluster, confidence)
    source_events = cluster.dog_events or cluster.events
    source_files = collect_source_files(source_events) or cluster.source_files
    return BehavioralEvent(
        event_type="rapid_movement",
        camera=cluster.camera,
        start_time=start,
        end_time=end,
        duration_seconds=round(duration, 2),
        confidence=round(min(max(confidence, 0.0), 1.0), 2),
        source_frigate_event_ids=[event.id for event in source_events],
        source_files=source_files,
        summary=summary,
        metadata=meta,
        priority_score=flags["priority_score"],
        concern_score=flags["concern_score"],
        content_score=flags["content_score"],
        novelty_score=flags["novelty_score"],
        concern_level=flags["concern_level"],
        requires_review=flags["requires_review"],
        alert_candidate=flags["alert_candidate"],
    )


def pack_play_conditions(cluster: ActivityCluster, rules: dict[str, Any]) -> bool:
    pack_rule = rules["rules"]["pack_play"]
    duration = cluster.duration_seconds
    return (
        cluster.max_concurrent_dogs >= int(pack_rule["min_dogs"])
        and duration >= float(pack_rule["min_duration_seconds"])
        and motion_requirement_met(str(pack_rule["require_motion"]), cluster.motion_sum, rules)
    )


def classify_operational_events(
    cluster: ActivityCluster,
    rules: dict[str, Any],
    rapid_signal: dict[str, Any],
) -> list[BehavioralEvent]:
    events: list[BehavioralEvent] = []
    rule_defs = rules["rules"]
    duration = cluster.duration_seconds
    meta = base_metadata(cluster, rules)

    if rule_is_active(rules, "human_entered_area") and cluster.max_concurrent_persons >= 1:
        person_rule = rule_defs["human_entered_area"]
        if duration >= float(person_rule["min_duration_seconds"]):
            events.append(
                make_event(
                    cluster,
                    rules,
                    "human_entered_area",
                    0.95,
                    (
                        f"Person detected in {cluster.camera} view for "
                        f"{duration:.0f}s (Frigate detection — factual)."
                    ),
                    meta,
                    source_events=cluster.person_events or cluster.events,
                )
            )

    if rule_is_active(rules, "human_dog_interaction"):
        hd_rule = rule_defs["human_dog_interaction"]
        if (
            cluster.max_concurrent_dogs >= 1
            and cluster.max_concurrent_persons >= 1
            and cluster.person_dog_overlap_seconds >= float(hd_rule["min_overlap_seconds"])
        ):
            events.append(
                make_event(
                    cluster,
                    rules,
                    "human_dog_interaction",
                    0.9 + min(cluster.person_dog_overlap_seconds / 30.0, 0.08),
                    (
                        f"Person and dog detected together for "
                        f"{cluster.person_dog_overlap_seconds:.0f}s — human-dog interaction candidate."
                    ),
                    meta,
                )
            )

    if rule_is_active(rules, "rough_play_possible_fight") and not pack_play_conditions(cluster, rules):
        rp_rule = rule_defs["rough_play_possible_fight"]
        max_dogs = int(rp_rule.get("max_dogs", cluster.max_concurrent_dogs))
        if (
            cluster.max_concurrent_dogs >= int(rp_rule["min_dogs"])
            and cluster.max_concurrent_dogs <= max_dogs
            and duration >= float(rp_rule["min_duration_seconds"])
            and motion_requirement_met(str(rp_rule["require_motion"]), cluster.motion_sum, rules)
            and cluster.dog_events_per_minute >= float(rp_rule["min_dog_events_per_minute"])
        ):
            confidence = 0.6 + min(cluster.dog_events_per_minute / 20.0, 0.25)
            rp_meta = dict(meta)
            if rapid_signal.get("rough_play_hint") or rapid_signal.get("rapid_movement"):
                confidence += 0.1
                rp_meta["rapid_movement_support"] = True
                rp_meta["rapid_movement_signal"] = rapid_signal
            events.append(
                make_event(
                    cluster,
                    rules,
                    "rough_play_possible_fight",
                    confidence,
                    (
                        f"Possible rough play candidate: {cluster.max_concurrent_dogs} dogs, "
                        f"high motion for {duration:.0f}s — needs review, not a confirmed fight."
                    ),
                    rp_meta,
                )
            )

    if rule_is_active(rules, "possible_distress") and not pack_play_conditions(cluster, rules):
        pd_rule = rule_defs["possible_distress"]
        max_dogs = int(pd_rule.get("max_dogs", cluster.max_concurrent_dogs))
        distress_motion = motion_requirement_met("distress", cluster.motion_sum, rules)
        rapid_movement = cluster.dog_events_per_minute >= float(pd_rule["min_dog_events_per_minute"])
        if (
            cluster.max_concurrent_dogs >= int(pd_rule["min_dogs"])
            and cluster.max_concurrent_dogs <= max_dogs
            and duration >= float(pd_rule["min_duration_seconds"])
            and distress_motion
            and rapid_movement
        ):
            confidence = 0.65 + (0.15 if distress_motion else 0.05)
            pd_meta = dict(meta)
            if rapid_signal.get("extreme"):
                confidence += 0.12
                pd_meta["rapid_movement_support"] = True
                pd_meta["rapid_movement_signal"] = rapid_signal
            elif rapid_signal.get("rapid_movement"):
                confidence += 0.05
                pd_meta["rapid_movement_support"] = True
                pd_meta["rapid_movement_signal"] = rapid_signal
            events.append(
                make_event(
                    cluster,
                    rules,
                    "possible_distress",
                    confidence,
                    (
                        f"Possible distress candidate: {cluster.max_concurrent_dogs} dogs clustered with "
                        f"{meta['motion_level']} motion for {duration:.0f}s — needs review, not confirmed."
                    ),
                    pd_meta,
                )
            )

    if rule_is_active(rules, "gate_activity"):
        gate_rule = rule_defs["gate_activity"]
        gate_zones = rules["zones"].get("gate", [])
        person_min = float(gate_rule.get("min_duration_person_seconds", gate_rule["min_duration_seconds"]))
        dog_min = float(gate_rule.get("min_duration_dog_only_seconds", 60))
        has_person = cluster.max_concurrent_persons >= 1
        duration_ok = duration >= (person_min if has_person else dog_min)
        motion_ok = True
        if not has_person:
            motion_ok = motion_requirement_met(
                str(gate_rule.get("require_motion_dog_only", "moderate")),
                cluster.motion_sum,
                rules,
            )
        if (
            zones_match(cluster.zones, gate_zones)
            and duration_ok
            and motion_ok
            and (has_person or cluster.max_concurrent_dogs >= 1)
        ):
            events.append(
                make_event(
                    cluster,
                    rules,
                    "gate_activity",
                    0.8 if has_person else 0.65,
                    (
                        f"Gate activity: {'person' if has_person else 'dog(s)'} near gate zone for "
                        f"{duration:.0f}s on {cluster.camera}."
                    ),
                    meta,
                )
            )

    return events


def classify_content_event(
    cluster: ActivityCluster,
    rules: dict[str, Any],
    skip_human_interaction: bool,
    rapid_signal: dict[str, Any],
) -> BehavioralEvent | None:
    rule_defs = rules["rules"]
    duration = cluster.duration_seconds
    meta = base_metadata(cluster, rules)

    if cluster.max_concurrent_dogs == 0 and cluster.max_concurrent_persons == 0:
        return None

    pack_rule = rule_defs["pack_play"]
    in_play_zone = zones_match(cluster.zones, rules.get("zones", {}).get("play", []))
    if (
        rule_is_active(rules, "pack_play")
        and cluster.max_concurrent_dogs >= int(pack_rule["min_dogs"])
        and duration >= float(pack_rule["min_duration_seconds"])
        and motion_requirement_met(str(pack_rule["require_motion"]), cluster.motion_sum, rules)
    ):
        confidence = 0.55
        confidence += min(cluster.max_concurrent_dogs / int(pack_rule["min_dogs"]) * 0.15, 0.2)
        confidence += min(duration / float(pack_rule["min_duration_seconds"]) * 0.15, 0.15)
        if motion_level(cluster.motion_sum, rules) in {"high", "distress"}:
            confidence += 0.1
        zone_note = " in play zone" if in_play_zone else ""
        if pack_rule.get("prefer_play_zone") and cluster.zones and not in_play_zone:
            zone_note = " (outside play zone)"
        pack_meta = dict(meta)
        if rapid_signal.get("rapid_movement"):
            pack_meta["rapid_movement_support"] = True
            pack_meta["rapid_movement_signal"] = rapid_signal
        return make_event(
            cluster,
            rules,
            "pack_play",
            confidence,
            (
                f"Pack play detected{zone_note}: up to {cluster.max_concurrent_dogs} dogs active for "
                f"{duration:.0f}s with {meta['motion_level']} motion."
            ),
            pack_meta,
        )

    fence_rule = rule_defs["fence_investigation"]
    if (
        rule_is_active(rules, "fence_investigation")
        and cluster.max_concurrent_dogs >= int(fence_rule["min_dogs"])
        and duration >= float(fence_rule["min_duration_seconds"])
        and zones_match(cluster.zones, rules["zones"]["fence"])
    ):
        return make_event(
            cluster,
            rules,
            "fence_investigation",
            0.75,
            (
                f"Fence investigation: {cluster.max_concurrent_dogs} dogs active for "
                f"{duration:.0f}s near perimeter zones."
            ),
            meta,
        )

    house_rule = rule_defs["dog_house_activity"]
    if (
        rule_is_active(rules, "dog_house_activity")
        and cluster.max_concurrent_dogs >= 1
        and duration >= float(house_rule["min_duration_seconds"])
        and zones_match(cluster.zones, rules["zones"]["dog_house"])
    ):
        return make_event(
            cluster,
            rules,
            "dog_house_activity",
            0.7,
            (
                f"Dog house activity: dogs present for {duration:.0f}s "
                f"near shelter zones on {cluster.camera}."
            ),
            meta,
        )

    human_rule = rule_defs["human_interaction"]
    if (
        not skip_human_interaction
        and rule_is_active(rules, "human_interaction")
        and cluster.max_concurrent_dogs >= 1
        and cluster.max_concurrent_persons >= 1
        and cluster.person_dog_overlap_seconds >= float(human_rule["min_overlap_seconds"])
    ):
        return make_event(
            cluster,
            rules,
            "human_interaction",
            0.85 + min(cluster.person_dog_overlap_seconds / 30.0, 0.1),
            (
                f"Person and dog detected together for "
                f"{cluster.person_dog_overlap_seconds:.0f}s on {cluster.camera}."
            ),
            meta,
        )

    lone_rule = rule_defs["lone_wolf_possible_concern"]
    if (
        rule_is_active(rules, "lone_wolf_possible_concern")
        and cluster.max_concurrent_dogs <= int(lone_rule["max_dogs"])
        and cluster.max_concurrent_dogs >= 1
        and duration >= float(lone_rule["min_duration_seconds"])
    ):
        return make_event(
            cluster,
            rules,
            "lone_wolf_possible_concern",
            0.65 + min(duration / float(lone_rule["min_duration_seconds"]) * 0.1, 0.2),
            (
                f"Lone wolf concern: one dog sustained solo activity for "
                f"{duration / 60:.1f} minutes away from the pack."
            ),
            meta,
        )

    general_rule = rule_defs["general_pack_activity"]
    if (
        rule_is_active(rules, "general_pack_activity")
        and cluster.max_concurrent_dogs >= int(general_rule["min_dogs"])
        and duration >= float(general_rule["min_duration_seconds"])
    ):
        return make_event(
            cluster,
            rules,
            "general_pack_activity",
            0.5 + min(cluster.max_concurrent_dogs * 0.05, 0.2),
            (
                f"General pack activity: up to {cluster.max_concurrent_dogs} dogs "
                f"active for {duration:.0f}s."
            ),
            meta,
        )

    return None


def is_night_timestamp(timestamp: float) -> bool:
    hour = datetime.fromtimestamp(timestamp).astimezone().hour
    return hour >= 22 or hour < 6


def classify_intelligence_events(
    cluster: ActivityCluster,
    rules: dict[str, Any],
    rapid_signal: dict[str, Any],
    existing_types: set[str],
) -> list[BehavioralEvent]:
    events: list[BehavioralEvent] = []
    rule_defs = rules.get("rules", {})
    duration = cluster.duration_seconds
    meta = base_metadata(cluster, rules)

    if (
        rule_is_active(rules, "zoomies")
        and "rapid_movement" not in existing_types
        and "pack_play" not in existing_types
        and cluster.max_concurrent_dogs <= 2
        and rapid_signal.get("extreme")
        and duration <= float(rule_defs.get("zoomies", {}).get("max_duration_seconds", 45))
    ):
        events.append(
            make_event(
                cluster,
                rules,
                "zoomies",
                0.7,
                (
                    f"Zoomies detected: up to {cluster.max_concurrent_dogs} dog(s) with "
                    f"extreme rapid movement for {duration:.0f}s."
                ),
                {**meta, "rapid_movement_signal": rapid_signal},
            )
        )

    play_zones = rules.get("zones", {}).get("play", [])
    if (
        rule_is_active(rules, "pack_gathering")
        and cluster.max_concurrent_dogs >= int(rule_defs["pack_gathering"]["min_dogs"])
        and duration >= float(rule_defs["pack_gathering"]["min_duration_seconds"])
        and zones_match(cluster.zones, play_zones)
        and "pack_play" not in existing_types
    ):
        events.append(
            make_event(
                cluster,
                rules,
                "pack_gathering",
                0.72,
                (
                    f"Pack gathering: {cluster.max_concurrent_dogs} dogs converged in play area "
                    f"for {duration:.0f}s."
                ),
                meta,
            )
        )

    if (
        rule_is_active(rules, "dog_isolation")
        and cluster.max_concurrent_dogs == 1
        and duration >= float(rule_defs["dog_isolation"]["min_duration_seconds"])
        and not pack_play_conditions(cluster, rules)
    ):
        events.append(
            make_event(
                cluster,
                rules,
                "dog_isolation",
                0.68,
                (
                    f"Dog isolation: one dog active solo for {duration / 60:.1f} minutes "
                    f"away from the main pack."
                ),
                meta,
            )
        )

    if (
        rule_is_active(rules, "night_activity")
        and cluster.max_concurrent_dogs >= 1
        and is_night_timestamp(cluster.start_time)
        and duration >= float(rule_defs["night_activity"]["min_duration_seconds"])
    ):
        events.append(
            make_event(
                cluster,
                rules,
                "night_activity",
                0.75,
                (
                    f"Night activity: dogs active during night hours for {duration:.0f}s "
                    f"with {meta['motion_level']} motion."
                ),
                meta,
            )
        )

    gate_zones = rules.get("zones", {}).get("gate", [])
    if (
        rule_is_active(rules, "human_arrival_response")
        and cluster.max_concurrent_persons >= 1
        and cluster.max_concurrent_dogs >= int(rule_defs["human_arrival_response"]["min_dogs"])
        and zones_match(cluster.zones, gate_zones)
        and duration >= float(rule_defs["human_arrival_response"]["min_duration_seconds"])
    ):
        events.append(
            make_event(
                cluster,
                rules,
                "human_arrival_response",
                0.8,
                (
                    f"Human arrival response: person at gate with "
                    f"{cluster.max_concurrent_dogs} dogs responding for {duration:.0f}s."
                ),
                meta,
                source_events=cluster.person_events + cluster.dog_events,
            )
        )

    return events


def classify_cluster(
    cluster: ActivityCluster,
    rules: dict[str, Any],
    frigate_conn: sqlite3.Connection,
) -> list[BehavioralEvent]:
    rapid_signal = compute_rapid_movement_signal(cluster, rules)
    operational = classify_operational_events(cluster, rules, rapid_signal)
    has_human_dog = any(event.event_type == "human_dog_interaction" for event in operational)
    content = classify_content_event(
        cluster, rules, skip_human_interaction=has_human_dog, rapid_signal=rapid_signal
    )
    if content:
        operational.append(content)

    missing_end = float(rules["clustering"]["missing_end_time_seconds"])
    best_window = find_best_rapid_window(cluster, rules, frigate_conn, missing_end)
    if best_window and rule_is_active(rules, "rapid_movement"):
        win_start, win_end, window_signal = best_window
        win_duration = win_end - win_start
        win_motion = motion_for_window(frigate_conn, cluster.camera, win_start, win_end)
        win_dogs = max_concurrent(
            [
                event
                for event in cluster.dog_events
                if event.start_time <= win_end and event_end(event, missing_end) >= win_start
            ],
            "dog",
            missing_end,
        )
        pack_play_on_window = window_pack_play_conditions(win_dogs, win_duration, win_motion, rules)
        if not pack_play_on_window:
            operational.append(
                classify_rapid_movement_event(
                    cluster,
                    rules,
                    window_signal,
                    window_start=win_start,
                    window_end=win_end,
                )
            )

    existing_types = {event.event_type for event in operational}
    operational.extend(
        classify_intelligence_events(cluster, rules, rapid_signal, existing_types)
    )

    return dedupe_cluster_events(operational)


def dedupe_cluster_events(events: list[BehavioralEvent]) -> list[BehavioralEvent]:
    types = {event.event_type for event in events}
    strong_content = types.intersection(
        {"pack_play", "rapid_movement", "zoomies", "pack_gathering", "fence_investigation", "dog_house_activity"}
    )
    result: list[BehavioralEvent] = []
    for event in events:
        if event.event_type == "general_pack_activity" and strong_content:
            continue
        if event.event_type == "gate_activity" and (
            "human_entered_area" in types or "human_arrival_response" in types
        ):
            if event.metadata.get("max_concurrent_persons", 0) < 1:
                continue
        if event.event_type == "night_activity" and "pack_play" in types:
            continue
        result.append(event)
    return result


def behavioral_event_id(event: BehavioralEvent) -> str:
    digest = hashlib.sha256(
        f"{event.event_type}|{event.camera}|{event.start_time}|{event.end_time}".encode()
    ).hexdigest()
    return digest[:16]


def replace_events_for_day(
    conn: sqlite3.Connection,
    camera: str,
    start_ts: float,
    end_ts: float,
) -> None:
    conn.execute(
        """
        DELETE FROM behavioral_events
        WHERE camera = ?
          AND start_time >= ?
          AND start_time <= ?
        """,
        (camera, start_ts, end_ts),
    )


def store_events(conn: sqlite3.Connection, events: list[BehavioralEvent]) -> int:
    created_at = datetime.now().astimezone().isoformat()
    inserted = 0
    for event in events:
        conn.execute(
            """
            INSERT OR REPLACE INTO behavioral_events (
                id, event_type, camera, start_time, end_time, duration_seconds,
                confidence, source_frigate_event_ids, source_files, summary,
                metadata_json, created_at, priority_score, concern_score, content_score,
                novelty_score, concern_level, requires_review, alert_candidate
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                behavioral_event_id(event),
                event.event_type,
                event.camera,
                event.start_time,
                event.end_time,
                event.duration_seconds,
                event.confidence,
                json.dumps(event.source_frigate_event_ids),
                json.dumps(event.source_files),
                event.summary,
                json.dumps(event.metadata),
                created_at,
                event.priority_score,
                event.concern_score,
                event.content_score,
                event.novelty_score,
                event.concern_level,
                1 if event.requires_review else 0,
                1 if event.alert_candidate else 0,
            ),
        )
        inserted += 1
    conn.commit()
    return inserted


def run_engine(process_date: date, camera: str, rules_path: Path) -> dict[str, Any]:
    rules = load_rules(rules_path)
    camera = camera or rules.get("camera", "dogs1")
    start_ts, end_ts = local_day_bounds(process_date)

    frigate_conn = connect_frigate_db()
    try:
        detections = load_frigate_detections(frigate_conn, camera, start_ts, end_ts)
        clusters = build_clusters(detections, rules, frigate_conn)
        behavioral_events: list[BehavioralEvent] = []
        for cluster in clusters:
            behavioral_events.extend(classify_cluster(cluster, rules, frigate_conn))
    finally:
        frigate_conn.close()

    events_conn = sqlite3.connect(EVENTS_DB)
    try:
        migrate_events_db(events_conn)
        replace_events_for_day(events_conn, camera, start_ts, end_ts)
        inserted = store_events(events_conn, behavioral_events)
        from kennel.database import save_daily_baseline

        save_daily_baseline(process_date, [
            {
                "event_type": e.event_type,
                "id": behavioral_event_id(e),
            }
            for e in behavioral_events
        ])
    finally:
        events_conn.close()

    by_type: dict[str, int] = {}
    for event in behavioral_events:
        by_type[event.event_type] = by_type.get(event.event_type, 0) + 1

    return {
        "date": process_date.isoformat(),
        "camera": camera,
        "frigate_detections": len(detections),
        "clusters": len(clusters),
        "behavioral_events": len(behavioral_events),
        "by_type": by_type,
        "inserted": inserted,
    }


def main() -> int:
    args = parse_args()
    process_date = (
        date.fromisoformat(args.date)
        if args.date
        else datetime.now().astimezone().date()
    )
    rules = load_rules(args.rules)
    camera = args.camera or rules.get("camera", "dogs1")

    try:
        summary = run_engine(process_date, camera, args.rules)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"White Wolf Event Engine processed {summary['date']} ({summary['camera']})")
    print(f"Frigate detections: {summary['frigate_detections']}")
    print(f"Activity clusters: {summary['clusters']}")
    print(f"Behavioral events stored: {summary['behavioral_events']}")
    if summary["by_type"]:
        for event_type, count in sorted(summary["by_type"].items()):
            print(f"  - {event_type}: {count}")
    else:
        print("  - No behavioral events inferred for this date.")
    print(f"Database: {EVENTS_DB}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
