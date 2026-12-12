"""Small daily forecast cache for the optional weather tile."""

import asyncio
from datetime import datetime
from time import monotonic
from typing import Any

from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .kids import _WEATHER

_REFRESH = 30 * 60
_RETRY = 5 * 60


def _project(response: object, entity_id: str, unit: str) -> list[dict[str, Any]]:
    """Extract the first two upcoming local dates without sharing provider data."""
    weather = response.get(entity_id) if isinstance(response, dict) else None
    rows = weather.get("forecast") if isinstance(weather, dict) else None
    if not isinstance(rows, list):
        return []
    today = dt_util.now().date()
    days = {}
    for row in rows[:16]:
        if not isinstance(row, dict):
            continue
        condition = row.get("condition")
        stamp = row.get("datetime")
        if (
            not isinstance(condition, str)
            or condition not in _WEATHER
            or not isinstance(stamp, str)
        ):
            continue
        try:
            day = dt_util.as_local(datetime.fromisoformat(stamp)).date()
        except ValueError, OverflowError:
            continue
        if day < today or day in days:
            continue
        value = row.get("temperature")
        high = (
            round(value, 1)
            if type(value) in (float, int) and -200 <= value <= 200
            else None
        )
        days[day] = {
            "date": day.isoformat(),
            "condition": condition,
            "high": high,
            "unit": unit if unit in ("°C", "°F") else "",
        }
    return [days[day] for day in sorted(days)[:2]]


class DailyForecasts:
    """Coalesce requests per weather entity and never wait in the polling route."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._pending: dict[str, asyncio.Task] = {}

    def close(self) -> None:
        """Cancel ongoing service calls on unload or shutdown."""
        for task in self._pending.values():
            task.cancel()
        self._pending.clear()
        self._cache.clear()

    def snapshot(self, entity_id: str) -> list[dict[str, Any]]:
        """Read a cached result and request a refresh if needed."""
        state = self.hass.states.get(entity_id)
        if not state or state.state not in _WEATHER:
            return []
        features = state.attributes.get("supported_features", 0)
        if (
            not isinstance(features, int)
            or isinstance(features, bool)
            or features < 0
            or not features & WeatherEntityFeature.FORECAST_DAILY
            or not self.hass.services.has_service("weather", "get_forecasts")
        ):
            return []

        expires, days = self._cache.get(entity_id, (0, []))
        if monotonic() >= expires and entity_id not in self._pending:
            self._pending[entity_id] = self.hass.async_create_background_task(
                self._refresh(entity_id, state.attributes.get("temperature_unit", "")),
                "Restricted Dashboard daily forecast",
                eager_start=False,
            )
        today = dt_util.now().date().isoformat()
        return [day for day in days if day["date"] >= today]

    async def _refresh(self, entity_id: str, unit: str) -> None:
        try:
            async with asyncio.timeout(6):
                response = await self.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"type": "daily"},
                    target={"entity_id": entity_id},
                    blocking=True,
                    return_response=True,
                )
            days = _project(response, entity_id, unit)
        except Exception:  # noqa: BLE001 - custom providers can fail independently
            days = []
        finally:
            active = self._pending.pop(entity_id, None)
        if active:
            now = monotonic()
            self._cache = {
                key: item for key, item in self._cache.items() if item[0] > now
            }
            self._cache[entity_id] = (now + (_REFRESH if days else _RETRY), days)
