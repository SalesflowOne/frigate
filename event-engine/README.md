# White Wolf Event Engine (V2)

Converts raw Frigate object detections into **behavioral** and **operational** events for the White Wolf pack monitoring system.

## Architecture

```text
Reolink → Frigate (dog/person/cat detections) → Event Engine → events.db → Chief of Staff report
```

| Layer | Responsibility |
|-------|----------------|
| **Frigate** | Object detection, clips, snapshots, 24/7 recordings |
| **Event Engine V2** | Operational intelligence + content moments |
| **Chief of Staff** | Daily markdown report with human activity, concerns, and content |

Frigate detects **objects**. This engine infers **behavior patterns** and flags **operational candidates** for review.

## V2 operational events

| event_type | Purpose |
|------------|---------|
| `human_entered_area` | Factual — any person in camera view |
| `human_dog_interaction` | Person + dog overlap (higher priority than person alone) |
| `rough_play_possible_fight` | Possible rough play — **needs review**, not confirmed |
| `possible_distress` | Unusual motion/clustering — **needs review**, not confirmed |
| `gate_activity` | Person/dog at gate zone (only when Frigate zones exist) |
| `barking_or_noise_event` | **Inactive** — see barking note below |

## V1 content events (still supported)

`pack_play`, `fence_investigation`, `dog_house_activity`, `human_interaction`, `lone_wolf_possible_concern`, `general_pack_activity`

## Barking / noise

**Frigate visual detection alone cannot reliably detect barking.**

The `barking_or_noise_event` rule is configured in `rules.yml` with priority `inactive`. Enable it only after audio metadata or an audio analyzer is integrated.

## Run manually

```powershell
cd "D:\One OS\frigate"
py event-engine\white_wolf_event_engine.py
py chief-of-staff\dogs_chief_of_staff.py
```

Specific date:

```powershell
py event-engine\white_wolf_event_engine.py --date 2026-06-22
py chief-of-staff\dogs_chief_of_staff.py --date 2026-06-22
```

## Configuration

Edit `event-engine\rules.yml`:

- Rule thresholds under `rules:`
- Priority scores under `priorities:` (higher = more urgent)
- Zone names under `zones:` (must match Frigate zone names when configured)

## Output database

`event-engine\events.db` stores each event with:

- `priority_score`, `concern_level`, `requires_review`, `alert_candidate`
- Plus V1 fields: `event_type`, timestamps, confidence, source files, summary

Schema migrations run automatically — existing events are preserved; new columns are added on upgrade.

Re-running for the same date replaces that day's events only (idempotent).

## Future roadmap (not implemented)

- Web UI to edit `rules.yml`
- Gemini Vision on selected behavioral events
- Telegram daily delivery
- One OS dashboard
- Audio analyzer for barking detection
