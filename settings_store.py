"""Load and persist application-wide calculation settings."""

from __future__ import annotations

import json
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, StrictInt


APPLICATION_SETTINGS_PATH = (
    Path(__file__).resolve().parent / "application_settings.json"
)
_SETTINGS_LOCK = threading.Lock()


class ApplicationSettings(BaseModel):
    """Validated settings used by the stock setup planner."""

    atr_period_days: StrictInt = Field(ge=1, le=500)
    atr_multiplier: float = Field(gt=0)
    risk_reward_ratio: float = Field(gt=0)
    investment_price_source: Literal["zerodha", "yfinance"] = "zerodha"


def _validate_finite_settings(settings: ApplicationSettings) -> None:
    for name in ("atr_multiplier", "risk_reward_ratio"):
        if not math.isfinite(getattr(settings, name)):
            raise ValueError(f"{name} must be a finite positive number.")


def load_application_settings() -> ApplicationSettings:
    """Read settings from the application settings JSON file."""
    with APPLICATION_SETTINGS_PATH.open(encoding="utf-8") as settings_file:
        values = json.load(settings_file)
    if not isinstance(values, dict):
        raise ValueError("The application settings file must contain a JSON object.")
    expected_keys = set(ApplicationSettings.model_fields)
    required_keys = expected_keys - {"investment_price_source"}
    if not required_keys.issubset(values) or set(values) - expected_keys:
        raise ValueError(
            "The application settings file must contain exactly: "
            + ", ".join(sorted(expected_keys))
            + "."
        )
    settings = ApplicationSettings(**values)
    _validate_finite_settings(settings)
    return settings


def save_application_settings(settings: ApplicationSettings) -> None:
    """Atomically persist validated application settings."""
    _validate_finite_settings(settings)
    temporary_path: str | None = None
    with _SETTINGS_LOCK:
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=APPLICATION_SETTINGS_PATH.parent,
                prefix=".application_settings_",
                suffix=".tmp",
                delete=False,
            ) as settings_file:
                temporary_path = settings_file.name
                json.dump(settings.model_dump(), settings_file, indent=2)
                settings_file.write("\n")
            os.replace(temporary_path, APPLICATION_SETTINGS_PATH)
            temporary_path = None
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)
