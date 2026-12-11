"""Verify dashboard configuration, projection, and approved service calls."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components.cover.const import CoverEntityFeature
from homeassistant.components.media_player.const import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.restricted_dashboard.actions import (
    ActionError,
    async_execute_action,
)
from custom_components.restricted_dashboard.config import (
    CONFIG_SCHEMA,
    normalize_origin,
    parse_config,
    validation,
)
from custom_components.restricted_dashboard.permissions import state_snapshot

_UID = "RINCON_00000000000101400"
_PLAYER = "media_player.room"


@pytest.fixture
def yaml_settings():
    return {
        "allowed_networks": ["192.0.2.0/24", "2001:db8::/32"],
        "allowed_origins": ["HTTPS://Example.Test:443", "http://[2001:0db8::1]:8123"],
        "dashboards": {
            "room": {
                "title": "Room",
                "lights": {
                    "lamp": {
                        "entity_id": "light.room",
                        "actions": ["turn_on", "set_brightness"],
                    }
                },
                "players": {
                    "speaker": {
                        "entity_id": _PLAYER,
                        "actions": ["play", "volume_set", "play_favorite"],
                        "max_volume": 0.30,
                        "favorites": {"radio": {"media_content_id": "FV:2/31"}},
                    }
                },
                "scripts": {"bedtime": "script.room"},
            },
            "other-room": {
                "title": "Other room",
                "lights": {
                    "only_here": {"entity_id": "light.other", "actions": ["turn_on"]}
                },
            },
        },
    }


@pytest.fixture
def dashboard(yaml_settings):
    return parse_config(yaml_settings).dashboards["room"]


@pytest.fixture
async def core(tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    await er.async_load(hass, load_empty=True)
    yield hass
    await hass.async_block_till_done()


def _set_player(hass, members, *, features=None):
    if features is None:
        features = (
            MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PLAY_MEDIA
            | MediaPlayerEntityFeature.VOLUME_SET
        )
    hass.states.async_set(
        _PLAYER,
        "playing",
        {
            "group_members": members,
            "supported_features": features,
            "volume_level": 0.50,
            "media_title": "<script>title</script>",
            "media_artist": "Test",
            "media_content_id": "https://private.example.test/secret",
            "entity_picture": "http://private.example.test/art.jpg",
        },
    )


def test_config_accepts_both_families_and_applies_paired_default(yaml_settings):
    validated = CONFIG_SCHEMA({"restricted_dashboard": yaml_settings, "http": {}})
    settings = parse_config(validated["restricted_dashboard"])
    assert tuple(network.version for network in settings.allowed_networks) == (4, 6)
    assert settings.allowed_origins == {
        "https://example.test",
        "http://[2001:db8::1]:8123",
    }
    assert settings.dashboards["room"].access_mode == "paired"
    assert settings.dashboards["other-room"].language == "en"
    assert settings.dashboards["room"].players["speaker"].provider == "sonos"


def test_empty_dashboard_map_supports_editor_setup(yaml_settings):
    yaml_settings["dashboards"] = {}
    assert parse_config(yaml_settings).dashboards == {}
    for key in ("allowed_networks", "allowed_origins"):
        with pytest.raises(validation.Invalid):
            parse_config({**yaml_settings, key: []})


@pytest.mark.parametrize(
    "value",
    [
        "https://user@example.test",
        "https://*.example.test",
        "https://example.test/",
        "https://example.test?test",
        "https://example.test:0",
        "https://example.test:65536",
        "https://127.1",
        "https://0x7f000001",
        "https://[fe80::1%25en0]",
        "null",
    ],
)
def test_invalid_origins(value):
    with pytest.raises(ValueError):
        normalize_origin(value)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("entity_id", "switch.room"),
        ("entity_id", "media_player.room,media_player.other"),
        ("provider", "cast"),
        ("provider", "music_assistant"),  # Sonos favorite
        ("actions", ["play", "join"]),
        ("actions", ["play", "play"]),
        ("max_volume", True),
        ("max_volume", float("nan")),
        ("max_volume", 0.309),
        ("max_volume", 1.1),
        ("favorites", {"radio": {"media_content_id": "https://example.test/feed"}}),
        (
            "favorites",
            {"radio": {"media_content_id": "FV:2/31", "media_content_type": "music"}},
        ),
    ],
)
def test_invalid_player_configuration(yaml_settings, field, value):
    yaml_settings["dashboards"]["room"]["players"]["speaker"][field] = value
    with pytest.raises(validation.Invalid):
        parse_config(yaml_settings)


def test_alias_collisions_and_invalid_cidr(yaml_settings):
    room = yaml_settings["dashboards"]["room"]
    room["scripts"]["lamp"] = "script.other"
    with pytest.raises(validation.Invalid):
        parse_config(yaml_settings)
    del room["scripts"]["lamp"]
    yaml_settings["allowed_networks"] = ["192.0.2.1/24"]
    with pytest.raises(validation.Invalid):
        parse_config(yaml_settings)


async def test_exact_service_payloads_and_state_projection(
    core, dashboard, monkeypatch
):
    _set_player(core, [_PLAYER])
    core.states.async_set(
        "light.room", "on", {"brightness": 128, "supported_color_modes": ["rgb"]}
    )
    core.states.async_set("light.other", "on", {"unrelated_secret": "do not expose"})
    core.states.async_set("script.room", "off")
    registry = SimpleNamespace(
        platform="sonos", disabled=False, unique_id=_UID, config_entry_id="config-entry"
    )
    monkeypatch.setattr(
        er, "async_get", lambda _hass: SimpleNamespace(async_get=lambda _: registry)
    )
    topology = Mock(
        return_value={
            "CurrentZoneGroupID": f"{_UID}:0",
            "CurrentZonePlayerUUIDsInGroup": _UID,
        }
    )
    speaker = SimpleNamespace(
        uid=_UID,
        available=True,
        coordinator=None,
        soco=SimpleNamespace(
            zoneGroupTopology=SimpleNamespace(GetZoneGroupAttributes=topology)
        ),
    )
    entry = SimpleNamespace(
        domain="sonos",
        state=ConfigEntryState.LOADED,
        runtime_data=SimpleNamespace(unique_id_speaker_mappings={_UID: speaker}),
    )
    monkeypatch.setattr(
        core, "config_entries", SimpleNamespace(async_get_entry=lambda _: entry)
    )
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        await async_execute_action(
            core, dashboard, {"target": "lamp", "action": "set_brightness", "value": 55}
        )
        await async_execute_action(
            core,
            dashboard,
            {"target": "speaker", "action": "volume_set", "value": 0.25},
        )
        await async_execute_action(
            core,
            dashboard,
            {"target": "speaker", "action": "play_favorite", "value": "radio"},
        )
        await async_execute_action(
            core, dashboard, {"target": "bedtime", "action": "run"}
        )
    topology.assert_called_once_with([], timeout=2, cache_timeout=0)
    assert [call.args[1:] for call in call.await_args_list] == [
        ("light", "turn_on", {"entity_id": "light.room", "brightness_pct": 55}),
        ("media_player", "volume_set", {"entity_id": _PLAYER, "volume_level": 0.25}),
        (
            "media_player",
            "play_media",
            {
                "entity_id": _PLAYER,
                "media_content_type": "favorite_item_id",
                "media_content_id": "FV:2/31",
            },
        ),
        ("script", "turn_on", {"entity_id": "script.room"}),
    ]
    assert all(call.kwargs == {"blocking": True} for call in call.await_args_list)

    snapshot = state_snapshot(core, dashboard)
    assert snapshot["lights"]["lamp"]["brightness"] == 50
    assert snapshot["players"]["speaker"]["title"] == "<script>title</script>"
    assert snapshot["players"]["speaker"]["favorites"] == {"radio": {"title": "radio"}}
    serialized = json.dumps(snapshot)
    for private in (
        _PLAYER,
        "FV:2/31",
        "private.example",
        "unrelated_secret",
        "light.other",
    ):
        assert private not in serialized

    topology.reset_mock()

    def revoked():
        topology.assert_called_once()
        return False

    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError, match="pairing_required"):
            await async_execute_action(
                core,
                dashboard,
                {"target": "speaker", "action": "play"},
                authorize=revoked,
            )
        call.assert_not_awaited()

    topology.return_value["CurrentZonePlayerUUIDsInGroup"] = f"{_UID},UNDISCOVERED"
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError, match="player_grouped"):
            await async_execute_action(
                core, dashboard, {"target": "speaker", "action": "play"}
            )
        call.assert_not_awaited()


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"target": "only_here", "action": "turn_on"}, 403),
        ({"target": "lamp", "action": "turn_off"}, 403),
        ({"target": "lamp", "action": "turn_on", "entity_id": "light.other"}, 400),
        ({"target": "lamp", "action": "light.turn_on"}, 400),
        ({"target": "bedtime", "action": "run", "value": {"variable": "test"}}, 400),
        ({"target": "lamp", "action": "set_brightness", "value": -1}, 400),
        ({"target": "lamp", "action": "set_brightness", "value": 101}, 400),
        ({"target": "lamp", "action": "set_brightness", "value": float("inf")}, 400),
        ({"target": "speaker", "action": "volume_set", "value": False}, 400),
        ({"target": "speaker", "action": "volume_set", "value": float("nan")}, 400),
        ({"target": "speaker", "action": "volume_set", "value": 0.31}, 400),
        (
            {"target": "speaker", "action": "play_favorite", "value": "other-favorite"},
            403,
        ),
        ({"target": "lamp", "action": "turn_on"}, 503),
    ],
)
async def test_denials_never_call_service(core, dashboard, payload, status):
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError) as error:
            await async_execute_action(core, dashboard, payload)
        assert error.value.status == status
        call.assert_not_awaited()


@pytest.mark.parametrize(
    "members", [None, [], ["media_player.other"], [_PLAYER, "media_player.other"]]
)
async def test_grouped_and_uncertain_players_do_not_expose_coordinator_state(
    core, dashboard, members
):
    er.async_get(core).async_get_or_create(
        "media_player", "sonos", _UID, suggested_object_id="room"
    )
    _set_player(core, members)
    state = state_snapshot(core, dashboard)["players"]["speaker"]
    assert state["playback_state"] is state["title"] is state["artist"] is None
    assert state["actions"] == ["volume_set"]
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError, match="player_grouped"):
            await async_execute_action(
                core, dashboard, {"target": "speaker", "action": "play"}
            )
        call.assert_not_awaited()


async def test_entity_platform_and_supported_features_are_checked(core, dashboard):
    er.async_get(core).async_get_or_create(
        "media_player", "other", _UID, suggested_object_id="room"
    )
    _set_player(core, [_PLAYER])
    assert not state_snapshot(core, dashboard)["players"]["speaker"]["available"]
    core.states.async_set("light.room", "on", {"supported_color_modes": ["onoff"]})
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError, match="action_unsupported"):
            await async_execute_action(
                core,
                dashboard,
                {"target": "lamp", "action": "set_brightness", "value": 30},
            )
        call.assert_not_awaited()


@pytest.fixture
def shades(yaml_settings):
    yaml_settings["dashboards"]["room"] = {
        "title": "Room",
        "covers": {
            "shade": {
                "entity_id": "cover.room",
                "actions": [
                    "open_cover",
                    "close_cover",
                    "stop_cover",
                    "set_cover_position",
                ],
            }
        },
    }
    return parse_config(yaml_settings).dashboards["room"]


@pytest.mark.parametrize(
    "cover",
    [
        {"entity_id": "switch.room", "actions": ["open_cover"]},
        {"entity_id": "cover.room", "actions": ["open_cover_tilt"]},
        {"entity_id": "cover.room", "actions": ["toggle"]},
        {"entity_id": "cover.room", "actions": ["stop_cover"], "speed": "slow"},
    ],
)
def test_invalid_cover_configuration(yaml_settings, cover):
    yaml_settings["dashboards"]["room"]["covers"] = {"shade": cover}
    with pytest.raises(validation.Invalid):
        parse_config(yaml_settings)


async def test_overkiz_shade_state_and_service_mapping(core, shades):
    er.async_get(core).async_get_or_create(
        "cover",
        "overkiz",
        "example",
        suggested_object_id="room",
        original_device_class="shutter",
    )
    core.states.async_set(
        "cover.room",
        "closing",
        {
            "current_position": 74,
            "supported_features": (
                CoverEntityFeature.OPEN
                | CoverEntityFeature.CLOSE
                | CoverEntityFeature.SET_POSITION
                | CoverEntityFeature.STOP
            ),
            "device_url": "private",
        },
    )
    snapshot = state_snapshot(core, shades)
    state = snapshot["covers"]["shade"]
    assert state["state"] == "closing" and state["position"] == 74
    assert state["available"] and state["actions"] == list(
        shades.covers["shade"].actions
    )
    assert "private" not in json.dumps(snapshot)
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        for action in ("open_cover", "close_cover", "stop_cover"):
            await async_execute_action(
                core, shades, {"target": "shade", "action": action}
            )
            call.assert_awaited_with(
                core.services,
                "cover",
                action,
                {"entity_id": "cover.room"},
                blocking=True,
            )
        for position in (0, 37, 100):
            await async_execute_action(
                core,
                shades,
                {"target": "shade", "action": "set_cover_position", "value": position},
            )
            call.assert_awaited_with(
                core.services,
                "cover",
                "set_cover_position",
                {"entity_id": "cover.room", "position": position},
                blocking=True,
            )
        assert call.await_count == 6


@pytest.mark.parametrize(
    ("platform", "device_class"),
    [
        ("other", "shutter"),
        ("overkiz", "garage"),
        ("overkiz", "window"),
        ("overkiz", "gate"),
        ("overkiz", None),
    ],
)
async def test_unapproved_cover_class_cannot_be_overridden_by_state(
    core, shades, platform, device_class
):
    er.async_get(core).async_get_or_create(
        "cover",
        platform,
        "example",
        suggested_object_id="room",
        original_device_class=device_class,
    )
    core.states.async_set(
        "cover.room",
        "open",
        {"device_class": "shade", "current_position": 99, "supported_features": 15},
    )
    state = state_snapshot(core, shades)["covers"]["shade"]
    assert not state["available"] and not state["actions"]
    assert state["state"] is None and state["position"] is None
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError, match="target_unavailable"):
            await async_execute_action(
                core, shades, {"target": "shade", "action": "open_cover"}
            )
        call.assert_not_awaited()


async def test_cover_feature_and_position_validation(core, shades):
    er.async_get(core).async_get_or_create(
        "cover",
        "overkiz",
        "example",
        suggested_object_id="room",
        original_device_class="blind",
    )
    core.states.async_set(
        "cover.room",
        "open",
        {
            "supported_features": CoverEntityFeature.SET_POSITION,
            "current_position": 255,
        },
    )
    state = state_snapshot(core, shades)["covers"]["shade"]
    assert state["actions"] == ["set_cover_position"] and state["position"] is None
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        request = {"target": "shade", "action": "set_cover_position"}
        for value in (None, True, 1.0, -1, 101, "20", {"position": 36}):
            with pytest.raises(ActionError, match="invalid_action"):
                await async_execute_action(core, shades, {**request, "value": value})
        with pytest.raises(ActionError, match="action_unsupported"):
            await async_execute_action(
                core, shades, {"target": "shade", "action": "open_cover"}
            )
        call.assert_not_awaited()


@pytest.fixture
def music_settings(yaml_settings):
    speaker = yaml_settings["dashboards"]["room"]["players"]["speaker"]
    speaker["provider"] = "music_assistant"
    speaker["favorites"] = {
        "mix": {
            "media_content_type": "playlist",
            "media_content_id": "123",
            "title": "Mix",
        }
    }
    return yaml_settings


@pytest.mark.parametrize(
    ("media_type", "identifier"),
    [
        ("track", 123),
        ("track", "-1"),
        ("track", "0"),
        ("track", "01"),
        ("radio", "https://example.test/stream"),
        ("radio", "../stream"),
        ("playlist", "library://playlist/123"),
        ("genre", "123"),
        ("music", "123"),
        ("favorite_item_id", "FV:2/12"),
    ],
)
def test_invalid_library_favorite(music_settings, media_type, identifier):
    speaker = music_settings["dashboards"]["room"]["players"]["speaker"]
    speaker["favorites"]["mix"].update(
        media_content_type=media_type, media_content_id=identifier
    )
    with pytest.raises(validation.Invalid):
        parse_config(music_settings)


@pytest.fixture
def music(core, monkeypatch, music_settings):
    dashboard = parse_config(music_settings).dashboards["room"]
    registry = SimpleNamespace(
        platform="music_assistant",
        disabled=False,
        unique_id="speaker-id",
        config_entry_id="config-entry",
    )
    monkeypatch.setattr(
        er, "async_get", lambda _hass: SimpleNamespace(async_get=lambda _: registry)
    )
    player = SimpleNamespace(
        player_id=registry.unique_id,
        type="player",
        available=True,
        group_members=[],
        static_group_members=[],
        volume_control="native",
        synced_to=None,
        active_group=None,
        active_source=registry.unique_id,
    )
    mass = SimpleNamespace(
        players={"speaker-id": player},
        connection=SimpleNamespace(connected=True),
        music=SimpleNamespace(verify_item_uri=AsyncMock(return_value=True)),
        send_command=AsyncMock(return_value=vars(player).copy()),
    )
    entry = SimpleNamespace(
        domain="music_assistant",
        state=ConfigEntryState.LOADED,
        runtime_data=SimpleNamespace(mass=mass),
    )
    monkeypatch.setattr(
        core, "config_entries", SimpleNamespace(async_get_entry=lambda _: entry)
    )
    core.states.async_set(
        _PLAYER,
        "playing",
        {
            "mass_player_type": "player",
            "group_members": [],
            "active_queue": registry.unique_id,
            "media_title": "Track",
            "volume_level": 0.21,
            "supported_features": (
                MediaPlayerEntityFeature.PLAY
                | MediaPlayerEntityFeature.PLAY_MEDIA
                | MediaPlayerEntityFeature.VOLUME_SET
            ),
        },
    )
    return dashboard, mass


async def test_music_assistant_scoped_calls(core, music):
    dashboard, mass = music
    state = state_snapshot(core, dashboard)["players"]["speaker"]
    assert state["provider"] == "music_assistant"
    assert state["actions"] == ["play", "volume_set", "play_favorite"]
    assert state["title"] == "Track" and state["volume"] == 0.21
    assert state["favorites"] == {"mix": {"title": "Mix"}}
    assert "123" not in json.dumps(state) and "speaker-id" not in json.dumps(state)
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        await async_execute_action(
            core, dashboard, {"target": "speaker", "action": "play"}
        )
        await async_execute_action(
            core,
            dashboard,
            {"target": "speaker", "action": "volume_set", "value": 0.30},
        )
        await async_execute_action(
            core,
            dashboard,
            {"target": "speaker", "action": "play_favorite", "value": "mix"},
        )
        assert [c.args[1:] for c in call.await_args_list] == [
            ("media_player", "media_play", {"entity_id": _PLAYER}),
            ("media_player", "volume_set", {"entity_id": _PLAYER, "volume_level": 0.3}),
            (
                "music_assistant",
                "play_media",
                {"entity_id": _PLAYER, "media_id": "library://playlist/123"},
            ),
        ]
    mass.music.verify_item_uri.assert_awaited_once_with(
        uri="library://playlist/123", user=None
    )
    assert mass.send_command.await_count == 3
    mass.send_command.assert_awaited_with("players/get", player_id="speaker-id")


@pytest.mark.parametrize(
    "change",
    [
        {"type": "group"},
        {"group_members": ["speaker-id", "hidden"]},
        {"static_group_members": ["hidden"]},
        {"active_group": "other"},
        {"synced_to": "other"},
        {"active_source": "other"},
        {"player_id": "other"},
        {"available": False},
    ],
)
async def test_music_assistant_unverified_routing_is_blocked(core, music, change):
    dashboard, mass = music
    mass.send_command.return_value.update(change)
    request = {"target": "speaker", "action": "volume_set", "value": 0.2}
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError, match="action_failed"):
            await async_execute_action(core, dashboard, request)
        vars(mass.players["speaker-id"]).update(change)
        state = state_snapshot(core, dashboard)["players"]["speaker"]
        assert not state["available"] and not state["actions"]
        assert state["title"] is state["volume"] is None
        with pytest.raises(ActionError, match="target_unavailable"):
            await async_execute_action(core, dashboard, request)
        call.assert_not_awaited()


async def test_music_assistant_denials_and_post_await_checks(core, music):
    dashboard, mass = music
    request = {"target": "speaker", "action": "play_favorite", "value": "mix"}
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        for value in ("not-a-preset", "spotify://track/test", "library://playlist/456"):
            with pytest.raises(ActionError):
                await async_execute_action(core, dashboard, {**request, "value": value})
        with pytest.raises(ActionError, match="invalid_action"):
            await async_execute_action(
                core,
                dashboard,
                {"target": "speaker", "action": "volume_set", "value": 0.31},
            )
        mass.music.verify_item_uri.assert_not_awaited()
        mass.music.verify_item_uri.return_value = False
        with pytest.raises(ActionError, match="action_failed"):
            await async_execute_action(core, dashboard, request)
        mass.send_command.assert_not_awaited()
        mass.music.verify_item_uri.return_value = True
        with pytest.raises(ActionError, match="pairing_required"):
            await async_execute_action(
                core, dashboard, request, authorize=lambda: False
            )
        del mass.send_command.return_value["synced_to"]
        with pytest.raises(ActionError, match="action_failed"):
            await async_execute_action(core, dashboard, request)
        mass.send_command.side_effect = TimeoutError()
        with pytest.raises(ActionError, match="action_failed"):
            await async_execute_action(core, dashboard, request)

        def detach(*args, **kwargs):
            mass.connection.connected = False
            return vars(mass.players["speaker-id"])

        mass.send_command.side_effect = detach
        with pytest.raises(ActionError, match="action_failed"):
            await async_execute_action(core, dashboard, request)
        call.assert_not_awaited()


async def test_music_assistant_external_volume_redirect_disables_only_volume(
    core, music
):
    dashboard, mass = music
    request = {"target": "speaker", "action": "volume_set", "value": 0.2}
    mass.send_command.return_value["volume_control"] = "external"
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError, match="action_failed"):
            await async_execute_action(core, dashboard, request)
        mass.players["speaker-id"].volume_control = "external"
        state = state_snapshot(core, dashboard)["players"]["speaker"]
        assert state["actions"] == ["play", "play_favorite"]
        assert state["volume"] is None
        with pytest.raises(ActionError, match="action_unsupported"):
            await async_execute_action(core, dashboard, request)
        call.assert_not_awaited()


@pytest.mark.parametrize(
    "attributes",
    [
        {"mass_player_type": "group"},
        {"group_members": [_PLAYER, "media_player.other"]},
        {"group_members": None},
        {"active_queue": "other"},
    ],
)
async def test_music_assistant_rechecks_ha_route_after_verification(
    core, music, attributes
):
    dashboard, mass = music

    def regroup(*args, **kwargs):
        state = core.states.get(_PLAYER)
        core.states.async_set(_PLAYER, state.state, {**state.attributes, **attributes})
        return vars(mass.players["speaker-id"])

    mass.send_command.side_effect = regroup
    with patch.object(type(core.services), "async_call", autospec=True) as call:
        with pytest.raises(ActionError, match="target_unavailable"):
            await async_execute_action(
                core, dashboard, {"target": "speaker", "action": "play"}
            )
        call.assert_not_awaited()
    state = state_snapshot(core, dashboard)["players"]["speaker"]
    assert not state["actions"] and state["title"] is None
