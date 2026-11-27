"""Core API and transition tests for the HeatSetu prototype."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import app as server


DEVICE_HEADERS = {"X-API-Key": "test-device-key"}
ADMIN_HEADERS = {"X-Admin-Token": "test-admin-token"}


def reading(risk: str = "green", **changes: object) -> dict[str, object]:
    body: dict[str, object] = {
        "device_id": "node1",
        "temp_c": 30.0,
        "humidity": 45.0,
        "wbgt_est": 26.8,
        "risk": risk,
        "demo_mode": False,
        "uptime_s": 123,
        "rssi": -60,
    }
    body.update(changes)
    return body


@pytest.fixture
def client(tmp_path: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(server, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(server, "API_KEY", "test-device-key")
    monkeypatch.setattr(server, "ADMIN_TOKEN", "test-admin-token")
    monkeypatch.setattr(server, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(server, "TELEGRAM_CHAT_ID", "")
    server._telegram_last_sent.clear()
    with TestClient(server.app) as test_client:
        yield test_client


def test_reading_auth_validation_storage_and_status(client: TestClient) -> None:
    assert client.post("/api/readings", json=reading()).status_code == 401

    invalid = reading(temp_c=None)
    response = client.post("/api/readings", headers=DEVICE_HEADERS, json=invalid)
    assert response.status_code == 422
    assert "may be null only" in response.text

    # Finite numeric telemetry beyond physical guardrails is clamped, rather
    # than allowing one bad sensor frame to distort the chart indefinitely.
    response = client.post(
        "/api/readings",
        headers=DEVICE_HEADERS,
        json=reading(temp_c=999, humidity=-8, wbgt_est=120, rssi=-999),
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}

    stored = client.get("/api/readings", params={"device_id": "node1", "limit": 10})
    assert stored.status_code == 200
    latest = stored.json()["readings"][-1]
    assert latest["temp_c"] == 100.0
    assert latest["humidity"] == 0.0
    assert latest["wbgt_est"] == 100.0
    assert latest["rssi"] == -150
    assert latest["received_at"].endswith("Z")

    status = client.get("/api/status").json()["devices"][0]
    assert status["device_id"] == "node1"
    assert status["online"] is True
    assert status["current_risk"] == "green"


def test_all_three_device_endpoints_and_admin_history(client: TestClient) -> None:
    create = client.post(
        "/api/commands",
        headers=ADMIN_HEADERS,
        json={"device_id": "node1", "type": "test_alert", "level": "red"},
    )
    assert create.status_code == 200
    command_id = create.json()["id"]

    assert (
        client.get("/api/commands", params={"device_id": "node1"}).status_code == 401
    )
    pending = client.get(
        "/api/commands", headers=DEVICE_HEADERS, params={"device_id": "node1"}
    )
    assert pending.status_code == 200
    assert pending.json() == {
        "commands": [
            {
                "id": command_id,
                "type": "test_alert",
                "level": "red",
            }
        ]
    }

    ack = client.post(f"/api/commands/{command_id}/ack", headers=DEVICE_HEADERS)
    assert ack.status_code == 200
    assert ack.json() == {"ok": True}
    assert client.post(f"/api/commands/{command_id}/ack", headers=DEVICE_HEADERS).status_code == 200

    pending = client.get(
        "/api/commands", headers=DEVICE_HEADERS, params={"device_id": "node1"}
    ).json()
    assert pending == {"commands": []}

    history = client.get("/api/commands/history", headers=ADMIN_HEADERS)
    assert history.status_code == 200
    assert history.json()["commands"][0]["status"] == "acked"
    assert history.json()["commands"][0]["acked_at"] is not None


def test_command_payload_validation(client: TestClient) -> None:
    bad_order = client.post(
        "/api/commands",
        headers=ADMIN_HEADERS,
        json={
            "device_id": "node1",
            "type": "set_thresholds",
            "amber": 31,
            "red": 30,
            "extreme": 33,
        },
    )
    assert bad_order.status_code == 422
    assert "amber &lt; red &lt; extreme" in bad_order.text or "amber < red < extreme" in bad_order.text

    extra_field = client.post(
        "/api/commands",
        headers=ADMIN_HEADERS,
        json={"device_id": "node1", "type": "mute", "minutes": 10, "level": "red"},
    )
    assert extra_field.status_code == 422


def test_alert_transitions_and_sensor_error(client: TestClient) -> None:
    sequence = [
        reading("green", wbgt_est=26.8),
        reading("amber", wbgt_est=29.0),
        reading("red", wbgt_est=31.5),
        reading("extreme", wbgt_est=34.0),
        reading("red", wbgt_est=31.5),
        reading("error", temp_c=None, humidity=None, wbgt_est=None),
        reading("green", wbgt_est=26.5),
    ]
    for body in sequence:
        response = client.post("/api/readings", headers=DEVICE_HEADERS, json=body)
        assert response.status_code == 200

    alerts = list(reversed(client.get("/api/alerts", params={"limit": 20}).json()["alerts"]))
    assert [(item["event"], item["level"]) for item in alerts] == [
        ("alert", "amber"),
        ("alert", "red"),
        ("alert", "extreme"),
        ("cleared", "red"),
        ("sensor_error", "error"),
        ("cleared", "green"),
    ]


def test_offline_is_logged_once_and_back_online_is_logged(client: TestClient) -> None:
    assert client.post("/api/readings", headers=DEVICE_HEADERS, json=reading()).status_code == 200
    old = time.time() - 35
    with server.db_connect() as db:
        db.execute("UPDATE devices SET last_seen = ? WHERE device_id = 'node1'", (old,))
        db.execute("UPDATE readings SET received_at = ? WHERE device_id = 'node1'", (old,))

    server.mark_stale_devices_offline()
    server.mark_stale_devices_offline()
    status = client.get("/api/status").json()["devices"][0]
    assert status["online"] is False

    events = client.get("/api/alerts").json()["alerts"]
    assert [event["event"] for event in events].count("offline") == 1

    assert client.post("/api/readings", headers=DEVICE_HEADERS, json=reading()).status_code == 200
    events = client.get("/api/alerts").json()["alerts"]
    assert events[0]["event"] == "back_online"
    assert client.get("/api/status").json()["devices"][0]["online"] is True


def test_exact_esp32_error_payload_and_all_command_shapes(client: TestClient) -> None:
    """Guard the JSON contract consumed by HeatSetu/net.cpp."""
    error_body = reading(
        "error", temp_c=None, humidity=None, wbgt_est=None,
        uptime_s=0, rssi=-90,
    )
    assert client.post("/api/readings", headers=DEVICE_HEADERS, json=error_body).json() == {"ok": True}

    command_bodies = [
        {"device_id": "node1", "type": "test_alert", "level": "extreme"},
        {"device_id": "node1", "type": "set_thresholds", "amber": 28, "red": 31, "extreme": 33},
        {"device_id": "node1", "type": "mute", "minutes": 10},
    ]
    ids = []
    for body in command_bodies:
        response = client.post("/api/commands", headers=ADMIN_HEADERS, json=body)
        assert response.status_code == 200
        ids.append(response.json()["id"])

    pending = client.get(
        "/api/commands", headers=DEVICE_HEADERS, params={"device_id": "node1"},
    ).json()["commands"]
    assert [item["id"] for item in pending] == ids  # oldest first
    assert pending[0]["level"] == "extreme"
    assert (pending[1]["amber"], pending[1]["red"], pending[1]["extreme"]) == (28.0, 31.0, 33.0)
    assert pending[2]["minutes"] == 10
