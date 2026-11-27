#!/usr/bin/env python3
"""Small HeatSetu fake device for dashboard and Telegram demonstrations."""

from __future__ import annotations

import argparse
import itertools
import random
import sys
import time
from typing import Any

import httpx


LEVELS: dict[str, tuple[float, float, float]] = {
    "green": (30.0, 45.0, 26.8),
    "amber": (34.0, 48.0, 29.2),
    "red": (37.0, 52.0, 31.8),
    "extreme": (42.0, 55.0, 34.5),
}

# Four samples per step, then a gradual recovery. At the default interval this
# gives enough time to see every dashboard colour without a long wait.
CYCLE = [
    "green", "green", "green", "green",
    "amber", "amber", "amber", "amber",
    "red", "red", "red", "red",
    "extreme", "extreme", "extreme", "extreme",
    "red", "red", "amber", "amber", "green", "green",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Simulate a HeatSetu ESP32 device")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="server base URL")
    parser.add_argument("--key", required=True, help="device API key")
    parser.add_argument("--device-id", default="node1")
    parser.add_argument("--interval", type=float, default=3.0, help="seconds between readings")
    return parser.parse_args()


def poll_and_ack_commands(
    client: httpx.Client,
    base_url: str,
    headers: dict[str, str],
    device_id: str,
) -> tuple[str, float] | None:
    """Acknowledge commands and return a temporary test-alert override."""

    response = client.get(
        f"{base_url}/api/commands",
        params={"device_id": device_id},
        headers=headers,
    )
    response.raise_for_status()
    override: tuple[str, float] | None = None
    for command in response.json().get("commands", []):
        print(f"command {command['id']}: {command['type']} {command}")
        if command["type"] == "test_alert" and command.get("level") in LEVELS:
            override = (command["level"], time.monotonic() + 30.0)
        response = client.post(
            f"{base_url}/api/commands/{command['id']}/ack",
            headers=headers,
        )
        response.raise_for_status()
    return override


def main() -> int:
    args = parse_args()
    if args.interval < 0.5:
        print("--interval must be at least 0.5 seconds", file=sys.stderr)
        return 2

    base_url = args.url.rstrip("/")
    headers = {"X-API-Key": args.key}
    started = time.monotonic()
    override: tuple[str, float] | None = None
    sequence = itertools.cycle(CYCLE)

    print(f"Simulating {args.device_id} -> {base_url} (Ctrl+C to stop)")
    try:
        with httpx.Client(timeout=4.0) as client:
            while True:
                cycle_level = next(sequence)
                if override and time.monotonic() < override[1]:
                    level = override[0]
                else:
                    override = None
                    level = cycle_level

                temp, humidity, wbgt = LEVELS[level]
                body: dict[str, Any] = {
                    "device_id": args.device_id,
                    "temp_c": round(temp + random.uniform(-0.25, 0.25), 1),
                    "humidity": round(humidity + random.uniform(-0.8, 0.8), 1),
                    "wbgt_est": round(wbgt + random.uniform(-0.15, 0.15), 1),
                    "risk": level,
                    "demo_mode": True,
                    "uptime_s": int(time.monotonic() - started),
                    "rssi": random.randint(-68, -54),
                }
                try:
                    response = client.post(
                        f"{base_url}/api/readings", json=body, headers=headers
                    )
                    response.raise_for_status()
                    print(
                        f"{time.strftime('%H:%M:%S')} {level:7s} "
                        f"T={body['temp_c']:.1f}C WBGT={body['wbgt_est']:.1f} -> {response.status_code}"
                    )
                    command_override = poll_and_ack_commands(
                        client, base_url, headers, args.device_id
                    )
                    if command_override:
                        override = command_override
                except (httpx.HTTPError, ValueError) as exc:
                    print(f"server unavailable: {exc}", file=sys.stderr)
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nSimulator stopped")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
