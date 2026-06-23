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

from kennel.database import add_review_action, get_events, summarize_day

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STORAGE_ROOT = PROJECT_ROOT / "storage"
STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="White Wolf Kennel Intelligence", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:*", "http://localhost:*"],
    allow_origin_regex=r"https?://(127\.0\.0\.1|localhost)(:\d+)?",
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
    }


@app.get("/api/today")
def today(
    report_date: str | None = Query(None, alias="date"),
    camera: str = Query("dogs1"),
) -> dict:
    events = get_events(parse_date(report_date), camera=camera)
    summary = summarize_day(events)
    return {
        "date": (report_date or datetime.now().astimezone().date().isoformat()),
        "camera": camera,
        "summary": summary,
    }


@app.get("/api/events")
def events(
    report_date: str | None = Query(None, alias="date"),
    camera: str = Query("dogs1"),
    event_type: str | None = None,
    limit: int = Query(500, le=1000),
) -> dict:
    parsed = parse_date(report_date)
    items = get_events(parsed, camera=camera, event_type=event_type, limit=limit)
    return {"date": parsed.isoformat(), "camera": camera, "events": items}


@app.get("/api/content/top10")
def content_top10(
    report_date: str | None = Query(None, alias="date"),
    camera: str = Query("dogs1"),
) -> dict:
    items = get_events(parse_date(report_date), camera=camera)
    ranked = sorted(items, key=lambda e: (-e.get("content_score", 0), -e.get("novelty_score", 0)))
    return {"clips": ranked[:10]}


@app.get("/api/review")
def review_queue(
    report_date: str | None = Query(None, alias="date"),
    camera: str = Query("dogs1"),
) -> dict:
    items = get_events(parse_date(report_date), camera=camera)
    pending = [event for event in items if event.get("requires_review") and not event.get("review_status")]
    return {"pending": pending}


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
