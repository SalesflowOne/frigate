#!/usr/bin/env python3
"""Frigate health check via /api/stats (localhost only)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_STATS_URL = "https://127.0.0.1:8971/api/stats"
INTERNAL_STATS_URL = "http://127.0.0.1:5000/api/stats"
DEFAULT_CAMERA = "dogs1"
REQUEST_TIMEOUT_SECONDS = 10
PROJECT_ROOT = Path(__file__).resolve().parent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check Frigate health using /api/stats.")
    parser.add_argument(
        "--url",
        default=DEFAULT_STATS_URL,
        help=f"Frigate stats URL (default: {DEFAULT_STATS_URL}).",
    )
    parser.add_argument(
        "--camera",
        default=DEFAULT_CAMERA,
        help=f"Camera name to inspect (default: {DEFAULT_CAMERA}).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=REQUEST_TIMEOUT_SECONDS,
        help=f"HTTP timeout in seconds (default: {REQUEST_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--token",
        help="Frigate JWT/API bearer token (default: FRIGATE_API_TOKEN env var).",
    )
    parser.add_argument(
        "--no-docker-fallback",
        action="store_true",
        help="Do not query internal /api/stats via docker exec on 401.",
    )
    return parser.parse_args()


def load_dotenv_token() -> str:
    env_path = PROJECT_ROOT / ".env"
    if not env_path.exists():
        return ""
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("FRIGATE_API_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def fetch_url(
    url: str,
    timeout: float,
    token: str | None = None,
    use_ssl: bool = True,
) -> tuple[int | None, str]:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = urllib.request.Request(url, headers=headers)
    context = None
    if use_ssl and url.startswith("https://"):
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    try:
        with urllib.request.urlopen(request, context=context, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
            return response.status, body
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body
    except urllib.error.URLError as exc:
        return None, str(exc.reason)
    except TimeoutError:
        return None, f"Request timed out after {timeout}s"
    except OSError as exc:
        return None, str(exc)


def fetch_via_docker(timeout: float) -> tuple[int | None, str]:
    if not shutil.which("docker"):
        return None, "docker not found"

    try:
        result = subprocess.run(
            [
                "docker",
                "exec",
                "frigate",
                "curl",
                "-sS",
                "--max-time",
                str(max(1, int(timeout))),
                INTERNAL_STATS_URL,
            ],
            capture_output=True,
            text=True,
            timeout=timeout + 2,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, f"docker exec timed out after {timeout}s"
    except OSError as exc:
        return None, str(exc)

    body = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0:
        return None, body.strip() or f"docker exec curl failed with exit code {result.returncode}"
    return 200, result.stdout


def fetch_stats(
    url: str,
    timeout: float,
    token: str | None,
    allow_docker_fallback: bool,
) -> tuple[int | None, str, str]:
    status_code, raw_body = fetch_url(url, timeout, token=token, use_ssl=True)
    if (
        allow_docker_fallback
        and status_code == 401
        and not token
        and url.rstrip("/").endswith("/api/stats")
    ):
        docker_status, docker_body = fetch_via_docker(timeout)
        if docker_status == 200 and docker_body.strip():
            note = (
                "Note: https://127.0.0.1:8971/api/stats requires auth. "
                "Used internal docker /api/stats. Set FRIGATE_API_TOKEN for direct HTTPS checks."
            )
            return docker_status, docker_body, note
    return status_code, raw_body, ""


def format_detectors(detectors: dict) -> str:
    if not detectors:
        return "none"
    parts: list[str] = []
    for name, info in detectors.items():
        if not isinstance(info, dict):
            parts.append(f"{name}: {info}")
            continue
        speed = info.get("inference_speed")
        pid = info.get("pid")
        detail = []
        if speed is not None:
            detail.append(f"inference {speed} ms")
        if pid is not None:
            detail.append(f"pid {pid}")
        parts.append(f"{name} ({', '.join(detail) if detail else 'ok'})")
    return "; ".join(parts)


def print_failure(url: str, status_code: int | None, raw_body: str) -> None:
    print(f"Frigate health check FAILED: could not read /api/stats from {url}")
    if status_code is not None:
        print(f"HTTP status: {status_code}")
    print("Raw response:")
    print(raw_body if raw_body else "(empty response)")


def main() -> int:
    args = parse_args()
    token = args.token or os.environ.get("FRIGATE_API_TOKEN") or load_dotenv_token()
    status_code, raw_body, note = fetch_stats(
        args.url,
        args.timeout,
        token or None,
        allow_docker_fallback=not args.no_docker_fallback,
    )

    if status_code is None or status_code >= 400 or not raw_body.strip():
        print_failure(args.url, status_code, raw_body)
        return 1

    try:
        stats = json.loads(raw_body)
    except json.JSONDecodeError:
        print_failure(args.url, status_code, raw_body)
        return 1

    cameras = stats.get("cameras") or {}
    camera_stats = cameras.get(args.camera)
    service = stats.get("service") or {}
    detectors = stats.get("detectors") or {}

    print(f"Frigate health check OK ({args.url})")
    if note:
        print(note)
    print(f"HTTP status: {status_code}")

    if not isinstance(camera_stats, dict):
        print(f"Camera '{args.camera}' not found in stats.cameras")
        print(f"Available cameras: {', '.join(sorted(cameras)) if cameras else 'none'}")
        return 1

    camera_fps = camera_stats.get("camera_fps")
    detection_fps = camera_stats.get("detection_fps")
    print(f"cameras.{args.camera}.camera_fps: {camera_fps}")
    print(f"cameras.{args.camera}.detection_fps: {detection_fps}")
    print(f"cameras.{args.camera}.detection_enabled: {camera_stats.get('detection_enabled')}")

    uptime = service.get("uptime")
    print(f"service.uptime: {uptime}")
    if service.get("version"):
        print(f"service.version: {service.get('version')}")

    print(f"detectors: {format_detectors(detectors if isinstance(detectors, dict) else {})}")

    if (camera_fps or 0) <= 0:
        print(f"WARNING: {args.camera} camera_fps is zero — live feed may be down.")
        return 1
    if not camera_stats.get("detection_enabled"):
        print(f"WARNING: {args.camera} detection is disabled.")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
