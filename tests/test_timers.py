"""Check scoped sleep timers through the real guest HTTP routes."""

from time import time
from unittest.mock import AsyncMock, Mock

import pytest
import test_http
from homeassistant.components.media_player.const import MediaPlayerEntityFeature
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.restricted_dashboard import actions, timers
from custom_components.restricted_dashboard.const import SESSION_LIFETIME

dashboard_server = test_http.dashboard_server
tls_context = test_http.tls_context

_ENTITY = "media_player.bedside"
_START = {"target": "speaker", "minutes": 15}
_STOP = {"target": "speaker", "minutes": 0}


async def _configure(server, room="room", *, enabled=True, pause=True):
    snapshot = await server.editor_snapshot()
    config = snapshot["dashboards"][room]
    config["players"]["speaker"] = {
        "entity_id": _ENTITY,
        "actions": ["pause" if pause else "play"],
    }
    config["kids"] = {"sleep_timer": enabled}
    response = await server.edit(snapshot, "update", room, config)
    assert response.status == 200
    if room != "guest":
        assert (await server.pair(room)).status == 200
    return await server.csrf(room)


@pytest.fixture
def scheduled(dashboard_server, monkeypatch):
    hass = dashboard_server.hass
    er.async_get(hass).async_get_or_create(
        "media_player", "sonos", "bedside", suggested_object_id="bedside"
    )
    hass.states.async_set(
        _ENTITY,
        "playing",
        {
            "supported_features": MediaPlayerEntityFeature.PAUSE,
            "group_members": [_ENTITY],
        },
    )
    monkeypatch.setattr(actions, "_async_confirm_solo", AsyncMock(return_value=True))

    @callback
    def pause(call):
        dashboard_server.service_calls.append(dict(call.data))

    hass.services.async_register("media_player", "media_pause", pause)
    jobs = []

    def schedule(core, seconds, fn):
        assert core is hass
        cancel = Mock()
        jobs.append((seconds, fn, cancel))
        return cancel

    monkeypatch.setattr(timers, "async_call_later", schedule)
    return jobs


async def test_guest_timer_boundary_and_expiration(dashboard_server, scheduled):
    server = dashboard_server
    assert (await server.post("room", "timer", _START)).status == 401
    csrf = await _configure(server)
    assert (await server.post("room", "timer", _START)).status == 403
    for minutes in (None, 5, "15", 15.0, False, -1):
        response = await server.post(
            "room", "timer", {**_START, "minutes": minutes}, csrf=csrf
        )
        assert response.status == 400
    for extra, code in (({"action": "play"}, 400), ({"target": "lamp"}, 403)):
        response = await server.post("room", "timer", {**_START, **extra}, csrf=csrf)
        assert response.status == code
    assert not scheduled
    response = await server.post("room", "timer", _START, csrf=csrf)
    timer = (await response.json())["sleep_timer"]
    assert timer.keys() == {"target", "ends_at"}
    assert timer["target"] == "speaker"
    assert timer["ends_at"] == pytest.approx(time() + 900, abs=2, rel=0)
    assert (await (await server.get("room")).json())["sleep_timer"] == timer
    assert "sleep_timer" not in await (await server.get("guest")).json()
    assert len(scheduled) == 1 and scheduled[0][0] == 900
    assert not server.service_calls
    await scheduled[0][1](dt_util.utcnow())
    assert server.service_calls == [{"entity_id": _ENTITY}]
    assert "sleep_timer" not in await (await server.get("room")).json()


async def test_disabled_timer_and_missing_pause(dashboard_server, scheduled):
    for flags in ({"enabled": False}, {"pause": False}):
        csrf = await _configure(dashboard_server, **flags)
        assert (
            await dashboard_server.post("room", "timer", _START, csrf=csrf)
        ).status == 403
    assert not scheduled


async def test_local_replacement_and_offline_cancellation(dashboard_server, scheduled):
    server = dashboard_server
    csrf = await _configure(server, "guest")
    for minutes in (15, 30, 45, 60):
        response = await server.post(
            "guest", "timer", {**_START, "minutes": minutes}, csrf=csrf
        )
        assert response.status == 200
        assert scheduled[-1][0] == minutes * 60
    await scheduled[0][1](dt_util.utcnow())
    server.hass.states.async_set(_ENTITY, "unavailable")
    assert (await server.post("guest", "timer", _STOP, csrf=csrf)).status == 200
    for _, expire, cancel in scheduled:
        cancel.assert_called_once()
        await expire(dt_util.utcnow())
    assert not server.service_calls


@pytest.mark.parametrize(
    "reason", ["logout", "expired", "revoke", "changed", "group", "routing", "replaced"]
)
async def test_invalidated_timer_never_pauses(dashboard_server, scheduled, reason):
    server = dashboard_server
    csrf = await _configure(server)
    assert (await server.post("room", "timer", _START, csrf=csrf)).status == 200
    if reason == "logout":
        assert (await server.post("room", "logout", csrf=csrf)).status == 200
    elif reason == "expired":
        server.clock.now += SESSION_LIFETIME
    elif reason == "revoke":
        response = await server.post(
            "room", "admin/revoke", Authorization=f"Bearer {server.admin_token}"
        )
        assert response.status == 200
    elif reason == "changed":
        await _configure(server, enabled=False)
    elif reason == "group":
        server.hass.states.async_set(
            _ENTITY,
            "playing",
            {
                "supported_features": MediaPlayerEntityFeature.PAUSE,
                "group_members": [_ENTITY, "media_player.other"],
            },
        )
    elif reason == "routing":
        actions._async_confirm_solo.return_value = False
    elif reason == "replaced":
        registry = er.async_get(server.hass)
        registry.async_remove(_ENTITY)
        registry.async_get_or_create(
            "media_player", "sonos", "other", suggested_object_id="bedside"
        )
    await scheduled[0][1](dt_util.utcnow())
    assert not server.service_calls


async def test_expiry_rechecks_after_topology_await(dashboard_server, scheduled):
    server = dashboard_server
    csrf = await _configure(server)
    assert (await server.post("room", "timer", _START, csrf=csrf)).status == 200

    async def cancel_during_check(*_):
        assert (await server.post("room", "timer", _STOP, csrf=csrf)).status == 200
        return True

    actions._async_confirm_solo.side_effect = cancel_during_check
    await scheduled[0][1](dt_util.utcnow())
    assert not server.service_calls


async def test_core_stop_cancels_pending_timers(dashboard_server, scheduled):
    server = dashboard_server
    csrf = await _configure(server)
    assert (await server.post("room", "timer", _START, csrf=csrf)).status == 200
    server.hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await server.hass.async_block_till_done()
    scheduled[0][2].assert_called_once()
    await scheduled[0][1](dt_util.utcnow())
    assert not server.service_calls
