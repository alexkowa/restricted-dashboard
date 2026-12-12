"""Opt-in tablet presentation and narrow projections for informational sensors."""

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

import probatio as validation
from homeassistant.core import HomeAssistant, State

from .config import Player, _entity_id, _validate_alias

if TYPE_CHECKING:
    from .spotify import Spotify

_GROUPS = ("players", "lights", "covers", "scripts")
_WEATHER = frozenset(
    [
        "clear-night",
        "cloudy",
        "exceptional",
        "fog",
        "hail",
        "lightning",
        "lightning-rainy",
        "partlycloudy",
        "pouring",
        "rainy",
        "snowy",
        "snowy-rainy",
        "sunny",
        "windy",
        "windy-variant",
    ]
)


@dataclass(frozen=True, slots=True)
class Kids:
    """Display preferences only. Pins and routines never grant new permissions."""

    theme: str = "orbit"
    avatar: str = "planet"
    sleep_timer: bool = False
    tidy_timer: bool = False
    bedtime: str = ""
    checklist: list[str] = field(default_factory=list)
    family_note: str = ""
    weather: str = ""
    calendar: str = ""
    temperature: str = ""
    pins: list[dict[str, str]] = field(default_factory=list)
    routines: dict[str, dict[str, str]] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    order: list[str] = field(default_factory=lambda: list(_GROUPS))


def _text(value: object, size: int = 40) -> str:
    if (
        not isinstance(value, str)
        or not value.isprintable()
        or not value.strip()
        or len(value) > size
    ):
        raise validation.Invalid("expected a short plain-text label")
    return value.strip()


def _bedtime(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:[01]\d|2[0-3]):[0-5]\d|", value, re.ASCII
    ):
        raise validation.Invalid("expected a bedtime in HH:MM format")
    return value


_SCHEMA = validation.Schema(
    {
        validation.Optional("theme"): validation.In(("orbit", "wald", "beere")),
        validation.Optional("avatar"): validation.In(
            ("planet", "fox", "whale", "moon")
        ),
        validation.Optional("sleep_timer"): bool,
        validation.Optional("tidy_timer"): bool,
        validation.Optional("bedtime"): _bedtime,
        validation.Optional("checklist"): [_text],
        validation.Optional("calendar"): validation.Any(
            "", lambda v: _entity_id(v, "calendar")
        ),
        validation.Optional("weather"): validation.Any(
            "", lambda v: _entity_id(v, "weather")
        ),
        validation.Optional("temperature"): validation.Any(
            "", lambda v: _entity_id(v, "sensor")
        ),
        validation.Optional("family_note"): validation.Any("", lambda v: _text(v, 120)),
        validation.Optional("labels"): {_validate_alias: _text},
        validation.Optional("order"): [validation.In(_GROUPS)],
        validation.Optional("routines"): {
            _validate_alias: {
                validation.Required("art"): validation.In(("book", "bed", "box")),
                validation.Optional("description", default=""): validation.Any(
                    "", lambda v: _text(v, 120)
                ),
            }
        },
        validation.Optional("pins"): [
            {
                validation.Required("player"): _validate_alias,
                validation.Required("source"): validation.In(
                    ("favorites", "spotify_presets")
                ),
                validation.Required("key"): _validate_alias,
                validation.Required("art"): validation.In(
                    ("fox", "disco", "whale", "moon", "space", "mountains")
                ),
                validation.Optional("kind", default="music"): validation.In(
                    ("music", "story")
                ),
            }
        ],
    }
)


def parse_kids(
    raw: dict,
    aliases: set[str],
    scripts: dict,
    players: dict[str, Player],
    spotify: Spotify | None,
) -> Kids:
    """Reject dangling references, duplicate positions and unapproved media."""
    kids = Kids(**_SCHEMA(raw))
    if len(kids.order) != len(_GROUPS) or set(kids.order) != set(_GROUPS):
        raise validation.Invalid("order must list each group exactly once")
    if len(kids.checklist) > 8 or len(kids.pins) > 24:
        raise validation.Invalid("choose up to eight tasks and twenty-four pins")
    if kids.routines.keys() - scripts.keys() or kids.labels.keys() - aliases:
        raise validation.Invalid("choose an existing script or target")
    seen = set()
    for pin in kids.pins:
        player, source, key = pin["player"], pin["source"], pin["key"]
        if source == "favorites":
            approved = player in players and key in players[player].favorites
        else:
            approved = spotify and player == spotify.player and key in spotify.presets
        if not approved or (player, source, key) in seen:
            raise validation.Invalid("each pin must reference a distinct approved item")
        seen.add((player, source, key))
    return kids


def is_temperature(state: State) -> bool:
    """Accept only sensors declaring a temperature with an explicit unit."""
    return (
        state.domain == "sensor"
        and state.attributes.get("device_class") == "temperature"
        and state.attributes.get("unit_of_measurement") in ("°C", "°F", "K")
    )


def _calendar_event(state: State | None) -> dict[str, str] | None:
    """Share only a short event title and local start, excluding details and links."""
    if not state or state.state not in ("on", "off"):
        return None
    title = state.attributes.get("message")
    start = state.attributes.get("start_time")
    if not isinstance(title, str) or not title.strip() or not isinstance(start, str):
        return None
    try:
        local = datetime.fromisoformat(start)
    except ValueError:
        return None
    return {
        "title": " ".join(title.split())[:100],
        "start": local.date().isoformat()
        if state.attributes.get("all_day")
        else local.isoformat(timespec="seconds"),
    }


def kids_snapshot(hass: HomeAssistant, kids: Kids) -> dict:
    """Expose the current weather code and finite temperature, never raw entities."""
    weather = hass.states.get(kids.weather) if kids.weather else None
    sensor = hass.states.get(kids.temperature) if kids.temperature else None
    temperature = None
    if sensor and is_temperature(sensor):
        try:
            value = float(sensor.state)
        except ValueError:
            pass
        else:
            if math.isfinite(value):
                temperature = {
                    "value": round(value, 1),
                    "unit": sensor.attributes["unit_of_measurement"],
                }
    return {
        "theme": kids.theme,
        "avatar": kids.avatar,
        "sleep_timer": kids.sleep_timer,
        "tidy_timer": kids.tidy_timer,
        "bedtime": kids.bedtime,
        "checklist": kids.checklist,
        "family_note": kids.family_note,
        "calendar": _calendar_event(hass.states.get(kids.calendar))
        if kids.calendar
        else None,
        "pins": kids.pins,
        "routines": kids.routines,
        "labels": kids.labels,
        "order": kids.order,
        "weather": weather.state if weather and weather.state in _WEATHER else None,
        "temperature": temperature,
    }
