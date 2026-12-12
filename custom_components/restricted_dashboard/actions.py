"""Translate authorized dashboard actions into fixed Home Assistant service calls."""

import asyncio
from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, SERVICE_TURN_OFF, SERVICE_TURN_ON
from homeassistant.core import HomeAssistant

from .config import COVER_ACTIONS, Dashboard, Player, Target, is_alias
from .music_assistant import async_confirm_music_assistant
from .permissions import (
    PLAYBACK_ACTIONS,
    available_state,
    bounded_number,
    reported_solo,
    sonos_registry_entry,
    supports_action,
)

_SERVICES = {
    "turn_on": ("light", SERVICE_TURN_ON),
    "turn_off": ("light", SERVICE_TURN_OFF),
    "set_brightness": ("light", SERVICE_TURN_ON),
    **{action: ("cover", action) for action in COVER_ACTIONS},
    "play": ("media_player", "media_play"),
    "pause": ("media_player", "media_pause"),
    "stop": ("media_player", "media_stop"),
    "next_track": ("media_player", "media_next_track"),
    "previous_track": ("media_player", "media_previous_track"),
    "volume_set": ("media_player", "volume_set"),
    "play_favorite": ("media_player", "play_media"),
    "play_spotify": ("music_assistant", "play_media"),
    "run": ("script", SERVICE_TURN_ON),
}
_VALUE_ACTIONS = frozenset(
    {
        "set_brightness",
        "set_cover_position",
        "volume_set",
        "play_favorite",
        "play_spotify",
    }
)
_ACTION_TIMEOUT = 8
_TOPOLOGY_TIMEOUT = 2


class ActionError(Exception):
    """A public error without service, device or application details."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def _action_request(
    dashboard: Dashboard, payload: object
) -> tuple[Target, str, dict[str, Any]]:
    if not isinstance(payload, dict) or payload.keys() - {"target", "action", "value"}:
        raise ActionError(400, "invalid_action")
    alias = payload.get("target")
    action = payload.get("action")
    if (
        not is_alias(alias)
        or not is_alias(action)
        or ("value" in payload) != (action in _VALUE_ACTIONS)
    ):
        raise ActionError(400, "invalid_action")
    target = (
        dashboard.lights.get(alias)
        or dashboard.covers.get(alias)
        or dashboard.players.get(alias)
        or dashboard.scripts.get(alias)
    )
    if target is None or action not in target.actions:
        raise ActionError(403, "action_forbidden")

    data: dict[str, Any] = {ATTR_ENTITY_ID: target.entity_id}
    value = payload.get("value")
    if action == "set_brightness":
        if not bounded_number(value, 100):
            raise ActionError(400, "invalid_action")
        data["brightness_pct"] = value
    elif action == "set_cover_position":
        if type(value) is not int or not 0 <= value <= 100:
            raise ActionError(400, "invalid_action")
        data["position"] = value
    elif isinstance(target, Player) and action == "volume_set":
        if not bounded_number(value, target.max_volume):
            raise ActionError(400, "invalid_action")
        data["volume_level"] = value
    elif isinstance(target, Player) and action == "play_favorite":
        if not is_alias(value):
            raise ActionError(400, "invalid_action")
        if (favorite := target.favorites.get(value)) is None:
            raise ActionError(403, "action_forbidden")
        if target.provider == "music_assistant":
            data["media_id"] = (
                f"library://{favorite.media_content_type}/{favorite.media_content_id}"
            )
            if dashboard.spotify and dashboard.spotify.player == alias:
                data["username"] = dashboard.spotify.username
        else:
            data.update(
                media_content_id=favorite.media_content_id,
                media_content_type=favorite.media_content_type,
            )
    elif isinstance(target, Player) and action == "play_spotify":
        if not is_alias(value):
            raise ActionError(400, "invalid_action")
        spotify = dashboard.spotify
        if (
            target.provider != "music_assistant"
            or spotify is None
            or spotify.player != alias
            or (preset := spotify.presets.get(value)) is None
        ):
            raise ActionError(403, "action_forbidden")
        data.update(media_id=preset.uri, username=spotify.username)
    return target, action, data


def _native_solo(speaker: Any) -> bool:
    """Read fresh topology from the configured speaker's existing SoCo connection."""
    data = speaker.soco.zoneGroupTopology.GetZoneGroupAttributes(
        [], timeout=_TOPOLOGY_TIMEOUT, cache_timeout=0
    )
    group_id = data.get("CurrentZoneGroupID")
    if not isinstance(group_id, str):
        return False
    coordinator, separator, group_number = group_id.partition(":")
    return (
        data.get("CurrentZonePlayerUUIDsInGroup") == speaker.uid
        and coordinator == speaker.uid
        and bool(separator and group_number)
    )


