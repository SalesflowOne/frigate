# White Wolf Dogs Chief of Staff (V1)

Local reporting layer for the **dogs1** Frigate camera. Frigate handles always-on vision; this tool reads what Frigate already recorded and writes a Daily Pack Report.

## Architecture

```text
Reolink (dogs1) → Frigate (24/7 record + detect) → Event Engine → Chief of Staff report → (future) Gemini
```

| Layer | Role |
|-------|------|
| **Frigate** | Always-on local NVR: continuous recording, object detection (dog/person/cat), clips, snapshots |
| **Event Engine** | Infers behavioral events into `event-engine/events.db` |
| **Chief of Staff (this tool)** | Daily markdown report from Frigate media + behavioral events |
| **Gemini (future)** | Analyzes event clips only — not the live stream |

Frigate retention (V1):

- Continuous recordings: **3 days**
- Detection/alert segments: **14 days**
- Snapshots: **14 days**

## Prerequisites

- Frigate running via Docker in `D:\One OS\frigate`
- Python 3.10+ on Windows
- Optional: `ffprobe` locally, or Docker `frigate` container for duration probing

## Run a report manually

Run this while Frigate is healthy (`docker compose ps` shows `healthy`):

```powershell
cd "D:\One OS\frigate"
py event-engine\white_wolf_event_engine.py
py chief-of-staff\dogs_chief_of_staff.py
```

The event engine must run first so behavioral events are available in `event-engine/events.db`.

Report output:

```text
D:\One OS\frigate\reports\white-wolf-pack-report-YYYY-MM-DD.md
```

Run for a specific date:

```powershell
py chief-of-staff\dogs_chief_of_staff.py --date 2026-06-22
```

## Schedule it later (Windows Task Scheduler)

1. Open **Task Scheduler** → **Create Task**
2. Trigger: Daily at your preferred time (e.g. 9:00 PM)
3. Action: **Start a program**
   - Program: `python`
   - Arguments: `chief-of-staff\dogs_chief_of_staff.py`
   - Start in: `D:\One OS\frigate`
4. Save and test with **Run**

Alternative: run via a nightly batch file:

```bat
cd /d "D:\One OS\frigate"
py chief-of-staff\dogs_chief_of_staff.py
```

## AI vision (not active in V1)

`analyze_clip_with_ai()` is stubbed in `dogs_chief_of_staff.py`. No paid APIs are called in V1.

When ready for V2:

1. Copy `chief-of-staff\.env.example` to `chief-of-staff\.env`
2. Set `GEMINI_API_KEY`
3. Implement and enable `analyze_clip_with_ai()`

## Frigate dashboard

Still available at **https://127.0.0.1:8971** (localhost only).

After config changes:

```powershell
cd "D:\One OS\frigate"
docker compose restart frigate
```

## Files

| Path | Purpose |
|------|---------|
| `config/config.yml` | Frigate camera + retention settings |
| `storage/` | Frigate recordings, clips, snapshots |
| `config/frigate.db` | Frigate events and recording metadata |
| `chief-of-staff/dogs_chief_of_staff.py` | Report generator |
| `reports/` | Generated Daily Pack Reports |
