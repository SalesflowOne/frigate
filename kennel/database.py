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
        CREATE TABLE IF NOT EXISTS clip_analysis (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE,
            model TEXT NOT NULL,
            caption TEXT NOT NULL,
            tags_json TEXT NOT NULL,
            story_seed TEXT NOT NULL,
            content_score_boost INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS daily_baselines (
            report_date TEXT PRIMARY KEY,
            total_events INTEGER NOT NULL,
            event_counts_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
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
        analyses = latest_analyses(conn, [event["id"] for event in events])
        for event in events:
            event["review_status"] = reviews.get(event["id"])
            if event["id"] in analyses:
                event["ai_analysis"] = analyses[event["id"]]
        return events
    finally:
        conn.close()


def latest_analyses(conn: sqlite3.Connection, event_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not event_ids:
        return {}
    placeholders = ",".join("?" for _ in event_ids)
    rows = conn.execute(
        f"""
        SELECT event_id, model, caption, tags_json, story_seed, content_score_boost
        FROM clip_analysis WHERE event_id IN ({placeholders})
        """,
        event_ids,
    ).fetchall()
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        result[row["event_id"]] = {
            "model": row["model"],
            "caption": row["caption"],
            "tags": json.loads(row["tags_json"] or "[]"),
            "story_seed": row["story_seed"],
            "content_score_boost": row["content_score_boost"],
        }
    return result


def save_clip_analysis(
    event_id: str,
    model: str,
    caption: str,
    tags: list[str],
    story_seed: str,
    content_score_boost: int = 0,
) -> None:
    conn = connect()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO clip_analysis (
                event_id, model, caption, tags_json, story_seed, content_score_boost, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                model,
                caption,
                json.dumps(tags),
                story_seed,
                content_score_boost,
                datetime.now().astimezone().isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_clip_analyses(report_date: date) -> list[dict[str, Any]]:
    start_ts, end_ts = local_day_bounds(report_date)
    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT ca.* FROM clip_analysis ca
            JOIN behavioral_events be ON be.id = ca.event_id
            WHERE be.start_time >= ? AND be.start_time <= ?
            ORDER BY ca.content_score_boost DESC
            """,
            (start_ts, end_ts),
        ).fetchall()
        return [
            {
                "event_id": row["event_id"],
                "caption": row["caption"],
                "tags": json.loads(row["tags_json"] or "[]"),
                "story_seed": row["story_seed"],
                "content_score_boost": row["content_score_boost"],
            }
            for row in rows
        ]
    finally:
        conn.close()


def save_daily_baseline(report_date: date, events: list[dict[str, Any]]) -> None:
    by_type: dict[str, int] = {}
    for event in events:
        by_type[event["event_type"]] = by_type.get(event["event_type"], 0) + 1
    conn = connect()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO daily_baselines (report_date, total_events, event_counts_json, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                report_date.isoformat(),
                len(events),
                json.dumps(by_type),
                datetime.now().astimezone().isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def get_trends(report_date: date, days: int = 7) -> dict[str, Any]:
    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT report_date, total_events, event_counts_json
            FROM daily_baselines
            WHERE report_date <= ?
            ORDER BY report_date DESC
            LIMIT ?
            """,
            (report_date.isoformat(), days),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return {"days": 0, "avg_events": 0, "type_averages": {}}

    totals = [row["total_events"] for row in rows]
    type_totals: dict[str, list[int]] = {}
    for row in rows:
        counts = json.loads(row["event_counts_json"] or "{}")
        for key, value in counts.items():
            type_totals.setdefault(key, []).append(value)

    return {
        "days": len(rows),
        "avg_events": round(sum(totals) / len(totals), 1),
        "type_averages": {
            key: round(sum(values) / len(values), 1) for key, values in type_totals.items()
        },
    }


def get_content_library(limit: int = 100) -> list[dict[str, Any]]:
    conn = connect()
    try:
        rows = conn.execute(
            """
            SELECT be.*, ca.caption, ca.story_seed, ca.tags_json, ca.content_score_boost
            FROM behavioral_events be
            LEFT JOIN clip_analysis ca ON ca.event_id = be.id
            WHERE be.content_score >= 50
            ORDER BY (be.content_score + COALESCE(ca.content_score_boost, 0)) DESC, be.start_time DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        items = []
        for row in rows:
            event = row_to_event(row)
            if row["caption"]:
                event["ai_analysis"] = {
                    "caption": row["caption"],
                    "story_seed": row["story_seed"],
                    "tags": json.loads(row["tags_json"] or "[]"),
                    "content_score_boost": row["content_score_boost"],
                }
            items.append(event)
        return items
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
