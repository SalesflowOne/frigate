"""FastAPI server for White Wolf Kennel Intelligence Dashboard."""

from __future__ import annotations

import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from kennel.database import (
    add_review_action,
    get_clip_analyses,
    get_content_library,
    get_events,
    get_trends,
    summarize_day,
)
from kennel.media import enrich_event_media, find_recording_segment

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STORAGE_ROOT = PROJECT_ROOT / "storage"
EXPORTS_DIR = STORAGE_ROOT / "exports"
STATIC_DIR = Path(__file__).resolve().parent / "static"
FRIGATE_UI = "https://127.0.0.1:8971"

app = FastAPI(title="White Wolf Kennel Intelligence", version="2.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class ReviewRequest(BaseModel):
    action: str
    note: str = ""


def parse_date(value: str | None) -> date:
    if not value:
        return datetime.now().astimezone().date()
    return date.fromisoformat(value)


def safe_media_path(relative: str) -> Path:
    candidate = (STORAGE_ROOT / relative.replace("\\", "/").lstrip("/")).resolve()
    storage_resolved = STORAGE_ROOT.resolve()
    if not str(candidate).startswith(str(storage_resolved)):
        raise HTTPException(status_code=403, detail="Invalid media path")
    if not candidate.exists() or not candidate.is_file():
        raise HTTPException(status_code=404, detail="Media not found")
    return candidate


def with_media(events: list[dict]) -> list[dict]:
    return [enrich_event_media(event) for event in events]


@app.get("/api/health")
def health() -> dict:
    script = PROJECT_ROOT / "check_frigate_health.py"
    result = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=15,
        cwd=str(PROJECT_ROOT),
    )
    return {
        "ok": result.returncode == 0,
        "output": result.stdout.strip(),
        "error": result.stderr.strip(),
        "frigate_ui": FRIGATE_UI,
    }


@app.get("/api/links")
def links(camera: str = Query("dogs1")) -> dict:
    return {
        "frigate_live": f"{FRIGATE_UI}/{camera}",
        "frigate_review": f"{FRIGATE_UI}/review",
        "frigate_settings_zones": f"{FRIGATE_UI}/settings",
    }


@app.get("/api/today")
def today(
    report_date: str | None = Query(None, alias="date"),
    camera: str = Query("dogs1"),
) -> dict:
    events = get_events(parse_date(report_date), camera=camera)
    summary = summarize_day(events)
    summary["trends"] = get_trends(parse_date(report_date))
    return {
        "date": (report_date or datetime.now().astimezone().date().isoformat()),
        "camera": camera,
        "summary": summary,
        "frigate_live": f"{FRIGATE_UI}/{camera}",
    }


@app.get("/api/events")
def events(
    report_date: str | None = Query(None, alias="date"),
    camera: str = Query("dogs1"),
    event_type: str | None = None,
    limit: int = Query(500, le=1000),
) -> dict:
    parsed = parse_date(report_date)
    items = with_media(get_events(parsed, camera=camera, event_type=event_type, limit=limit))
    return {"date": parsed.isoformat(), "camera": camera, "events": items}


@app.get("/api/content/top10")
def content_top10(
    report_date: str | None = Query(None, alias="date"),
    camera: str = Query("dogs1"),
) -> dict:
    items = get_events(parse_date(report_date), camera=camera)
    analyses = {a["event_id"]: a for a in get_clip_analyses(parse_date(report_date))}

    def score(event: dict) -> tuple:
        boost = analyses.get(event["id"], {}).get("content_score_boost", 0)
        return (-(event.get("content_score", 0) + boost), -event.get("novelty_score", 0))

    ranked = sorted(items, key=score)[:10]
    return {"clips": with_media(ranked)}


@app.get("/api/content/library")
def content_library(limit: int = Query(100, le=500)) -> dict:
    return {"items": with_media(get_content_library(limit=limit))}


@app.get("/api/trends")
def trends(
    report_date: str | None = Query(None, alias="date"),
    days: int = Query(7, le=30),
) -> dict:
    return get_trends(parse_date(report_date), days=days)


@app.get("/api/exports")
def exports(report_date: str | None = Query(None, alias="date")) -> dict:
    parsed = parse_date(report_date)
    day_dir = EXPORTS_DIR / parsed.isoformat()
    if not day_dir.exists():
        return {"date": parsed.isoformat(), "files": []}
    files = [
        {
            "name": path.name,
            "path": str(path.relative_to(PROJECT_ROOT)),
            "size_bytes": path.stat().st_size,
        }
        for path in sorted(day_dir.iterdir())
        if path.is_file()
    ]
    return {"date": parsed.isoformat(), "files": files}


@app.get("/api/recording")
def recording(
    camera: str = Query("dogs1"),
    timestamp: float = Query(..., description="Unix timestamp"),
) -> dict:
    segment = find_recording_segment(camera, timestamp)
    if not segment:
        raise HTTPException(status_code=404, detail="No recording segment for timestamp")
    return segment


@app.get("/api/review")
def review_queue(
    report_date: str | None = Query(None, alias="date"),
    camera: str = Query("dogs1"),
) -> dict:
    items = get_events(parse_date(report_date), camera=camera)
    pending = [event for event in items if event.get("requires_review") and not event.get("review_status")]
    return {"pending": with_media(pending)}


@app.get("/api/ai/stories")
def ai_stories(report_date: str | None = Query(None, alias="date")) -> dict:
    return {"analyses": get_clip_analyses(parse_date(report_date))}


@app.post("/api/review/{event_id}")
def submit_review(event_id: str, body: ReviewRequest) -> dict:
    if body.action not in {"acknowledge", "dismiss", "promote"}:
        raise HTTPException(status_code=400, detail="action must be acknowledge, dismiss, or promote")
    add_review_action(event_id, body.action, body.note)
    return {"ok": True, "event_id": event_id, "action": body.action}


@app.get("/api/media")
def media(path: str = Query(..., description="Path relative to storage/")) -> FileResponse:
    normalized = path.replace("storage/", "").replace("storage\\", "")
    file_path = safe_media_path(normalized)
    return FileResponse(file_path)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
