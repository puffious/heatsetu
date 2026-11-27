"""Validated API payloads; field names mirror the ESP32 contract exactly."""
from __future__ import annotations

import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from .config import DEVICE_ID_PATTERN


class ReadingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(min_length=1, max_length=64, pattern=DEVICE_ID_PATTERN)
    temp_c: float | None
    humidity: float | None
    wbgt_est: float | None
    risk: Literal["green", "amber", "red", "extreme", "error"]
    demo_mode: StrictBool
    uptime_s: int
    rssi: int

    @field_validator("temp_c", "humidity", "wbgt_est", mode="before")
    @classmethod
    def validate_measurement(cls, value: Any, info: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{info.field_name} must be a number or null")
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError(f"{info.field_name} must be finite")
        bounds = {
            "temp_c": (-60.0, 100.0),
            "humidity": (0.0, 100.0),
            "wbgt_est": (-60.0, 100.0),
        }
        low, high = bounds[info.field_name]
        return max(low, min(high, numeric))

    @field_validator("uptime_s", mode="before")
    @classmethod
    def validate_uptime(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("uptime_s must be an integer")
        return max(0, min(4_294_967_295, value))

    @field_validator("rssi", mode="before")
    @classmethod
    def validate_rssi(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("rssi must be an integer")
        return max(-150, min(0, value))

    @model_validator(mode="after")
    def require_values_when_sensor_is_healthy(self) -> "ReadingIn":
        if self.risk != "error" and any(
            value is None for value in (self.temp_c, self.humidity, self.wbgt_est)
        ):
            raise ValueError("temp_c, humidity and wbgt_est may be null only when risk is 'error'")
        return self


class CommandIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(min_length=1, max_length=64, pattern=DEVICE_ID_PATTERN)
    type: Literal["test_alert", "set_thresholds", "mute"]
    level: Literal["green", "amber", "red", "extreme"] | None = None
    amber: float | None = None
    red: float | None = None
    extreme: float | None = None
    minutes: int | None = None

    @field_validator("amber", "red", "extreme", mode="before")
    @classmethod
    def validate_threshold_number(cls, value: Any, info: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{info.field_name} must be a number")
        value = float(value)
        if not math.isfinite(value) or not 10.0 <= value <= 60.0:
            raise ValueError(f"{info.field_name} must be between 10 and 60")
        return value

    @field_validator("minutes", mode="before")
    @classmethod
    def validate_minutes_number(cls, value: Any) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("minutes must be an integer")
        if not 1 <= value <= 1440:
            raise ValueError("minutes must be between 1 and 1440")
        return value

    @model_validator(mode="after")
    def validate_payload_for_type(self) -> "CommandIn":
        if self.type == "test_alert":
            if self.level is None:
                raise ValueError("test_alert requires level")
            if any(value is not None for value in (self.amber, self.red, self.extreme, self.minutes)):
                raise ValueError("test_alert accepts only device_id, type and level")
        elif self.type == "set_thresholds":
            if any(value is None for value in (self.amber, self.red, self.extreme)):
                raise ValueError("set_thresholds requires amber, red and extreme")
            assert self.amber is not None and self.red is not None and self.extreme is not None
            if not self.amber < self.red < self.extreme:
                raise ValueError("thresholds must satisfy amber < red < extreme")
            if self.level is not None or self.minutes is not None:
                raise ValueError("set_thresholds accepts only threshold values")
        elif self.type == "mute":
            if self.minutes is None:
                raise ValueError("mute requires minutes")
            if any(value is not None for value in (self.level, self.amber, self.red, self.extreme)):
                raise ValueError("mute accepts only device_id, type and minutes")
        return self

    def command_payload(self) -> dict[str, Any]:
        if self.type == "test_alert":
            return {"level": self.level}
        if self.type == "set_thresholds":
            return {"amber": self.amber, "red": self.red, "extreme": self.extreme}
        return {"minutes": self.minutes}
