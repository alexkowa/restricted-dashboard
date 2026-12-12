"""Calculate capabilities and expose an explicit state projection."""

from datetime import datetime
from typing import Any

from homeassistant.components.cover.const import (
    CoverDeviceClass,
    CoverEntityFeature,
    CoverEntityStateAttribute,
    CoverState,
)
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
    DATA_COMPONENT,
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

from .config import Cover, Dashboard, Light, Player, Target
from .kids import kids_snapshot
from .music_assistant import (
    music_assistant_solo,
    music_assistant_target,
    music_library_controls_supported,
)

SHADE_CLASSES = frozenset(
    {
        CoverDeviceClass.AWNING,
        CoverDeviceClass.BLIND,
        CoverDeviceClass.CURTAIN,
        CoverDeviceClass.SHADE,
        CoverDeviceClass.SHUTTER,
    }
)
COVER_FEATURES = {
    "open_cover": CoverEntityFeature.OPEN,
    "close_cover": CoverEntityFeature.CLOSE,
    "stop_cover": CoverEntityFeature.STOP,
    "set_cover_position": CoverEntityFeature.SET_POSITION,
}
PLAYER_FEATURES = {
    "play": MediaPlayerEntityFeature.PLAY,
    "pause": MediaPlayerEntityFeature.PAUSE,
    "stop": MediaPlayerEntityFeature.STOP,
    "next_track": MediaPlayerEntityFeature.NEXT_TRACK,
    "previous_track": MediaPlayerEntityFeature.PREVIOUS_TRACK,
    "volume_set": MediaPlayerEntityFeature.VOLUME_SET,
    "play_favorite": MediaPlayerEntityFeature.PLAY_MEDIA,
    "play_spotify": MediaPlayerEntityFeature.PLAY_MEDIA,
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
        if target.provider == "music_assistant":
            if not music_assistant_solo(hass, target, state):
                return None
        elif sonos_registry_entry(hass, target.entity_id) is None:
            return None
    elif isinstance(target, Cover):
        registry = er.async_get(hass).async_get(target.entity_id)
        if (
            registry is None
            or registry.disabled
            or registry.platform != "overkiz"
            or registry.original_device_class not in SHADE_CLASSES
            or state.state not in CoverState
        ):
            return None
    elif state.state not in (STATE_ON, STATE_OFF):
        return None
    return state


def reported_solo(state: State) -> bool:
    """Check that Core reports exactly this player as its own group."""
    members = state.attributes.get(ATTR_GROUP_MEMBERS)
    return isinstance(members, (list, tuple)) and tuple(members) == (state.entity_id,)


def supports_action(
    hass: HomeAssistant, target: Target, state: State, action: str
) -> bool:
    """Check relevant HA capabilities without executing or exposing them."""
    if isinstance(target, (Player, Cover)):
        if (
            isinstance(target, Player)
            and target.provider == "music_assistant"
            and action == "volume_set"
            and music_assistant_target(hass, target.entity_id, volume=True) is None
        ):
            return False
        features = state.attributes.get(ATTR_SUPPORTED_FEATURES)
        required = PLAYER_FEATURES if isinstance(target, Player) else COVER_FEATURES
        return (
            isinstance(features, int)
            and not isinstance(features, bool)
            and features >= 0
            and bool(features & required[action])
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


def _cover_state(state: State | None) -> dict[str, Any]:
    position = (
        state.attributes.get(CoverEntityStateAttribute.CURRENT_POSITION)
        if state
        else None
    )
    return {
        "state": state.state if state else None,
        "position": position
        if type(position) is int and 0 <= position <= 100
        else None,
    }


def _player_state(player: Player, state: State | None, solo: bool) -> dict[str, Any]:
    # Sonos exposes the group coordinator's media. Suppress it when the group
    # is unknown or contains a speaker that may not belong to this dashboard.
    solo_state = state if solo else None
    volume = state.attributes.get(ATTR_MEDIA_VOLUME_LEVEL) if state else None
    return {
        "provider": player.provider,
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
    solo = (
        isinstance(target, Player)
        and state is not None
        and (target.provider == "music_assistant" or reported_solo(state))
    )
    result: dict[str, Any] = {
        "available": state is not None,
        "configured_actions": target.actions,
        "actions": [
            action
            for action in target.actions
            if state is not None
            and supports_action(hass, target, state, action)
            and (
                not isinstance(target, Player) or action not in PLAYBACK_ACTIONS or solo
            )
        ],
    }
    if isinstance(target, Light):
        result.update(_light_state(state))
    elif isinstance(target, Cover):
        result.update(_cover_state(state))
    elif isinstance(target, Player):
        result.update(_player_state(target, state, solo))
        if target.sonos_card:
            result["sonos_card"] = True
            if solo and state:
                attrs = state.attributes
                result["album"] = _text(attrs.get("media_album_name"))
                duration = attrs.get("media_duration")
                position = attrs.get("media_position")
                if bounded_number(duration, 86400) and bounded_number(
                    position, duration
                ):
                    result["duration"] = duration
                    result["position"] = position
                    updated = attrs.get("media_position_updated_at")
                    if isinstance(updated, datetime):
                        result["updated"] = updated.isoformat()
                    elif isinstance(updated, str):
                        result["updated"] = updated[:40]
                if (
                    entity := sonos_artwork_player(hass, target)
                ) and entity.media_image_hash:
                    result["artwork"] = entity.media_image_hash
        if (
            target.provider == "music_assistant"
            and "volume_set" not in result["actions"]
        ):
            result["volume"] = None
    return result


def sonos_artwork_player(hass: HomeAssistant, player: Player):
    """Only expose the current image of an approved standalone Sonos card."""
    if player.provider != "sonos" or not player.sonos_card:
        return None
    state = available_state(hass, player)
    component = hass.data.get(DATA_COMPONENT)
    if not component or not state or not reported_solo(state):
        return None
    return component.get_entity(player.entity_id)


def state_snapshot(hass: HomeAssistant, dashboard: Dashboard) -> dict[str, Any]:
    """Return only the configured aliases and small, explicit state fields."""
    players = {
        alias: _target_state(hass, player)
        for alias, player in dashboard.players.items()
    }
    if spotify := dashboard.spotify:
        players[spotify.player]["spotify_presets"] = {
            alias: {"title": preset.title} for alias, preset in spotify.presets.items()
        }
    result = {
        "title": dashboard.title,
        "language": dashboard.language,
        "lights": {
            alias: _target_state(hass, light)
            for alias, light in dashboard.lights.items()
        },
        "covers": {
            alias: _target_state(hass, cover)
            for alias, cover in dashboard.covers.items()
        },
        "players": players,
        "scripts": {
            alias: _target_state(hass, script)
            for alias, script in dashboard.scripts.items()
        },
    }
    if dashboard.kids is not None:
        result["kids"] = kids_snapshot(hass, dashboard.kids)
    if library := dashboard.music_library:
        player = dashboard.players[library.player]
        resolved = music_assistant_target(hass, player.entity_id)
        controls_supported = resolved is not None and music_library_controls_supported(
            resolved[1]
        )
        result["music_library"] = {
            "player": library.player,
            "available": players[library.player]["available"],
            "spotify": library.spotify,
            "queue_supported": controls_supported,
            "playback_supported": controls_supported,
        }
    return result
