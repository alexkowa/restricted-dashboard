"""Verify Music Assistant discovery and direct playback without live devices."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.media_player.const import MediaPlayerEntityFeature
from homeassistant.core import HomeAssistant

from custom_components.restricted_dashboard import music_library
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
        player_queues=SimpleNamespace(play_media=AsyncMock()),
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
