"""Verify Music Assistant discovery and direct playback without live devices."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.media_player.const import MediaPlayerEntityFeature
from homeassistant.core import HomeAssistant

from custom_components.restricted_dashboard import music_library, permissions
from custom_components.restricted_dashboard.actions import ActionError
from custom_components.restricted_dashboard.config import parse_config
from custom_components.restricted_dashboard.music_library import (
    MusicLibrary,
    async_music_accounts,
)

_ENTITY = "media_player.test_room"
_QUEUE_ID = "test-room"
_SPOTIFY = "spotify--authorized"
_OTHER = "spotify--different-account"
_PROFILE_ID = "scope-1"
_SEARCH = {"operation": "search", "query": "AC/DC"}
_SPOTIFY_PLAYLISTS = {"operation": "favorites", "media_type": "playlist"}
_QUEUE = {"operation": "queue"}


def _item(kind="track", provider=_SPOTIFY, item_id="A" * 22, title="Test title"):
    return SimpleNamespace(
        name=title,
        media_type=kind,
        available=True,
        item_id="42",
        provider="library",
        provider_mappings=[
            SimpleNamespace(
                available=True,
                provider_instance=provider,
                item_id=item_id,
            )
        ],
        artists=[SimpleNamespace(name="Test artist")],
        uri="http://test.invalid/private/path",
        token="secret",
    )


def _queue_row(item, row_id="current-internal-id", queue_id=_QUEUE_ID):
    return SimpleNamespace(
        queue_id=queue_id,
        queue_item_id=row_id,
        available=True,
        media_item=item,
        streamdetails="https://test.invalid/private-stream",
    )


def _dashboard(*, spotify=True, enabled=True):
    room = {
        "title": "Room",
        "players": {
            "speaker": {
                "provider": "music_assistant",
                "entity_id": _ENTITY,
                "actions": ["play"],
            }
        },
    }
    if enabled:
        room["music_library"] = {
            "player": "speaker",
            "username": "room_profile",
            "spotify": spotify,
        }
    return parse_config(
        {
            "allowed_networks": ["192.0.2.0/24"],
            "allowed_origins": ["https://home.test"],
            "dashboards": {"room": room},
        }
    ).dashboards["room"]


@pytest.fixture
async def site(monkeypatch, tmp_path):
    hass = HomeAssistant(str(tmp_path))
    hass.states.async_set(
        _ENTITY,
        "idle",
        {
            "mass_player_type": "player",
            "group_members": [],
            "active_queue": None,
            "supported_features": MediaPlayerEntityFeature.PLAY_MEDIA,
        },
    )
    registry = SimpleNamespace(unique_id=_QUEUE_ID)
    profile = SimpleNamespace(
        enabled=True,
        user_id=_PROFILE_ID,
        username="room_profile",
        player_filter=[_QUEUE_ID],
        provider_filter=[_SPOTIFY],
    )
    providers = [
        SimpleNamespace(
            domain="spotify", instance_id=key, type="music", available=True, name=label
        )
        for key, label in ((_SPOTIFY, "Approved source"), (_OTHER, "Other source"))
    ]
    providers.append(
        SimpleNamespace(
            domain="filesystem_local",
            instance_id="local-files",
            type="music",
            available=True,
            name="Local library",
        )
    )
    topology = {
        "player_id": _QUEUE_ID,
        "type": "player",
        "available": True,
        "group_members": [],
        "static_group_members": [],
        "synced_to": None,
        "active_group": None,
        "active_source": None,
    }
    client = SimpleNamespace(
        server_info=SimpleNamespace(schema_version=101),
        providers=providers,
        auth=SimpleNamespace(list_users=AsyncMock(return_value=[profile])),
        music=SimpleNamespace(
            search=AsyncMock(
                return_value=SimpleNamespace(
                    tracks=[_item(), _item(provider=_OTHER, title="Hidden track")],
                    albums=[],
                    playlists=[],
                )
            ),
            get_library_playlists=AsyncMock(
                return_value=[_item(kind="playlist", item_id=f"liked_songs-{_SPOTIFY}")]
            ),
            get_library_tracks=AsyncMock(return_value=[_item()]),
            verify_item_uri=AsyncMock(return_value=True),
        ),
        send_command=AsyncMock(return_value=topology),
        player_queues=SimpleNamespace(
            play_media=AsyncMock(),
            get_active_queue=AsyncMock(
                return_value=SimpleNamespace(
                    queue_id=_QUEUE_ID, available=True, current_item=_queue_row(_item())
                )
            ),
            get_queue_items=AsyncMock(
                return_value=[
                    _queue_row(_item()),
                    _queue_row(
                        _item(provider=_OTHER, title="Private track"), "private-id"
                    ),
                ]
            ),
        ),
    )
    monkeypatch.setattr(
        music_library, "music_assistant_target", lambda *_: (registry, client)
    )
    monkeypatch.setattr(music_library, "music_assistant_solo", lambda *_: True)
    clock = SimpleNamespace(value=0.0)

    return SimpleNamespace(
        hass=hass,
        client=client,
        profile=profile,
        topology=topology,
        lookup=MusicLibrary(clock=lambda: clock.value),
        clock=clock,
    )


async def _call(
    site, dashboard, payload, *, session="guest-one", authorize=lambda: True
):
    return await site.lookup.async_request(
        site.hass, dashboard, payload, session=session, authorize=authorize
    )


@pytest.fixture
def legacy_server(site, monkeypatch):
    site.client.server_info = SimpleNamespace(
        schema_version=65, server_version="2.10.16"
    )
    wire = {"tracks": [{"item_id": "42"}], "albums": [], "playlists": []}
    decoder = Mock(return_value=site.client.music.search.return_value)
    monkeypatch.setitem(
        sys.modules,
        "music_assistant_models.media_items",
        SimpleNamespace(SearchResults=SimpleNamespace(from_dict=decoder)),
    )

    def command(name, **kwargs):
        if name == "music/search":
            return wire
        assert name == "players/get"
        return site.topology

    site.client.send_command.side_effect = command
    return wire, decoder


@pytest.mark.parametrize("spotify", [True, False])
async def test_ma_21016_uses_scoped_search_and_favorites(site, legacy_server, spotify):
    wire, decoder = legacy_server
    room = _dashboard(spotify=spotify)
    assert await async_music_accounts(site.hass, _ENTITY, spotify=spotify) == {
        "room_profile": "Approved source"
    }

    [item] = (await _call(site, room, _SEARCH))["items"]
    assert item["id"].startswith("b-")
    assert item == {
        "id": item["id"],
        "title": "Test title",
        "artist": "Test artist",
        "type": "track",
    }
    site.client.send_command.assert_awaited_once_with(
        "music/search",
        search_query="AC DC",
        media_types=["track", "album", "playlist"],
        limit=12,
        user=_PROFILE_ID,
        providers=[_SPOTIFY] if spotify else ["library", _SPOTIFY],
    )
    decoder.assert_called_once_with(wire)
    site.client.music.search.assert_not_awaited()

    assert len((await _call(site, room, _SPOTIFY_PLAYLISTS))["items"]) == 1
    site.client.music.get_library_playlists.assert_awaited_once_with(
        favorite=None if spotify else True,
        limit=24,
        offset=0,
        provider=[_SPOTIFY],
        user=_PROFILE_ID,
    )
    for operation in ("play", "enqueue"):
        with pytest.raises(ActionError, match="invalid_request"):
            await _call(site, room, {"operation": operation, "item": item["id"]})
    site.client.music.verify_item_uri.assert_not_awaited()
    site.client.player_queues.play_media.assert_not_awaited()


async def test_ma_21016_blocks_existing_playback_tickets(site):
    room = _dashboard()
    [item] = (await _call(site, room, _SEARCH))["items"]
    site.client.server_info = SimpleNamespace(
        schema_version=65, server_version="2.10.16"
    )
    for operation in ("play", "enqueue"):
        with pytest.raises(ActionError, match="music_unavailable") as error:
            await _call(site, room, {"operation": operation, "item": item["id"]})
        assert error.value.status == 503
    site.client.send_command.assert_not_awaited()
    site.client.music.verify_item_uri.assert_not_awaited()
    site.client.player_queues.play_media.assert_not_awaited()


async def test_ma_21016_search_failure_has_no_unscoped_fallback(site, legacy_server):
    _, decoder = legacy_server
    site.client.send_command.side_effect = RuntimeError("Search rejected")
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, _dashboard(), _SEARCH)
    site.client.send_command.assert_awaited_once_with(
        "music/search",
        search_query="AC DC",
        media_types=["track", "album", "playlist"],
        limit=12,
        user=_PROFILE_ID,
        providers=[_SPOTIFY],
    )
    decoder.assert_not_called()
    site.client.music.search.assert_not_awaited()


async def test_search_projects_only_the_approved_source_and_plays_exact_item(site):
    room = _dashboard()
    answer = await _call(site, room, _SEARCH)
    [result] = answer["items"]
    assert result.keys() == {"id", "title", "artist", "type"}
    assert result["title"] == "Test title"
    assert result["artist"] == "Test artist"
    assert result["type"] == "track"
    assert (await _call(site, room, _SEARCH))["items"][0]["id"] == result["id"]
    rendered = json.dumps(answer)
    assert all(
        private not in rendered
        for private in (
            _SPOTIFY,
            _PROFILE_ID,
            "private/path",
            _ENTITY,
            "Hidden track",
            "secret",
        )
    )
    site.client.music.search.assert_awaited_with(
        search_query="AC DC",
        media_types=["track", "album", "playlist"],
        limit=12,
        user=_PROFILE_ID,
        providers=[_SPOTIFY],
    )
    assert await _call(site, room, {"operation": "play", "item": result["id"]}) == {}
    uri = f"{_SPOTIFY}://track/" + "A" * 22
    site.client.music.verify_item_uri.assert_awaited_once_with(
        uri=uri, user=_PROFILE_ID
    )
    site.client.send_command.assert_awaited_once_with(
        "players/get", player_id=_QUEUE_ID
    )
    site.client.player_queues.play_media.assert_awaited_once_with(
        _QUEUE_ID, media=uri, option="play", user=_PROFILE_ID
    )


async def test_spotify_playlists_include_synced_liked_songs_and_bound_paging(site):
    room = _dashboard()
    client = site.client.music
    page = [_item(kind="playlist", item_id=f"song-{i}") for i in range(24)]
    page[0] = _item(
        kind="playlist", item_id=f"liked_songs-{_SPOTIFY}", title="Liked Songs"
    )
    page[1] = _item(kind="playlist", provider=_OTHER, title="Another account playlist")
    client.get_library_playlists.return_value = page
    first = await _call(site, room, _SPOTIFY_PLAYLISTS)
    assert first["next_offset"] == 24
    assert len(first["items"]) == 23
    assert first["items"][0]["title"] == "Liked Songs"
    client.get_library_playlists.assert_awaited_once_with(
        favorite=None, limit=24, offset=0, provider=[_SPOTIFY], user=_PROFILE_ID
    )
    end = await _call(site, room, {**_SPOTIFY_PLAYLISTS, "offset": 10_000})
    assert "next_offset" not in end
    await _call(site, room, {"operation": "favorites", "media_type": "track"})
    client.get_library_tracks.assert_awaited_once_with(
        favorite=True, limit=24, offset=0, provider=[_SPOTIFY], user=_PROFILE_ID
    )


async def test_music_assistant_library_search_and_user_favorites(site):
    room = _dashboard(spotify=False)
    answer = await _call(site, room, _SEARCH)
    assert len(answer["items"]) == 1
    assert site.client.music.search.call_args.kwargs["providers"] == [
        "library",
        _SPOTIFY,
    ]
    await _call(site, room, _SPOTIFY_PLAYLISTS)
    assert site.client.music.get_library_playlists.call_args.kwargs["favorite"] is True
    await _call(site, room, {"operation": "play", "item": answer["items"][0]["id"]})
    assert (
        site.client.player_queues.play_media.call_args.kwargs["media"]
        == "library://track/42"
    )


@pytest.mark.parametrize(
    "change",
    [
        {"player_filter": []},
        {"player_filter": [_QUEUE_ID, "different-room"]},
        {"provider_filter": []},
        {"provider_filter": [_SPOTIFY, _OTHER]},
        {"provider_filter": [_SPOTIFY, "local-files"]},
        {"provider_filter": ["missing-provider"]},
        {"enabled": False},
    ],
)
async def test_profile_requires_one_player_and_one_spotify_account(site, change):
    assert await async_music_accounts(site.hass, _ENTITY, spotify=True) == {
        "room_profile": "Approved source"
    }
    for key, value in change.items():
        setattr(site.profile, key, value)
    assert await async_music_accounts(site.hass, _ENTITY, spotify=True) == {}
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, _dashboard(), _SEARCH)
    site.client.music.search.assert_not_awaited()


@pytest.mark.parametrize(
    "payload",
    [
        {**_SEARCH, "uri": "spotify:track:extra"},
        {"operation": "search", "query": "https://example.test/track/1"},
        {"operation": "search", "query": "/tmp/test.mp3"},
        {"operation": "search", "query": "spotify:track:bad"},
        {"operation": "search", "query": "M" * 81},
        {"operation": "search", "query": "M"},
        {"operation": "search", "query": "ab\ncd"},
        {"operation": "favorites", "media_type": "private_browse"},
        {**_SPOTIFY_PLAYLISTS, "offset": True},
        {**_SPOTIFY_PLAYLISTS, "offset": -1},
        {**_SPOTIFY_PLAYLISTS, "offset": 10_001},
        {"operation": "play", "item": "library://track/42"},
        {"operation": "enqueue", "item": "library://track/42"},
        {"operation": "enqueue", "item": "A" * 43, "queue_id": "another-room"},
        {**_QUEUE, "queue_id": "another-room"},
        {**_QUEUE, "offset": True},
        {**_QUEUE, "offset": -1},
        {**_QUEUE, "offset": 10_001},
    ],
)
async def test_request_rejects_raw_ids_links_or_unbounded_inputs(site, payload):
    with pytest.raises(ActionError, match="invalid_request"):
        await _call(site, _dashboard(), payload)
    site.client.auth.list_users.assert_not_awaited()


async def test_ticket_rejects_cross_dashboard_session_expiry_and_stale_topology(site):
    room = _dashboard()
    result = await _call(site, room, _SEARCH)
    play = {"operation": "play", "item": result["items"][0]["id"]}
    with pytest.raises(ActionError, match="music_item_expired"):
        await _call(site, room, play, session="other-browser")
    with pytest.raises(ActionError, match="music_item_expired"):
        await _call(site, _dashboard(), play)
    site.topology["group_members"] = [_QUEUE_ID, "another-room"]
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, room, play)
    site.topology["group_members"] = []
    site.clock.value = 600
    with pytest.raises(ActionError, match="music_item_expired"):
        await _call(site, room, play)
    site.client.player_queues.play_media.assert_not_awaited()


async def test_in_flight_revocation_and_failed_exact_lookup_prevent_play(site):
    room = _dashboard()
    result = await _call(site, room, _SEARCH)
    play = {"operation": "play", "item": result["items"][0]["id"]}
    site.client.music.verify_item_uri.return_value = False
    with pytest.raises(ActionError, match="music_item_expired"):
        await _call(site, room, play)
    authorized = True

    async def verify(**_):
        nonlocal authorized
        authorized = False
        return True

    site.client.music.verify_item_uri.side_effect = verify
    with pytest.raises(ActionError, match="pairing_required"):
        await _call(site, room, play, authorize=lambda: authorized)
    site.client.player_queues.play_media.assert_not_awaited()


async def test_discovery_checks_revoked_provider_access_after_search(site):
    async def search(**_):
        site.profile.provider_filter.clear()
        return SimpleNamespace(tracks=[_item()], albums=[], playlists=[])

    site.client.music.search.side_effect = search
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, _dashboard(), _SEARCH)


async def test_feature_rejects_old_server_and_dashboards_without_opt_in(site):
    room = _dashboard(enabled=False)
    with pytest.raises(ActionError, match="action_forbidden"):
        await _call(site, room, _SEARCH)
    site.client.server_info.schema_version = 100
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, _dashboard(), _SEARCH)
    site.client.auth.list_users.assert_not_awaited()


@pytest.mark.parametrize(
    ("schema", "version"),
    [(65, "2.10.15"), (65, None), (64, "2.10.16"), (66, "2.10.16")],
)
async def test_ma_21016_exception_requires_exact_version_and_schema(
    site, schema, version
):
    site.client.server_info = SimpleNamespace(
        schema_version=schema, server_version=version
    )
    assert await async_music_accounts(site.hass, _ENTITY, spotify=True) == {}
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, _dashboard(), _SEARCH)
    site.client.auth.list_users.assert_not_awaited()
    site.client.send_command.assert_not_awaited()
    site.client.music.search.assert_not_awaited()


async def test_ma_21016_still_requires_the_configured_profile(site, legacy_server):
    site.profile.username = "other_profile"
    assert await async_music_accounts(site.hass, _ENTITY, spotify=True) == {
        "other_profile": "Approved source"
    }
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, _dashboard(), _SEARCH)
    site.profile.player_filter = ["another-room"]
    assert await async_music_accounts(site.hass, _ENTITY, spotify=True) == {}
    site.client.send_command.assert_not_awaited()
    site.client.music.search.assert_not_awaited()


async def test_ma_21016_library_snapshot_disables_queue_and_playback(
    site, legacy_server, monkeypatch
):
    room = _dashboard()
    resolved = music_library.music_assistant_target(site.hass, _ENTITY)
    monkeypatch.setattr(permissions, "music_assistant_target", lambda *_: resolved)
    monkeypatch.setattr(permissions, "music_assistant_solo", lambda *_: True)

    assert permissions.state_snapshot(site.hass, room)["music_library"] == {
        "player": "speaker",
        "available": True,
        "spotify": True,
        "queue_supported": False,
        "playback_supported": False,
    }
    queues = site.client.player_queues
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, room, _QUEUE)
    queues.get_active_queue.assert_not_awaited()
    queues.get_queue_items.assert_not_awaited()
    site.client.send_command.assert_not_awaited()

    site.client.server_info.schema_version = 101
    current = permissions.state_snapshot(site.hass, room)["music_library"]
    assert current["queue_supported"] is True
    assert current["playback_supported"] is True


async def test_queue_is_observed_as_scoped_user_and_closed_to_playback(site):
    room = _dashboard()
    queues = site.client.player_queues
    foreign = _queue_row(_item(title="Other room"), "other-item-id", "other-room")
    queues.get_queue_items.return_value.append(foreign)
    answer = await _call(site, room, _QUEUE)
    [result] = answer["items"]
    assert answer.keys() == {"items"}
    assert result.keys() == {"id", "title", "artist", "type", "current"}
    assert result["current"] is True
    assert result["title"] == "Test title"
    assert result["id"].startswith("q-")
    rendered = json.dumps(answer)
    assert all(
        private not in rendered
        for private in (
            "Private track",
            "Other room",
            "current-internal-id",
            "private-stream",
            "private/path",
            _QUEUE_ID,
            _PROFILE_ID,
        )
    )
    queues.get_active_queue.assert_awaited_once_with(_QUEUE_ID, user=_PROFILE_ID)
    queues.get_queue_items.assert_awaited_once_with(
        _QUEUE_ID, limit=24, offset=0, user=_PROFILE_ID
    )
    site.client.send_command.assert_awaited_once_with(
        "players/get", player_id=_QUEUE_ID
    )
    assert (await _call(site, room, _QUEUE))["items"][0]["id"] == result["id"]
    assert (await _call(site, room, _QUEUE, session="other-browser"))["items"][0][
        "id"
    ] != result["id"]
    for operation in ("play", "enqueue"):
        with pytest.raises(ActionError, match="invalid_request"):
            await _call(site, room, {"operation": operation, "item": result["id"]})
    queues.play_media.assert_not_awaited()


async def test_queue_pagination_is_bounded_even_when_some_rows_are_hidden(site):
    room = _dashboard()
    queues = site.client.player_queues
    queues.get_queue_items.return_value = [
        _queue_row(_item(), f"track-{i}") for i in range(24)
    ]
    queues.get_queue_items.return_value[10] = _queue_row(
        _item(provider=_OTHER), "hidden-track"
    )
    response = await _call(site, room, {**_QUEUE, "offset": 24})
    assert response["next_offset"] == 48
    assert len(response["items"]) == 23
    queues.get_queue_items.assert_awaited_once_with(
        _QUEUE_ID, limit=24, offset=24, user=_PROFILE_ID
    )
    assert "next_offset" not in await _call(site, room, {**_QUEUE, "offset": 10_000})


async def test_queue_fails_closed_for_other_active_queue_and_grouping(site):
    room = _dashboard()
    queues = site.client.player_queues
    active = queues.get_active_queue.return_value
    active.queue_id = "other-room"
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, room, _QUEUE)
    queues.get_queue_items.assert_not_awaited()
    active.queue_id = _QUEUE_ID
    site.topology["synced_to"] = "other-room"
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, room, _QUEUE)

    site.topology["synced_to"] = None
    queues.get_active_queue.return_value = None
    queues.get_queue_items.reset_mock()
    assert await _call(site, room, _QUEUE) == {"items": []}
    queues.get_queue_items.assert_not_awaited()


async def test_queue_checks_revoked_provider_access_after_read(site):
    async def get_items(*_, **__):
        site.profile.provider_filter.clear()
        return [_queue_row(_item())]

    site.client.player_queues.get_queue_items.side_effect = get_items
    with pytest.raises(ActionError, match="music_unavailable"):
        await _call(site, _dashboard(), _QUEUE)


async def test_enqueue_uses_same_ticket_scope_and_exact_queue_as_play(site):
    room = _dashboard()
    search = await _call(site, room, _SEARCH)
    payload = {"operation": "enqueue", "item": search["items"][0]["id"]}
    with pytest.raises(ActionError, match="music_item_expired"):
        await _call(site, room, payload, session="other-browser")
    assert await _call(site, room, payload) == {}
    uri = f"{_SPOTIFY}://track/" + "A" * 22
    site.client.music.verify_item_uri.assert_awaited_once_with(
        uri=uri, user=_PROFILE_ID
    )
    site.client.send_command.assert_awaited_once_with(
        "players/get", player_id=_QUEUE_ID
    )
    site.client.player_queues.play_media.assert_awaited_once_with(
        _QUEUE_ID, media=uri, option="add", user=_PROFILE_ID
    )
