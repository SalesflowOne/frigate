"""Read/write access to behavioral intelligence database."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EVENTS_DB = PROJECT_ROOT / "event-engine" / "events.db"


def local_day_bounds(report_date: date) -> tuple[float, float]:
    start = datetime.combine(report_date, time.min).astimezone()
    end = datetime.combine(report_date, time.max).astimezone()
    return start.timestamp(), end.timestamp()


def migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS behavioral_events (
            id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            camera TEXT NOT NULL,
            start_time REAL NOT NULL,
            end_time REAL NOT NULL,
            duration_seconds REAL NOT NULL,
            confidence REAL NOT NULL,
            source_frigate_event_ids TEXT NOT NULL,
            source_files TEXT NOT NULL,
            summary TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_behavioral_events_time
            ON behavioral_events(camera, start_time);
        CREATE TABLE IF NOT EXISTS review_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL,
            action TEXT NOT NULL,
            note TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_review_actions_event
            ON review_actions(event_id);
        """
    )
    existing = {row[1] for row in conn.execute("PRAGMA table_info(behavioral_events)").fetchall()}
    for column, definition in {
        "priority_score": "INTEGER NOT NULL DEFAULT 0",
        "concern_score": "INTEGER NOT NULL DEFAULT 0",
        "content_score": "INTEGER NOT NULL DEFAULT 0",
        "novelty_score": "INTEGER NOT NULL DEFAULT 0",
        "concern_level": "TEXT NOT NULL DEFAULT 'info'",
        "requires_review": "INTEGER NOT NULL DEFAULT 0",
        "alert_candidate": "INTEGER NOT NULL DEFAULT 0",
    }.items():
        if column not in existing:
            conn.execute(f"ALTER TABLE behavioral_events ADD COLUMN {column} {definition}")
    conn.commit()


def connect() -> sqlite3.Connection:
    EVENTS_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(EVENTS_DB)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    return conn


def row_to_event(row: sqlite3.Row) -> dict[str, Any]:
    event = dict(row)
    event["source_frigate_event_ids"] = json.loads(row["source_frigate_event_ids"] or "[]")
    event["source_files"] = json.loads(row["source_files"] or "[]")
    event["requires_review"] = bool(row["requires_review"])
    event["alert_candidate"] = bool(row["alert_candidate"])
    try:
        event["metadata"] = json.loads(row["metadata_json"] or "{}")
    except json.JSONDecodeError:
        event["metadata"] = {}
    return event


def get_events(
    report_date: date,
    camera: str = "dogs1",
    event_type: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    start_ts, end_ts = local_day_bounds(report_date)
    query = """
        SELECT * FROM behavioral_events
        WHERE camera = ? AND start_time >= ? AND start_time <= ?
    """
    params: list[Any] = [camera, start_ts, end_ts]
    if event_type:
        query += " AND event_type = ?"
        params.append(event_type)
    query += " ORDER BY start_time ASC LIMIT ?"
    params.append(limit)

    conn = connect()
    try:
        rows = conn.execute(query, params).fetchall()
        events = [row_to_event(row) for row in rows]
        reviews = latest_reviews(conn, [event["id"] for event in events])
        for event in events:
            event["review_status"] = reviews.get(event["id"])
        return events
    finally:
        conn.close()


def latest_reviews(conn: sqlite3.Connection, event_ids: list[str]) -> dict[str, str]:
    if not event_ids:
        return {}
    placeholders = ",".join("?" for _ in event_ids)
    rows = conn.execute(
        f"""
        SELECT event_id, action FROM review_actions
        WHERE event_id IN ({placeholders})
        ORDER BY id DESC
        """,
        event_ids,
    ).fetchall()
    result: dict[str, str] = {}
    for row in rows:
        if row["event_id"] not in result:
            result[row["event_id"]] = row["action"]
    return result


def add_review_action(event_id: str, action: str, note: str = "") -> None:
    conn = connect()
    try:
        conn.execute(
            """
            INSERT INTO review_actions (event_id, action, note, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (event_id, action, note, datetime.now().astimezone().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def summarize_day(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_type: dict[str, int] = {}
    zone_counts: dict[str, int] = {}
    for event in events:
        by_type[event["event_type"]] = by_type.get(event["event_type"], 0) + 1
        for zone in event.get("metadata", {}).get("zones") or []:
            zone_counts[zone] = zone_counts.get(zone, 0) + 1

    review_pending = [
        event for event in events if event.get("requires_review") and not event.get("review_status")
    ]
    alerts = [event for event in events if event.get("alert_candidate")]
    content = sorted(events, key=lambda e: (-e.get("content_score", 0), -e.get("confidence", 0)))
    priority = sorted(events, key=lambda e: (-e.get("priority_score", 0), -e.get("confidence", 0)))
    concern = sorted(events, key=lambda e: (-e.get("concern_score", 0), -e.get("confidence", 0)))

    return {
        "total_events": len(events),
        "by_type": by_type,
        "zone_counts": zone_counts,
        "review_pending_count": len(review_pending),
        "alert_count": len(alerts),
        "top_content": content[:10],
        "top_priority": priority[:10],
        "top_concern": concern[:10],
        "review_pending": review_pending[:20],
    }
