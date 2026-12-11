"""Verify dashboard-specific Spotify routing without a live streaming service."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import probatio as validation
import pytest
from homeassistant.components.media_player.const import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.restricted_dashboard.actions import (
    ActionError,
    async_execute_action,
)
from custom_components.restricted_dashboard.config import parse_config
from custom_components.restricted_dashboard.permissions import state_snapshot
from custom_components.restricted_dashboard.spotify import async_spotify_accounts

_ID = "X" * 22
_URI = f"spotify://playlist/{_ID}"
_PLAYER = "media_player.office"
_REQUEST = {"target": "speaker", "action": "play_spotify", "value": "selection"}


@pytest.fixture
def room():
    return {
        "title": "Room",
        "players": {
            "speaker": {
                "provider": "music_assistant",
                "entity_id": _PLAYER,
                "actions": ["play_spotify"],
            }
        },
        "spotify": {
            "username": "room_user",
            "player": "speaker",
            "presets": {"selection": {"title": "Listen", "uri": _URI}},
        },
    }


def _dashboard(room):
    return parse_config(
        {
            "allowed_networks": ["192.0.2.0/24"],
            "allowed_origins": ["https://example.test"],
            "dashboards": {"room": room},
        }
    ).dashboards["room"]


@pytest.mark.parametrize("kind", ["playlist", "track", "album"])
def test_spotify_share_links_are_normalized_and_tracking_is_discarded(room, kind):
    for uri in [
        f"spotify:{kind}:{_ID}",
        f"spotify://{kind}/{_ID}",
        f"https://open.spotify.com/{kind}/{_ID}",
        f"https://open.spotify.com/intl-de/{kind}/{_ID}?si=tracking_token",
    ]:
        room["spotify"]["presets"] = {"button": {"uri": uri}}
        preset = _dashboard(room).spotify.presets["button"]
        assert preset.title == "button"
        assert preset.uri == f"spotify://{kind}/{_ID}"


@pytest.mark.parametrize(
    "uri",
    [
        None,
        "search term",
        "library://playlist/123",
        f"spotify://artist/{_ID}",
        f"spotify:track:{_ID}0",
        _URI + "?username=other",
        _URI + "\n",
        f"https://open.spotify.com.example.test/track/{_ID}",
        f"https://open.spotify.com/album/{_ID}?si=x&extra=y",
    ],
)
def test_only_configured_spotify_items_are_permitted(room, uri):
    room["spotify"]["presets"]["selection"]["uri"] = uri
    with pytest.raises(validation.Invalid):
        _dashboard(room)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("player", "unlisted"),
        ("username", ""),
        ("username", " "),
        ("username", "account\nname"),
        ("username", None),
        ("presets", {}),
        ("presets", {"bad alias": {"uri": _URI}}),
        ("presets", {"choice": {"uri": _URI, "username": "other"}}),
        ("token", "do-not-store"),
    ],
)
def test_invalid_spotify_settings(room, field, value):
    room["spotify"][field] = value
    with pytest.raises(validation.Invalid):
        _dashboard(room)


def test_presets_require_one_explicitly_authorized_ma_player(room):
    player = room["players"]["speaker"]
    player["provider"] = "sonos"
    with pytest.raises(validation.Invalid):
        _dashboard(room)
    player["provider"] = "music_assistant"
    player["actions"] = ["play"]
    with pytest.raises(validation.Invalid):
        _dashboard(room)
    player["actions"] = ["play_spotify"]
    room["players"]["other"] = {**player, "entity_id": "media_player.other"}
    with pytest.raises(validation.Invalid):
        _dashboard(room)
    room["players"]["other"] = {**player, "actions": ["play"]}
    with pytest.raises(validation.Invalid):
        _dashboard(room)
    del room["spotify"]
    with pytest.raises(validation.Invalid):
        _dashboard(room)


def _user(username, source):
    return SimpleNamespace(
        username=username,
        user_id=f"id-{username}",
        enabled=True,
        player_filter=["office"],
        provider_filter=[source],
    )


@pytest.fixture
async def setup(tmp_path, monkeypatch):
    hass = HomeAssistant(str(tmp_path))
    hass.states.async_set(
        _PLAYER,
        "idle",
        {
            "mass_player_type": "player",
            "active_queue": None,
            "group_members": [],
            "supported_features": MediaPlayerEntityFeature.PLAY_MEDIA,
        },
    )
    player = {
        "player_id": "office",
        "type": "player",
        "available": True,
        "group_members": [],
        "static_group_members": [],
        "synced_to": None,
        "active_group": None,
        "active_source": None,
    }
    mass = SimpleNamespace(
        server_info=SimpleNamespace(schema_version=107),
        connection=SimpleNamespace(connected=True),
        players={"office": SimpleNamespace(**player)},
        send_command=AsyncMock(return_value=player),
        music=SimpleNamespace(verify_item_uri=AsyncMock(return_value=True)),
        auth=SimpleNamespace(
            list_users=AsyncMock(
                return_value=[
                    _user("room_user", "source_a"),
                    _user("other_user", "source_b"),
                ]
            )
        ),
        providers=[
            SimpleNamespace(
                domain="spotify",
                instance_id=f"source_{key}",
                name=f"Account {key}",
                available=True,
            )
            for key in ("a", "b")
        ],
    )
    registry = SimpleNamespace(
        platform="music_assistant",
        unique_id="office",
        disabled=False,
        config_entry_id="ma",
    )
    monkeypatch.setattr(
        er, "async_get", lambda _: SimpleNamespace(async_get={_PLAYER: registry}.get)
    )
    entry = SimpleNamespace(
        domain="music_assistant",
        state=ConfigEntryState.LOADED,
        runtime_data=SimpleNamespace(mass=mass),
    )
    monkeypatch.setattr(
        hass, "config_entries", SimpleNamespace(async_get_entry={"ma": entry}.get)
    )
    with patch.object(type(hass.services), "async_call", autospec=True) as call:
        yield hass, mass, call
    await hass.async_block_till_done()


async def test_same_speaker_and_alias_use_each_dashboards_private_account(room, setup):
    hass, mass, call = setup
    assert await async_spotify_accounts(hass, _PLAYER) == {
        "room_user": "Account a",
        "other_user": "Account b",
    }
    first = _dashboard(room)
    room["spotify"]["username"] = "other_user"
    second = _dashboard(room)
    for dashboard, username in [(first, "room_user"), (second, "other_user")]:
        state = state_snapshot(hass, dashboard)
        assert state["players"]["speaker"]["spotify_presets"] == {
            "selection": {"title": "Listen"}
        }
        for secret in (
            _PLAYER,
            "room_user",
            "other_user",
            "Account a",
            "source_b",
            _ID,
        ):
            assert secret not in json.dumps(state)
        await async_execute_action(hass, dashboard, _REQUEST)
        mass.music.verify_item_uri.assert_awaited_with(uri=_URI, user=username)
        call.assert_awaited_with(
            hass.services,
            "music_assistant",
            "play_media",
            {"entity_id": _PLAYER, "media_id": _URI, "username": username},
            blocking=True,
        )
    assert call.await_count == 2
    assert mass.auth.list_users.await_count == 3


async def test_library_favorite_uses_default_account_without_presets(room, setup):
    hass, mass, call = setup
    mass.providers.append(
        SimpleNamespace(
            domain="filesystem_local", instance_id="local", name="Files", available=True
        )
    )
    mass.auth.list_users.return_value[0].provider_filter.append("local")
    room["players"]["speaker"].update(
        actions=["play_favorite"],
        favorites={"button": {"media_content_type": "track", "media_content_id": "71"}},
    )
    del room["spotify"]["presets"]
    await async_execute_action(
        hass,
        _dashboard(room),
        {"target": "speaker", "action": "play_favorite", "value": "button"},
    )
    mass.music.verify_item_uri.assert_awaited_once_with(
        uri="library://track/71", user="room_user"
    )
    assert call.await_args.args[-1] == {
        "entity_id": _PLAYER,
        "media_id": "library://track/71",
        "username": "room_user",
    }


async def test_guest_cannot_supply_an_account_source_or_media_id(room, setup):
    hass, mass, call = setup
    dashboard = _dashboard(room)
    for edit in [
        {"username": "other_user"},
        {"media_id": _URI},
        {"target": "other"},
        {"value": "unlisted"},
        {"value": _URI},
        {"value": {"source": "other"}},
    ]:
        with pytest.raises(ActionError):
            await async_execute_action(hass, dashboard, _REQUEST | edit)
    mass.auth.list_users.assert_not_awaited()
    call.assert_not_awaited()


@pytest.mark.parametrize(
    "issue",
    [
        "unknown",
        "disabled",
        "wrong_player",
        "unrestricted",
        "multiple",
        "multiple_offline",
        "unknown_source",
        "other_provider",
        "offline",
        "collision",
        "permission",
        "legacy",
    ],
)
async def test_no_fallback_to_another_account(room, setup, issue):
    hass, mass, call = setup
    user, other = mass.auth.list_users.return_value
    match issue:
        case "unknown":
            user.username = "renamed"
        case "disabled":
            user.enabled = False
        case "wrong_player":
            user.player_filter = ["bedroom"]
        case "unrestricted":
            user.provider_filter = []
        case "multiple":
            user.provider_filter.append("source_b")
        case "multiple_offline":
            user.provider_filter.append("source_b")
            mass.providers[1].available = False
        case "unknown_source":
            user.provider_filter.append("missing")
        case "other_provider":
            mass.providers[0].domain = "other"
        case "offline":
            mass.providers[0].available = False
        case "collision":
            other.user_id = user.username
        case "permission":
            mass.auth.list_users.side_effect = PermissionError
        case "legacy":
            mass.server_info.schema_version = 34
    assert "room_user" not in await async_spotify_accounts(hass, _PLAYER)
    with pytest.raises(ActionError):
        await async_execute_action(hass, _dashboard(room), _REQUEST)
    mass.music.verify_item_uri.assert_not_awaited()
    call.assert_not_awaited()


async def test_lookup_rechecks_player_if_it_joins_a_group_during_discovery(setup):
    hass, mass, _ = setup

    async def regroup():
        mass.players["office"].group_members = ["office", "bedroom"]
        return mass.auth.list_users.return_value

    mass.auth.list_users.side_effect = regroup
    assert await async_spotify_accounts(hass, _PLAYER) == {}
    mass.auth.list_users.assert_awaited_once()


async def test_refuse_unverified_uri_group_changes_and_revoked_access(room, setup):
    hass, mass, call = setup
    dashboard = _dashboard(room)
    mass.music.verify_item_uri.return_value = False
    with pytest.raises(ActionError):
        await async_execute_action(hass, dashboard, _REQUEST)
    mass.music.verify_item_uri.return_value = True
    with pytest.raises(ActionError):
        await async_execute_action(hass, dashboard, _REQUEST, authorize=lambda: False)
    mass.send_command.return_value["group_members"] = ["office", "other"]
    with pytest.raises(ActionError):
        await async_execute_action(hass, dashboard, _REQUEST)
    call.assert_not_awaited()
