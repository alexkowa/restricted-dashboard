"""Strict YAML configuration for Restricted Dashboard."""

import re
from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import probatio as validation
from homeassistant.core import valid_entity_id

from .const import DOMAIN

if TYPE_CHECKING:
    from .kids import Kids
    from .spotify import Spotify

type Network = IPv4Network | IPv6Network

LIGHT_ACTIONS = frozenset({"turn_on", "turn_off", "set_brightness"})
COVER_ACTIONS = frozenset(
    {"open_cover", "close_cover", "stop_cover", "set_cover_position"}
)
PLAYER_PROVIDERS = ("sonos", "music_assistant")
LIBRARY_MEDIA_TYPES = ("track", "album", "artist", "playlist", "radio")
PLAYER_ACTIONS = frozenset(
    {
        "play",
        "pause",
        "stop",
        "next_track",
        "previous_track",
        "volume_set",
        "play_favorite",
        "play_spotify",
    }
)
FAVORITE_CONTENT_TYPE = "favorite_item_id"
_ALIAS = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_ORIGIN = re.compile(
    r"https?://(?:[a-z0-9.-]+|\[[a-f0-9:.]+\])(?::[0-9]{1,5})?", re.IGNORECASE
)
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_LEGACY_IP_LABEL = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)")
_FAVORITE_ID = re.compile(r"FV:[0-9]{1,10}/[0-9]{1,10}")
_LIBRARY_ID = re.compile(r"[1-9][0-9]{0,17}")


@dataclass(frozen=True, slots=True)
class Favorite:
    """A fixed provider-specific favorite and its dashboard title."""

    media_content_id: str
    title: str
    media_content_type: str = FAVORITE_CONTENT_TYPE


@dataclass(frozen=True, slots=True)
class Light:
    """One explicitly configured light."""

    entity_id: str
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Cover:
    """One explicitly configured Overkiz shade."""

    entity_id: str
    actions: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Player:
    """One explicitly configured speaker with a pinned integration."""

    entity_id: str
    actions: tuple[str, ...]
    max_volume: float
    favorites: dict[str, Favorite]
    provider: str = "sonos"
    sonos_card: bool = False


@dataclass(frozen=True, slots=True)
class Script:
    """One explicitly configured script."""

    entity_id: str
    actions: tuple[str, ...] = ("run",)


@dataclass(frozen=True, slots=True)
class MusicLibraryConfig:
    """Optional access to one scoped Music Assistant profile and player."""

    player: str
    username: str
    spotify: bool = False


type Target = Light | Cover | Player | Script


