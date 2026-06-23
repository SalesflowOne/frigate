# White Wolf AI Kennel Intelligence Platform

Local AI-powered kennel intelligence for **White Wolf Shepherds** — behavioral inference, content discovery, and operational monitoring built on Frigate.

## Architecture

```
Reolink 4K (dogs1) → Frigate (detect / record / zones)
        ↓
Event Engine V3.1 → events.db (behavioral + scoring)
        ↓
Chief of Staff → Daily markdown report
        ↓
Kennel Dashboard (http://127.0.0.1:8787) + Telegram/Email delivery
```

## Quick start

```powershell
cd "D:\One OS\frigate"
docker compose up -d
pip install -r requirements.txt
py check_frigate_health.py
py event-engine\white_wolf_event_engine.py
py chief-of-staff\dogs_chief_of_staff.py
py run_kennel_dashboard.py
```

Open **http://127.0.0.1:8787** for the Kennel Intelligence Dashboard.

## Nightly pipeline

```powershell
py scripts\nightly_pipeline.py
py scripts\nightly_pipeline.py --dry-run-delivery
```

Runs: health check → event engine → report → Telegram/email (if configured).

## Frigate

- **Dashboard:** https://127.0.0.1:8971 (localhost only)
- **Camera:** dogs1 (Reolink E1 Outdoor Pro)
- **Retention:** 3 days continuous, 30 days detections/snapshots
- **Zones:** gate_zone, fence_zone, dog_house_zone, play_zone

## Behavioral events

| Category | Events |
|----------|--------|
| Content | pack_play, rapid_movement, zoomies, pack_gathering, fence_investigation, dog_house_activity |
| Human | human_entered_area, human_dog_interaction, human_arrival_response |
| Concern | rough_play_possible_fight, possible_distress, dog_isolation, lone_wolf_possible_concern |
| Security | gate_activity, night_activity, fence_investigation |

Scoring: **priority**, **concern**, **content**, **novelty** (1–100).

## Kennel Dashboard

| Tab | Purpose |
|-----|---------|
| Today | Summary cards, top priority/content, zone activity |
| Timeline | All behavioral events, filterable |
| Content | Top 10 content candidates with snapshots |
| Operations | Review queue, concerns, acknowledge/dismiss/promote |

## Delivery (.env)

```env
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
EMAIL_TO=
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
FRIGATE_API_TOKEN=
```

## Project layout

| Path | Purpose |
|------|---------|
| `config/config.yml` | Frigate camera, zones, retention |
| `event-engine/` | Behavioral inference engine |
| `kennel/` | Dashboard API + UI |
| `chief-of-staff/` | Daily reports + delivery |
| `content-engine/` | Gemini analysis + highlight export |
| `scripts/nightly_pipeline.py` | Automated nightly run (engine → report → AI → export → delivery) |
| `scripts/register_nightly_task.ps1` | Windows Task Scheduler registration |
| `check_frigate_health.py` | Frigate `/api/stats` health check |
| `storage/` | Recordings, clips (gitignored) |

## Phase 2 commands

```powershell
py content-engine\gemini_analyzer.py --date 2026-06-22
py content-engine\export_highlights.py --date 2026-06-22
py scripts\nightly_pipeline.py --skip-delivery
```

Set `GEMINI_API_KEY` in `chief-of-staff/.env` for AI captions. Highlight reels require `ffmpeg` on PATH.

## Roadmap status

- **Phase 1:** Event engine, scoring, reports, dashboard, health check, delivery prep ✅
- **Phase 2:** Gemini clip analysis, highlight exports, trends/baselines, dashboard media links ✅
- **Phase 3:** Collar-based dog ID, story engine — planned
- **Phase 4:** Mobile PWA, multi-camera — planned

Credentials live in `.env` (never commit).
