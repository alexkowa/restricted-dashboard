"""Tablet options must not grant permissions or expose Home Assistant entities."""

import json

import probatio as validation
import pytest
from homeassistant.core import HomeAssistant

from custom_components.restricted_dashboard.config import parse_config
from custom_components.restricted_dashboard.editor import _choices, _serialize
from custom_components.restricted_dashboard.permissions import state_snapshot

_PIN = {
    "player": "radio",
    "source": "favorites",
    "key": "story",
    "kind": "story",
    "art": "fox",
}
_OPTIONS = {
    "weather": "weather.home",
    "temperature": "sensor.room",
    "calendar": "calendar.school",
    "theme": "wald",
    "avatar": "whale",
    "bedtime": "20:30",
    "checklist": ["Book", "Bag"],
    "family_note": "Bring a coat",
    "labels": {"radio": "Room"},
    "routines": {"bed": {"art": "bed", "description": "Turns off the lamps"}},
    "pins": [_PIN],
    "order": ["lights", "players", "covers", "scripts"],
    "sleep_timer": True,
    "tidy_timer": True,
}


def _load(**raw):
    return parse_config(
        {
            "allowed_networks": ["192.0.2.0/24"],
            "allowed_origins": ["https://example.test"],
            "dashboards": {
                "room": {
                    "title": "Test",
                    "players": {
                        "radio": {
                            "entity_id": "media_player.room",
                            "actions": ["play_favorite", "pause"],
                            "favorites": {
                                "story": {
                                    "media_content_id": "FV:2/31",
                                    "title": "Story",
                                }
                            },
                        }
                    },
                    "scripts": {"bed": "script.sleep"},
                    **raw,
                }
            },
        }
    ).dashboards["room"]


def test_roundtrip():
    assert "kids" not in _serialize(_load())
    assert _load(kids={}).kids.sleep_timer is False
    data = _load(kids=_OPTIONS)
    assert _serialize(data)["kids"] == _OPTIONS
    assert _load(**json.loads(json.dumps(_serialize(data)))) == data


@pytest.mark.parametrize(
    "bad",
    [
        {"theme": "external"},
        {"avatar": "https://example.test"},
        {"tidy_timer": 1},
        {"sleep_timer": "yes"},
        {"bedtime": "24:00"},
        {"bedtime": "19:60"},
        {"weather": "sensor.other"},
        {"temperature": "lock.front"},
        {"calendar": "camera.front"},
        {"checklist": ["a"] * 9},
        {"family_note": "a" * 121},
        {"order": ["players"] * 4},
        {"routines": {"radio": {"art": "bed"}}},
        {"labels": {"ghost": "Not here"}},
        {"pins": [_PIN, _PIN]},
        {"pins": [{**_PIN, "player": "ghost"}]},
        {"pins": [{**_PIN, "source": "spotify_presets"}]},
        {"pins": [{**_PIN, "key": "missing"}]},
        {"pins": [{**_PIN, "art": "https://example.test"}]},
        {"new_action": "run"},
    ],
)
def test_bad_options(bad):
    with pytest.raises(validation.Invalid):
        _load(kids=bad)


async def test_info_only_projection(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    room = _load(kids=_OPTIONS)
    hass.states.async_set("weather.home", "cloudy", {"forecast": "private"})
    hass.states.async_set(
        "sensor.room",
        "21.35",
        {"unit_of_measurement": "°C", "device_class": "temperature"},
    )
    hass.states.async_set("sensor.hidden", "50", {"device_class": "humidity"})
    hass.states.async_set(
        "calendar.school",
        "off",
        {
            "message": "Choir",
            "start_time": "2026-12-13 12:00:00",
            "description": "private",
            "location": "private",
        },
    )
    choices = _choices(hass)
    assert [item["id"] for item in choices["temperature"]] == ["sensor.room"]
    assert choices["calendar"][0]["id"] == "calendar.school"
    guest = state_snapshot(hass, room)["kids"]
    assert guest["weather"] == "cloudy"
    assert guest["temperature"] == {"value": 21.4, "unit": "°C"}
    assert guest["calendar"] == {"title": "Choir", "start": "2026-12-13T12:00:00"}
    for secret in ("private", "weather.home", "sensor.room", "calendar.school"):
        assert secret not in json.dumps(guest)
    hass.states.async_set(
        "sensor.room",
        "inf",
        {"unit_of_measurement": "°C", "device_class": "temperature"},
    )
    hass.states.async_set(
        "calendar.school", "on", {"message": "private", "start_time": "secret"}
    )
    hass.states.async_set("weather.home", "private")
    guest = state_snapshot(hass, room)["kids"]
    assert guest["calendar"] is guest["temperature"] is guest["weather"] is None
