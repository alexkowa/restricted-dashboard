"""Daily weather is a bounded, non-blocking opt-in projection for children."""

import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import test_http
from homeassistant.components.weather import WeatherEntityFeature
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import SupportsResponse
from homeassistant.util import dt as dt_util

from custom_components.restricted_dashboard import forecast

dashboard_server = test_http.dashboard_server
tls_context = test_http.tls_context
_ENTITY = "weather.secret_location"
_ATTRS = {
    "supported_features": WeatherEntityFeature.FORECAST_DAILY,
    "temperature_unit": "°C",
}


async def _configure(server, handler):
    server.hass.services.async_register(
        "weather", "get_forecasts", handler, supports_response=SupportsResponse.ONLY
    )
    server.hass.states.async_set(_ENTITY, "sunny", _ATTRS)
    snapshot = await server.editor_snapshot()
    room = snapshot["dashboards"]["room"]
    room["kids"] = {"weather": _ENTITY}
    assert (await server.edit(snapshot, "update", "room", room)).status == 200
    assert (await server.get("room")).status == 401
    assert "kids" not in await (await server.get("guest")).json()
    assert (await server.pair("room")).status == 200


def test_forecast_allowlist_and_local_dates(monkeypatch):
    monkeypatch.setattr(dt_util, "DEFAULT_TIME_ZONE", ZoneInfo("Europe/Vienna"))
    day = datetime(2026, 12, 12, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    monkeypatch.setattr(dt_util, "now", lambda: day)
    tomorrow = day + timedelta(days=1)
    rows = [
        {"datetime": "2026-12-11", "condition": "sunny"},
        {"datetime": "2026-12-12", "condition": ["not a code"]},
        {"datetime": "2026-12-12", "condition": "private text"},
        {"datetime": "bad date", "condition": "cloudy"},
        {"datetime": "2026-12-14", "condition": "fog"},
        {"datetime": tomorrow.isoformat(), "condition": "rainy", "temperature": True},
        {
            "datetime": day.astimezone(UTC).isoformat(),
            "condition": "windy",
            "temperature": float("inf"),
        },
        {"datetime": "2026-12-12", "condition": "sunny"},
    ]
    assert forecast._project({_ENTITY: {"forecast": rows}}, _ENTITY, "sensitive") == [
        {"date": "2026-12-12", "condition": "windy", "high": None, "unit": ""},
        {"date": "2026-12-13", "condition": "rainy", "high": None, "unit": ""},
    ]


async def test_weather_scope_cache_and_pending_requests(dashboard_server, monkeypatch):
    server = dashboard_server
    started, release = asyncio.Event(), asyncio.Event()
    calls = []
    today = dt_util.now().date().isoformat()
    clock = test_http.Clock()
    monkeypatch.setattr(forecast, "monotonic", clock)

    async def predict(call):
        calls.append(dict(call.data))
        started.set()
        await release.wait()
        return {
            _ENTITY: {
                "forecast": [
                    {
                        "datetime": today,
                        "condition": "rainy",
                        "temperature": 11.12,
                        "description": "private",
                    }
                ],
                "entity_id": _ENTITY,
            },
            "weather.other": {"forecast": [{"datetime": today, "condition": "cloudy"}]},
        }

    await _configure(server, predict)
    assert not calls
    async with asyncio.timeout(2):
        initial = await (await server.get("room")).json()
        await started.wait()
        assert "forecast" not in initial["kids"]
        assert "forecast" not in (await (await server.get("room")).json())["kids"]
    assert calls == [{"type": "daily", "entity_id": _ENTITY}]
    release.set()
    async with asyncio.timeout(2):
        while (
            "forecast"
            not in (result := await (await server.get("room")).json())["kids"]
        ):
            await asyncio.sleep(0)
    assert result["kids"]["forecast"] == [
        {"date": today, "condition": "rainy", "high": 11.1, "unit": "°C"},
    ]
    assert _ENTITY not in str(result) and "private" not in str(result)
    assert len(calls) == 1
    clock.now += forecast._REFRESH + 1
    started.clear()
    await server.get("room")
    await asyncio.wait_for(started.wait(), 2)
    assert len(calls) == 2
    server.hass.states.async_set(_ENTITY, "unavailable", _ATTRS)
    assert "forecast" not in (await (await server.get("room")).json())["kids"]


async def test_failure_backoff_and_shutdown(dashboard_server, monkeypatch):
    server = dashboard_server
    clock = test_http.Clock()
    monkeypatch.setattr(forecast, "monotonic", clock)
    called, cancelled = asyncio.Event(), asyncio.Event()
    calls = 0

    async def predict(_call):
        nonlocal calls
        calls += 1
        called.set()
        if calls == 1:
            raise TimeoutError
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    await _configure(server, predict)
    await server.get("room")
    await asyncio.wait_for(called.wait(), 2)
    assert "forecast" not in (await (await server.get("room")).json())["kids"]
    assert calls == 1
    clock.now += forecast._RETRY + 1
    called.clear()
    await server.get("room")
    await asyncio.wait_for(called.wait(), 2)
    server.hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await asyncio.wait_for(cancelled.wait(), 2)