@dataclass(frozen=True, slots=True)
class Dashboard:
    """A dashboard and its authorized targets."""

    title: str
    language: str
    access_mode: str
    lights: dict[str, Light]
    covers: dict[str, Cover]
    players: dict[str, Player]
    scripts: dict[str, Script]
    spotify: Spotify | None = None
    music_library: MusicLibraryConfig | None = None
    kids: Kids | None = None


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated integration configuration."""

    allowed_networks: tuple[Network, ...]
    allowed_origins: frozenset[str]
    dashboards: dict[str, Dashboard]


def normalize_origin(value: object) -> str:
    """Return the browser serialization of an HTTP(S) origin."""
    if not isinstance(value, str) or not _ORIGIN.fullmatch(value):
        raise ValueError("expected an HTTP(S) origin with no path")
    parsed = urlsplit(value)
    if parsed.port == 0:
        raise ValueError("invalid origin port")
    host = parsed.hostname
    if not host or len(host) > 253:
        raise ValueError("invalid origin hostname")
    try:
        address = ip_address(host)
    except ValueError:
        labels = host.split(".")
        if any(not _DNS_LABEL.fullmatch(label) for label in labels):
            raise ValueError("invalid origin hostname") from None
        if _LEGACY_IP_LABEL.fullmatch(labels[-1]):
            raise ValueError("expected a canonical IP address") from None
    else:
        host = f"[{address}]" if address.version == 6 else str(address)
    default_port = 443 if parsed.scheme == "https" else 80
    port = "" if parsed.port in (None, default_port) else f":{parsed.port}"
    return f"{parsed.scheme}://{host}{port}"


def is_alias(value: object) -> bool:
    """Check that the value is a bounded dashboard or target alias."""
    return isinstance(value, str) and _ALIAS.fullmatch(value) is not None


def _validate_alias(value: object) -> str:
    if not isinstance(value, str) or not is_alias(value):
        raise validation.Invalid("expected a lowercase dashboard or target alias")
    return value


def _validate_title(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        raise validation.Invalid("expected a nonempty title of at most 120 characters")
    return value


def validate_music_username(value: object) -> str:
    """Accept an exact Music Assistant username."""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 120
        or not value.isprintable()
        or value != value.strip()
    ):
        raise validation.Invalid("expected a Music Assistant username")
    return value


def _validate_network(value: object) -> Network:
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-fA-F0-9:.]+/[0-9]{1,3}", value
    ):
        raise validation.Invalid("expected an IPv4 or IPv6 CIDR")
    try:
        return ip_network(value)
    except ValueError as err:
        raise validation.Invalid("expected a valid CIDR with no host bits set") from err


def _validate_origin(value: object) -> str:
    try:
        return normalize_origin(value)
    except ValueError as err:
        raise validation.Invalid(
            "expected an HTTP(S) origin with a valid host and port"
        ) from err


def _entity_id(value: object, domain: str) -> str:
    if (
        not isinstance(value, str)
        or not valid_entity_id(value)
        or not value.startswith(f"{domain}.")
    ):
        raise validation.Invalid(f"expected a {domain} entity ID")
    return value


def _actions(value: object, allowed: frozenset[str]) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise validation.Invalid("expected a nonempty action list")
    if any(not isinstance(action, str) or action not in allowed for action in value):
        raise validation.Invalid("unsupported action")
    if len(value) != len(set(value)):
        raise validation.Invalid("duplicate action")
    return tuple(value)


def _max_volume(value: object) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 1:
        raise validation.Invalid("expected a volume limit between 0 and 1")
    if round(value, 2) != value:
        raise validation.Invalid("the volume limit must use whole percentages")
    return float(value)


def _favorite_id(value: object) -> str:
    if not isinstance(value, str) or not _FAVORITE_ID.fullmatch(value):
        raise validation.Invalid("expected a Sonos favorite item ID such as FV:2/31")
    return value


def _library_id(value: object) -> str:
    if not isinstance(value, str) or not _LIBRARY_ID.fullmatch(value):
        raise validation.Invalid("expected a quoted positive decimal library ID")
    return value


_LIGHT_SCHEMA = validation.Schema(
    {
        validation.Required("entity_id"): lambda value: _entity_id(value, "light"),
        validation.Required("actions"): lambda value: _actions(value, LIGHT_ACTIONS),
    }
)
_COVER_SCHEMA = validation.Schema(
    {
        validation.Required("entity_id"): lambda value: _entity_id(value, "cover"),
        validation.Required("actions"): lambda value: _actions(value, COVER_ACTIONS),
    }
)
_FAVORITE_SCHEMA = validation.Schema(
    {
        validation.Required("media_content_id"): _favorite_id,
        validation.Optional(
            "media_content_type", default=FAVORITE_CONTENT_TYPE
        ): FAVORITE_CONTENT_TYPE,
        validation.Optional("title"): _validate_title,
    }
)
_LIBRARY_FAVORITE_SCHEMA = validation.Schema(
    {
        validation.Required("media_content_id"): _library_id,
        validation.Required("media_content_type"): validation.In(LIBRARY_MEDIA_TYPES),
        validation.Optional("title"): _validate_title,
    }
)
_FAVORITE_SCHEMAS = {
    "sonos": validation.Schema({_validate_alias: _FAVORITE_SCHEMA}),
    "music_assistant": validation.Schema({_validate_alias: _LIBRARY_FAVORITE_SCHEMA}),
}
_PLAYER_SCHEMA = validation.Schema(
    {
        validation.Required("entity_id"): lambda value: _entity_id(
            value, "media_player"
        ),
        validation.Required("actions"): lambda value: _actions(value, PLAYER_ACTIONS),
        validation.Optional("provider", default="sonos"): validation.In(
            PLAYER_PROVIDERS
        ),
        validation.Optional("max_volume"): _max_volume,
        validation.Optional("sonos_card", default=False): bool,
        validation.Optional("favorites", default=dict): validation.Any([], dict),
    }
)
_DASHBOARD_SCHEMA = validation.Schema(
    {
        validation.Required("title"): _validate_title,
        validation.Optional("language", default="en"): validation.In(("de", "en")),
        validation.Optional("access_mode", default="paired"): validation.In(
            ("paired", "local_only")
        ),
        validation.Optional("lights", default=dict): {_validate_alias: _LIGHT_SCHEMA},
        validation.Optional("covers", default=dict): {_validate_alias: _COVER_SCHEMA},
        validation.Optional("players", default=dict): {_validate_alias: _PLAYER_SCHEMA},
        validation.Optional("kids"): dict,
        validation.Optional("spotify"): dict,
        validation.Optional("music_library"): {
            validation.Required("player"): _validate_alias,
            validation.Required("username"): validate_music_username,
            validation.Optional("spotify", default=False): bool,
        },
        validation.Optional("scripts", default=dict): {
            _validate_alias: lambda value: _entity_id(value, "script")
        },
    }
)
_SETTINGS_SCHEMA = validation.Schema(
    {
        validation.Required("allowed_networks"): [_validate_network],
        validation.Required("allowed_origins"): [_validate_origin],
        validation.Required("dashboards"): {_validate_alias: _DASHBOARD_SCHEMA},
    }
)


def _player(values: dict) -> Player:
    actions = values["actions"]
    provider = values["provider"]
    sonos_card = values["sonos_card"]
    if sonos_card and provider != "sonos":
        raise validation.Invalid("the Sonos Card requires a native Sonos player")
    favorites = _FAVORITE_SCHEMAS[provider](values["favorites"] or {})
    if ("play_favorite" in actions) != bool(favorites):
        raise validation.Invalid(
            "play_favorite and a nonempty favorite mapping are required together"
        )
    if "volume_set" in actions and "max_volume" not in values:
        raise validation.Invalid("volume_set requires an explicit max_volume")
    return Player(
        values["entity_id"],
        actions,
        values.get("max_volume", 0.30),
        {
            alias: Favorite(
                favorite["media_content_id"],
                favorite.get("title", alias),
                favorite["media_content_type"],
            )
            for alias, favorite in favorites.items()
        },
        provider,
        sonos_card,
    )


def _dashboard(values: dict) -> Dashboard:
    from .kids import parse_kids
    from .spotify import parse_spotify

    lights = values["lights"]
    covers = values["covers"]
    players = {alias: _player(player) for alias, player in values["players"].items()}
    scripts = values["scripts"]
    aliases = lights.keys() | covers.keys() | players.keys() | scripts.keys()
    if not aliases:
        raise validation.Invalid("each dashboard requires at least one target")
    if len(aliases) != len(lights) + len(covers) + len(players) + len(scripts):
        raise validation.Invalid("target aliases must be unique within a dashboard")
    spotify = parse_spotify(values.get("spotify"), players)
    library = None
    if music := values.get("music_library"):
        library = MusicLibraryConfig(**music)
        player = players.get(library.player)
        if player is None or player.provider != "music_assistant":
            raise validation.Invalid("music library requires a Music Assistant player")
        if any(
            key != library.player and other.entity_id == player.entity_id
            for key, other in players.items()
        ):
            raise validation.Invalid("the music library player must have one alias")
        if spotify and (spotify.player, spotify.username) != (
            library.player,
            library.username,
        ):
            raise validation.Invalid(
                "music library and Spotify presets must use the same player and user"
            )
    return Dashboard(
        values["title"],
        values["language"],
        values["access_mode"],
        {alias: Light(**light) for alias, light in lights.items()},
        {alias: Cover(**cover) for alias, cover in covers.items()},
        players,
        {alias: Script(script) for alias, script in scripts.items()},
        spotify,
        library,
        parse_kids(values["kids"], aliases, scripts, players, spotify)
        if "kids" in values
        else None,
    )


def parse_config(raw: object) -> Settings:
    """Validate the integration section and build immutable settings records."""
    if isinstance(raw, Settings):
        return raw
    values = _SETTINGS_SCHEMA(raw)
    if not values["allowed_networks"] or not values["allowed_origins"]:
        raise validation.Invalid(
            "allowed_networks and allowed_origins must be nonempty"
        )
    networks = tuple(values["allowed_networks"])
    origins = frozenset(values["allowed_origins"])
    dashboards = {
        dashboard_id: _dashboard(dashboard)
        for dashboard_id, dashboard in values["dashboards"].items()
    }
    if all(not origin.startswith("https://") for origin in origins) and any(
        dashboard.access_mode == "paired" for dashboard in dashboards.values()
    ):
        raise validation.Invalid("paired dashboards require at least one HTTPS origin")
    return Settings(networks, origins, dashboards)


CONFIG_SCHEMA = validation.Schema(
    {validation.Optional(DOMAIN): parse_config},
    extra=validation.ALLOW_EXTRA,
)
