"""Verify Music Assistant speaker identity and routing before playback."""

import asyncio
from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from .config import Player


def _client(hass: HomeAssistant, registry: er.RegistryEntry) -> Any | None:
    if not registry.config_entry_id or hass.config_entries is None:
        return None
    entry = hass.config_entries.async_get_entry(registry.config_entry_id)
    if (
        entry is None
        or entry.domain != "music_assistant"
        or entry.state is not ConfigEntryState.LOADED
    ):
        return None
    mass = getattr(getattr(entry, "runtime_data", None), "mass", None)
    if getattr(getattr(mass, "connection", None), "connected", False) is not True:
        return None
    return mass


def music_library_controls_supported(mass: Any) -> bool:
    """Check support for profile-scoped queue reads and streaming."""
    info = getattr(mass, "server_info", None)
    return info is not None and info.schema_version >= 101


def _solo(player: Any, player_id: str, *, volume: bool) -> bool:
    """Accept only a standalone speaker with no external queue or group."""

    # The HA entity translates member IDs to entity IDs and drops unknown
    # members. Check MA's player model and its wire-format counterpart too.
    def field(name: str) -> Any:
        return player[name] if isinstance(player, dict) else getattr(player, name)

    try:
        return (
            field("player_id") == player_id
            and field("type") == "player"
            and field("available") is True
            and field("group_members") in ([], [player_id])
            and field("static_group_members") == []
            and field("synced_to") is None
            and field("active_group") is None
            and field("active_source") in (None, player_id)
            # A custom volume control can address a different device.
            and (not volume or field("volume_control") in ("native", "fake"))
        )
    except AttributeError, KeyError:
        return False


def music_assistant_target(
    hass: HomeAssistant, entity_id: str, *, volume: bool = False
) -> tuple[er.RegistryEntry, Any] | None:
    """Resolve the loaded MA client only for a standalone player."""
    registry = er.async_get(hass).async_get(entity_id)
    if (
        registry is None
        or registry.disabled
        or registry.platform != "music_assistant"
        or not registry.unique_id
        or (mass := _client(hass, registry)) is None
    ):
        return None
    try:
        player = mass.players.get(registry.unique_id)
    except AttributeError, KeyError:
        return None
    if not _solo(player, registry.unique_id, volume=volume):
        return None
    return registry, mass


def music_assistant_solo(hass: HomeAssistant, target: Player, state: State) -> bool:
    """Limit the projection to a single connected Music Assistant speaker."""
    resolved = music_assistant_target(hass, target.entity_id)
    return (
        resolved is not None
        and state.attributes.get("mass_player_type") == "player"
        and state.attributes.get("group_members") in ([], [target.entity_id])
        and "active_queue" in state.attributes
        and state.attributes["active_queue"] in (None, resolved[0].unique_id)
    )


async def async_confirm_music_assistant(
    hass: HomeAssistant,
    target: Player,
    uri: str | None = None,
    username: str | None = None,
    *,
    volume: bool = False,
) -> bool:
    """Recheck MA's own routing, including for volume and fixed presets."""
    resolved = music_assistant_target(hass, target.entity_id, volume=volume)
    if resolved is None:
        return False
    registry, mass = resolved
    try:
        async with asyncio.timeout(4):
            if username is not None:
                from .spotify import async_spotify_accounts

                if username not in await async_spotify_accounts(hass, target.entity_id):
                    return False
            # Core may fall back to a name search if it cannot resolve an item.
            # Verify the exact fixed URI as the same user before dispatch.
            if (
                uri is not None
                and (await mass.music.verify_item_uri(uri=uri, user=username))
                is not True
            ):
                return False
            fresh = await mass.send_command("players/get", player_id=registry.unique_id)
        current = music_assistant_target(hass, target.entity_id, volume=volume)
        return (
            current is not None
            and current[0] is registry
            and current[1] is mass
            and isinstance(fresh, dict)
            and _solo(fresh, registry.unique_id, volume=volume)
        )
    except Exception:  # noqa: BLE001 - optional integration and remote API
        return False
