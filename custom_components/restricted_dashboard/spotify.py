"""Dashboard Spotify presets routed through a restricted Music Assistant user."""

import asyncio
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import probatio as validation
from homeassistant.core import HomeAssistant

from .config import Player, _validate_alias, _validate_title
from .music_assistant import music_assistant_target

_ITEM = r"(track|album|playlist)"
_ID = r"([A-Za-z0-9]{22})"
_URIS = (
    re.compile(rf"spotify://{_ITEM}/{_ID}"),
    re.compile(rf"spotify:{_ITEM}:{_ID}"),
    re.compile(
        rf"https://open\.spotify\.com/(?:intl-[a-z]{{2}}/)?{_ITEM}/{_ID}"
        r"(?:\?si=[A-Za-z0-9_-]{1,128})?"
    ),
)


@dataclass(frozen=True, slots=True)
class SpotifyPreset:
    """The fixed Music Assistant URI and its public label."""

    title: str
    uri: str


@dataclass(frozen=True, slots=True)
class Spotify:
    """One dashboard's Music Assistant account, output alias and approved items."""

    username: str
    player: str
    presets: dict[str, SpotifyPreset]


def _username(value: object) -> str:
    # MA treats an empty string as an instruction to use the calling account.
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 120
        or not value.isprintable()
        or value != value.strip()
    ):
        raise validation.Invalid("expected a Music Assistant username")
    return value


def _uri(value: object) -> str:
    """Normalize share links and Spotify URIs without fetching or storing the link."""
    if isinstance(value, str):
        for pattern in _URIS:
            if match := pattern.fullmatch(value):
                return f"spotify://{match[1]}/{match[2]}"
    raise validation.Invalid("expected a Spotify track, album or playlist URI or link")


_SPOTIFY_SCHEMA = validation.Schema(
    {
        validation.Required("username"): _username,
        validation.Required("player"): _validate_alias,
        validation.Optional("presets", default=dict): {
            _validate_alias: {
                validation.Optional("title"): _validate_title,
                validation.Required("uri"): _uri,
            },
        },
    }
)


def parse_spotify(raw: object, players: dict[str, Player]) -> Spotify | None:
    """Require a single authorized Music Assistant output for each account."""
    outputs = {
        key for key, player in players.items() if "play_spotify" in player.actions
    }
    if raw is None:
        if outputs:
            raise validation.Invalid("play_spotify requires a Spotify configuration")
        return None
    values = _SPOTIFY_SCHEMA(raw)
    alias = values["player"]
    selected = players.get(alias)
    if selected is None or selected.provider != "music_assistant":
        raise validation.Invalid("Spotify requires a Music Assistant player")
    if any(
        key != alias and player.entity_id == selected.entity_id
        for key, player in players.items()
    ):
        raise validation.Invalid("the Spotify output must have one player alias")
    if outputs != ({alias} if values["presets"] else set()):
        raise validation.Invalid(
            "enable play_spotify on the selected player only with Spotify presets"
        )
    if not values["presets"] and "play_favorite" not in selected.actions:
        raise validation.Invalid("Spotify requires presets or library favorites")
    return Spotify(
        values["username"],
        alias,
        {
            key: SpotifyPreset(item.get("title", key), item["uri"])
            for key, item in values["presets"].items()
        },
    )


def _eligible_accounts(
    users: list[Any], providers: list[Any], player_id: str
) -> dict[str, str]:
    sources = {provider.instance_id: provider for provider in providers}
    # MA looks up a supplied string by user ID before trying the username.
    # Do not let an ambiguous username resolve to another account.
    identities = Counter(
        name for user in users for name in {user.user_id, user.username}
    )
    accounts = {}
    for user in users:
        if (
            user.enabled is not True
            or identities[user.username] != 1
            or not isinstance(user.player_filter, list)
            or (user.player_filter and player_id not in user.player_filter)
            or not isinstance(user.provider_filter, list)
            or not user.provider_filter
            or not all(source in sources for source in user.provider_filter)
        ):
            continue
        # MA can substitute another visible account of the same service.
        # Count offline Spotify sources too, while allowing local libraries.
        spotify = [
            sources[key]
            for key in user.provider_filter
            if sources[key].domain == "spotify"
        ]
        if len(spotify) != 1 or spotify[0].available is not True:
            continue
        try:
            accounts[_username(user.username)] = spotify[0].name
        except validation.Invalid:
            continue
    return accounts


async def async_spotify_accounts(hass: HomeAssistant, entity_id: str) -> dict[str, str]:
    """Check the selected player's MA server at discovery and again before play."""
    resolved = music_assistant_target(hass, entity_id)
    if resolved is None:
        return {}
    registry, mass = resolved
    try:
        # Schema 35 added the required 'user' argument to library commands.
        if mass.server_info.schema_version < 35:
            return {}
        async with asyncio.timeout(3):
            users = await mass.auth.list_users()
        current = music_assistant_target(hass, entity_id)
        if current is None or current[0] is not registry or current[1] is not mass:
            return {}
        return _eligible_accounts(users, mass.providers, registry.unique_id)
    except Exception:  # noqa: BLE001 - unavailable, unauthorized or changed MA API
        return {}
