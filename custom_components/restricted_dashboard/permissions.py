"""Calculate capabilities and expose an explicit state projection."""

from typing import Any

from homeassistant.components.light.const import (
    COLOR_MODES_BRIGHTNESS,
    LightEntityCapabilityAttribute,
    LightEntityStateAttribute,
)
from homeassistant.components.media_player.const import (
    ATTR_GROUP_MEMBERS,
    ATTR_MEDIA_ARTIST,
    ATTR_MEDIA_TITLE,
    ATTR_MEDIA_VOLUME_LEVEL,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.const import (
    ATTR_SUPPORTED_FEATURES,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from .config import Dashboard, Light, Player, Target

PLAYER_FEATURES = {
    "play": MediaPlayerEntityFeature.PLAY,
    "pause": MediaPlayerEntityFeature.PAUSE,
    "stop": MediaPlayerEntityFeature.STOP,
    "next_track": MediaPlayerEntityFeature.NEXT_TRACK,
    "previous_track": MediaPlayerEntityFeature.PREVIOUS_TRACK,
    "volume_set": MediaPlayerEntityFeature.VOLUME_SET,
    "play_favorite": MediaPlayerEntityFeature.PLAY_MEDIA,
}
PLAYBACK_ACTIONS = PLAYER_FEATURES.keys() - {"volume_set"}
_PLAYBACK_STATES = frozenset(
    {MediaPlayerState.IDLE, MediaPlayerState.PAUSED, MediaPlayerState.PLAYING}
)


def sonos_registry_entry(
    hass: HomeAssistant, entity_id: str
) -> er.RegistryEntry | None:
    """Resolve a player only if it belongs to the native Sonos integration."""
    entry = er.async_get(hass).async_get(entity_id)
    if entry is not None and entry.platform == "sonos" and not entry.disabled:
        return entry
    return None


def available_state(hass: HomeAssistant, target: Target) -> State | None:
    """Return a live, expected state for the configured entity."""
    state = hass.states.get(target.entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    if isinstance(target, Player):
        if sonos_registry_entry(hass, target.entity_id) is None:
            return None
    elif state.state not in (STATE_ON, STATE_OFF):
        return None
    return state


def reported_solo(state: State) -> bool:
    """Check that Core reports exactly this player as its own group."""
    members = state.attributes.get(ATTR_GROUP_MEMBERS)
    return isinstance(members, (list, tuple)) and tuple(members) == (state.entity_id,)


def supports_action(target: Target, state: State, action: str) -> bool:
    """Check relevant HA capabilities without executing or exposing them."""
    if isinstance(target, Player):
        features = state.attributes.get(ATTR_SUPPORTED_FEATURES)
        return (
            isinstance(features, int)
            and not isinstance(features, bool)
            and features >= 0
            and bool(features & PLAYER_FEATURES[action])
        )
    if isinstance(target, Light) and action == "set_brightness":
        modes = state.attributes.get(
            LightEntityCapabilityAttribute.SUPPORTED_COLOR_MODES
        )
        return isinstance(modes, (list, tuple, set, frozenset)) and any(
            isinstance(mode, str) and mode in COLOR_MODES_BRIGHTNESS for mode in modes
        )
    return True


def bounded_number(value: object, maximum: float) -> bool:
    """Validate a strict JSON number in range, excluding NaN and infinity."""
    return type(value) in (float, int) and 0 <= value <= maximum


def _text(value: object) -> str | None:
    return value[:240] if isinstance(value, str) else None


def _light_state(state: State | None) -> dict[str, Any]:
    if state is None:
        return {"on": None, "brightness": None}
    brightness = state.attributes.get(LightEntityStateAttribute.BRIGHTNESS)
    return {
        "on": state.state == STATE_ON,
        "brightness": round(brightness * 100 / 255)
        if bounded_number(brightness, 255)
        else None,
    }


def _player_state(player: Player, state: State | None, solo: bool) -> dict[str, Any]:
    # Sonos exposes the group coordinator's media. Suppress it when the group
    # is unknown or contains a speaker that may not belong to this dashboard.
    solo_state = state if solo else None
    volume = state.attributes.get(ATTR_MEDIA_VOLUME_LEVEL) if state else None
    return {
        "playback_state": (
            solo_state.state
            if solo_state and solo_state.state in _PLAYBACK_STATES
            else None
        ),
        "title": _text(solo_state.attributes.get(ATTR_MEDIA_TITLE))
        if solo_state
        else None,
        "artist": _text(solo_state.attributes.get(ATTR_MEDIA_ARTIST))
        if solo_state
        else None,
        "volume": volume if bounded_number(volume, 1) else None,
        "max_volume": player.max_volume,
        "favorites": {
            alias: {"title": favorite.title}
            for alias, favorite in player.favorites.items()
        },
    }


def _target_state(hass: HomeAssistant, target: Target) -> dict[str, Any]:
    state = available_state(hass, target)
    solo = isinstance(target, Player) and state is not None and reported_solo(state)
    result: dict[str, Any] = {
        "available": state is not None,
        "configured_actions": target.actions,
        "actions": [
            action
            for action in target.actions
            if state is not None
            and supports_action(target, state, action)
            and (
                not isinstance(target, Player) or action not in PLAYBACK_ACTIONS or solo
            )
        ],
    }
    if isinstance(target, Light):
        result.update(_light_state(state))
    if isinstance(target, Player):
        result.update(_player_state(target, state, solo))
    return result


def state_snapshot(hass: HomeAssistant, dashboard: Dashboard) -> dict[str, Any]:
    """Return only the configured aliases and small, explicit state fields."""
    return {
        "title": dashboard.title,
        "language": dashboard.language,
        "lights": {
            alias: _target_state(hass, light)
            for alias, light in dashboard.lights.items()
        },
        "players": {
            alias: _target_state(hass, player)
            for alias, player in dashboard.players.items()
        },
        "scripts": {
            alias: _target_state(hass, script)
            for alias, script in dashboard.scripts.items()
        },
    }