async def _async_confirm_solo(hass: HomeAssistant, player: Player) -> bool:
    if (registry_entry := sonos_registry_entry(hass, player.entity_id)) is None:
        return False
    if not registry_entry.config_entry_id or hass.config_entries is None:
        return False
    entry = hass.config_entries.async_get_entry(registry_entry.config_entry_id)
    if (
        entry is None
        or entry.domain != "sonos"
        or entry.state is not ConfigEntryState.LOADED
    ):
        return False
    try:
        # Core can retain a previous singleton when it cannot resolve a newly
        # grouped speaker. This native confirmation also sees undiscovered rooms.
        speaker = entry.runtime_data.unique_id_speaker_mappings.get(
            registry_entry.unique_id
        )
        if (
            speaker is None
            or speaker.uid != registry_entry.unique_id
            or not speaker.available
            or speaker.coordinator is not None
        ):
            return False
        async with asyncio.timeout(_TOPOLOGY_TIMEOUT + 1):
            confirmed = await hass.async_add_executor_job(_native_solo, speaker)
        return (
            confirmed
            and sonos_registry_entry(hass, player.entity_id) is registry_entry
            and entry.state is ConfigEntryState.LOADED
            and entry.runtime_data.unique_id_speaker_mappings.get(
                registry_entry.unique_id
            )
            is speaker
            and speaker.available
            and speaker.coordinator is None
        )
    except Exception:  # noqa: BLE001
        # An absent/changed native contract or failed topology request cannot
        # prove that a group-affecting action is safe.
        return False


def _check_action_state(hass: HomeAssistant, target: Target, action: str) -> None:
    if (state := available_state(hass, target)) is None:
        raise ActionError(503, "target_unavailable")
    if not supports_action(hass, target, state, action):
        raise ActionError(403, "action_unsupported")
    if (
        isinstance(target, Player)
        and target.provider == "sonos"
        and action in PLAYBACK_ACTIONS
        and not reported_solo(state)
    ):
        raise ActionError(403, "player_grouped")


async def async_validate_action(
    hass: HomeAssistant,
    dashboard: Dashboard,
    payload: object,
) -> tuple[str, str, dict[str, Any]]:
    """Resolve and verify a single allowed service call without dispatching it."""
    target, action, data = _action_request(dashboard, payload)
    _check_action_state(hass, target, action)
    domain, service = _SERVICES[action]
    if isinstance(target, Player) and target.provider == "music_assistant":
        if action == "play_favorite":
            domain = "music_assistant"
        if not await async_confirm_music_assistant(
            hass,
            target,
            data.get("media_id"),
            data.get("username"),
            volume=action == "volume_set",
        ):
            raise ActionError(503, "action_failed")
        _check_action_state(hass, target, action)
    elif isinstance(target, Player) and action in PLAYBACK_ACTIONS:
        if not await _async_confirm_solo(hass, target):
            raise ActionError(403, "player_grouped")
        _check_action_state(hass, target, action)
    return domain, service, data


async def async_execute_action(
    hass: HomeAssistant,
    dashboard: Dashboard,
    payload: object,
    *,
    authorize: Callable[[], bool] | None = None,
) -> None:
    """Validate a scoped action and invoke exactly one allowlisted service."""
    domain, service, data = await async_validate_action(hass, dashboard, payload)
    if authorize is not None and not authorize():
        raise ActionError(401, "pairing_required")

    try:
        async with asyncio.timeout(_ACTION_TIMEOUT):
            await hass.services.async_call(domain, service, data, blocking=True)
    except Exception:  # noqa: BLE001 - services can raise integration-specific errors
        raise ActionError(503, "action_failed") from None
