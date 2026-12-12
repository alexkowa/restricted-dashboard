"""Exercise the dashboard through Core's real HTTP routing and HA authentication."""

import asyncio
import ipaddress
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest
from aiohttp import CookieJar, TCPConnector, web
from aiohttp.test_utils import TestClient, TestServer
from aiohttp.web_request import Request
from aiohttp.web_response import Response
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from homeassistant.auth import auth_manager_from_config
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.components.frontend import DATA_PANELS
from homeassistant.components.http.server import HomeAssistantHTTP
from homeassistant.config_entries import SOURCE_USER, ConfigEntries, ConfigEntry
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.http import HomeAssistantView
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from custom_components import restricted_dashboard
from custom_components.restricted_dashboard import views
from custom_components.restricted_dashboard.auth import CredentialStore
from custom_components.restricted_dashboard.config import parse_config, validation
from custom_components.restricted_dashboard.const import (
    API_PATH,
    CSRF_HEADER,
    DOMAIN,
    PAIR_LIFETIME,
    SESSION_COOKIE,
    SESSION_LIFETIME,
)
from custom_components.restricted_dashboard.editor import DashboardEditor

_HTTP_ORIGIN = "http://dashboard.example:8123"
_TLS_ORIGIN = "https://dashboard.example:8123"
_ALTERNATE_ORIGIN = "https://alternate.example:8123"
_OTHER_ORIGIN = "https://other.example:8123"
_LAMP = {"target": "lamp", "action": "set_brightness", "value": 55}
_EDITOR_PATH = f"{API_PATH}/admin/config"


@dataclass
class Clock:
    """Test clock for expiry and rate limiting."""

    now: float = 0

    def __call__(self) -> float:
        return self.now


@dataclass
class DashboardServer:
    """Local aiohttp server with the real Core HTTP application."""

    hass: HomeAssistant
    client: TestClient
    origin: str
    admin_token: str
    user_token: str
    clock: Clock
    service_calls: list[dict]

    async def get(self, dashboard: str, **headers):
        return await self.client.get(f"{API_PATH}/{dashboard}/state", headers=headers)

    async def post(
        self, dashboard: str, route: str, payload=None, *, csrf=None, **headers
    ):
        headers.setdefault("Origin", self.origin)
        if csrf is not None:
            headers[CSRF_HEADER] = csrf
        return await self.client.post(
            f"{API_PATH}/{dashboard}/{route}",
            json={} if payload is None else payload,
            headers=headers,
        )

    async def issue(self, dashboard="room") -> str:
        response = await self.post(
            dashboard, "admin/pair", Authorization=f"Bearer {self.admin_token}"
        )
        assert response.status == 200, await response.text()
        payload = await response.json()
        assert payload["expires_in"] == PAIR_LIFETIME
        return payload["code"]

    async def pair(self, dashboard="room", code=None):
        response = await self.get(dashboard)
        assert response.status == 401, await response.text()
        csrf = (await response.json())["csrf_token"]
        if code is None:
            code = await self.issue(dashboard)
        return await self.post(dashboard, "pair", {"code": code}, csrf=csrf)

    async def csrf(self, dashboard="room") -> str:
        response = await self.get(dashboard)
        assert response.status == 200, await response.text()
        return (await response.json())["csrf_token"]

    async def editor_snapshot(self) -> dict:
        response = await self.client.get(
            _EDITOR_PATH, headers={"Authorization": f"Bearer {self.admin_token}"}
        )
        assert response.status == 200, await response.text()
        assert response.headers["Cache-Control"] == "no-store"
        return await response.json()

    async def edit(self, snapshot, operation, dashboard_id, dashboard=None):
        body = {
            "revision": snapshot["revision"],
            "operation": operation,
            "dashboard_id": dashboard_id,
        }
        if dashboard is not None:
            body["dashboard"] = dashboard
        return await self.post(
            "admin", "config", body, Authorization=f"Bearer {self.admin_token}"
        )


def _server_config():
    return {
        "allowed_networks": ["127.0.0.0/8", "::1/128"],
        "allowed_origins": [_HTTP_ORIGIN, _TLS_ORIGIN, _ALTERNATE_ORIGIN],
        "dashboards": {
            name: {
                "title": f"Private {name}",
                "language": "de" if name == "room" else "en",
                "lights": {
                    "lamp": {
                        "entity_id": f"light.{name}",
                        "actions": ["turn_on", "set_brightness"],
                    }
                },
                **({"access_mode": "local_only"} if name == "guest" else {}),
            }
            for name in ("room", "other", "guest")
        },
    }


@pytest.fixture
def tls_context(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, "dashboard.example")]
    )
    now = dt_util.utcnow()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context


@pytest.fixture
async def dashboard_server(
    request, tmp_path, monkeypatch, tls_context
) -> AsyncIterator[DashboardServer]:
    mode = getattr(request, "param", "tls")
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    dr.async_setup(hass)
    await dr.async_load(hass, load_empty=True)
    await er.async_load(hass, load_empty=True)
    hass.auth = await auth_manager_from_config(hass, [], [])

    async def token(name, group):
        user = await hass.auth.async_create_user(name, group_ids=[group])
        refresh = await hass.auth.async_create_refresh_token(
            user, client_id=_TLS_ORIGIN
        )
        return hass.auth.async_create_access_token(refresh)

    admin = await token("Administrator", GROUP_ID_ADMIN)
    guest = await token("Ordinary user", GROUP_ID_USER)
    hass.http = HomeAssistantHTTP(
        hass,
        ssl_certificate=None,
        ssl_peer_certificate=None,
        ssl_key=None,
        server_host=None,
        server_port=0,
        trusted_proxies=[],
        ssl_profile="modern",
    )
    await hass.http.async_initialize(
        cors_origins=[_OTHER_ORIGIN],
        use_x_forwarded_for=True,
        login_threshold=-1,
        is_ban_enabled=False,
        use_x_frame_options=True,
    )

    @callback
    def standard_admin_identity(request: Request) -> Response:
        return web.json_response({"admin": request["hass_user"].is_admin})

    class StandardView(HomeAssistantView):
        url = "/api/test-normal-auth"
        name = "test:normal-auth"
        get = staticmethod(standard_admin_identity)

    hass.http.register_view(StandardView())
    calls = []

    @callback
    def turn_on(call):
        calls.append(dict(call.data))

    hass.services.async_register("light", "turn_on", turn_on)
    for name in ("room", "other", "guest"):
        hass.states.async_set(
            f"light.{name}",
            "on",
            {
                "brightness": 128,
                "supported_color_modes": ["brightness"],
                "private_attribute": "sensitive",
            },
        )

    clock = Clock()
    monkeypatch.setattr(
        restricted_dashboard, "CredentialStore", lambda: CredentialStore(clock)
    )
    raw = _server_config()
    if mode == "outside":
        raw["allowed_networks"] = ["192.0.2.0/24", "2001:db8::/32"]
    elif mode == "empty":
        raw["dashboards"] = {}
    if mode == "gui":
        # Core keeps the router open for integrations added to a running instance.
        # TestServer would otherwise freeze it when the loopback socket starts.
        monkeypatch.setattr(hass.http.app.router, "freeze", lambda: None)
    else:
        assert await restricted_dashboard.async_setup(
            hass, restricted_dashboard.CONFIG_SCHEMA({DOMAIN: raw})
        )
    use_tls = mode not in ("http", "ipv6")
    server = TestServer(
        hass.http.app,
        host="::1" if mode == "ipv6" else "127.0.0.1",
        scheme="https" if use_tls else "http",
    )
    await server.start_server(ssl=tls_context if use_tls else None)
    origin = _TLS_ORIGIN if use_tls else _HTTP_ORIGIN
    async with TestClient(
        server,
        headers={"Host": "dashboard.example:8123"},
        cookie_jar=CookieJar(unsafe=True),
        connector=TCPConnector(ssl=False),
    ) as client:
        if mode == "gui":
            assert await restricted_dashboard.async_setup(
                hass, restricted_dashboard.CONFIG_SCHEMA({})
            )
        yield DashboardServer(hass, client, origin, admin, guest, clock, calls)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()


async def test_paired_scope_transport_and_logout(dashboard_server):
    server = dashboard_server
    shell = await server.client.get("/restricted-dashboard/room")
    unknown = await server.client.get("/restricted-dashboard/missing")
    assert shell.status == 200 and await shell.read() == await unknown.read()
    assert shell.headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in shell.headers["Content-Security-Policy"]
    assert shell.headers["Referrer-Policy"] == "no-referrer"
    assert shell.headers["X-Content-Type-Options"] == "nosniff"
    for asset in (
        "app.js",
        "style.css",
        "kids.js",
        "kids.css",
        "kids-music.js",
        "kids-music.css",
        "locales/en.json",
        "locales/de.json",
    ):
        assert (
            await server.client.get(f"/restricted-dashboard/assets/{asset}")
        ).status == 200

    refused = await server.get("room")
    anonymous = await refused.json()
    assert refused.status == 401 and anonymous.keys() == {"error", "csrf_token"}
    assert refused.headers["Cache-Control"] == "no-store"
    missing = await server.get("missing")
    assert missing.status == 401
    assert (await missing.json()).keys() == anonymous.keys()
    assert (await server.get("INVALID")).status == 404

    paired = await server.pair()
    assert paired.status == 200, await paired.text()
    assert await paired.json() == {}
    cookie = paired.cookies[SESSION_COOKIE]
    assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Strict"
    assert cookie["path"] == f"{API_PATH}/room/"
    assert cookie["max-age"] == str(SESSION_LIFETIME)
    assert not cookie["domain"]

    response = await server.get("room")
    room = await response.json()
    assert room["title"] == "Private room"
    assert room["language"] == "de"
    assert set(room["lights"]) == {"lamp"}
    assert "private_attribute" not in str(room)
    assert "light.room" not in str(room)
    assert "light.other" not in str(room)
    assert room["csrf_token"] != anonymous["csrf_token"]
    assert cookie.value not in str(room)
    other = await server.get("other", Cookie=f"{SESSION_COOKIE}={cookie.value}")
    assert other.status == 401
    alternate = await server.get(
        "room", Host="alternate.example:8123", Cookie=f"{SESSION_COOKIE}={cookie.value}"
    )
    assert alternate.status == 401
    assert (
        await server.post(
            "other",
            "action",
            _LAMP,
            csrf=room["csrf_token"],
            Cookie=f"{SESSION_COOKIE}={cookie.value}",
        )
    ).status == 401
    assert (await server.client.get(f"{API_PATH}/other/events")).status == 404
    assert (await server.client.get(f"{API_PATH}/room/action")).status == 405
    assert not server.service_calls

    action = await server.post("room", "action", _LAMP, csrf=room["csrf_token"])
    assert action.status == 200, await action.text()
    assert server.service_calls == [{"entity_id": "light.room", "brightness_pct": 55}]
    logged_out = await server.post("room", "logout", csrf=room["csrf_token"])
    assert (
        logged_out.status == 200
        and logged_out.cookies[SESSION_COOKIE]["max-age"] == "0"
    )
    assert (
        await server.get("room", Cookie=f"{SESSION_COOKIE}={cookie.value}")
    ).status == 401


async def test_admin_auth_creation_replay_revocation_and_expiry(
    dashboard_server, caplog
):
    server = dashboard_server
    endpoint = "admin/pair"
    assert (await server.post("room", endpoint)).status == 401
    regular_auth = f"Bearer {server.user_token}"
    assert (
        await server.post("room", endpoint, Authorization=regular_auth)
    ).status == 403
    ordinary = await server.client.get(
        "/api/test-normal-auth", headers={"Authorization": regular_auth}
    )
    assert ordinary.status == 200 and await ordinary.json() == {"admin": False}
    assert (await server.client.get("/api/test-normal-auth")).status == 401

    old_code = await server.issue()
    code = await server.issue()
    assert old_code != code and len(code) == 12
    assert (await server.pair(code=old_code)).status == 401
    server.clock.now += PAIR_LIFETIME
    assert (await server.pair(code=code)).status == 401
    code = await server.issue()
    assert (await server.pair("other", code)).status == 401
    assert (await server.pair("missing", code)).status == 401
    pair = await server.pair(code=code.lower())
    assert pair.status == 200
    cookie = pair.cookies[SESSION_COOKIE].value
    server.client.session.cookie_jar.clear()
    assert (await server.pair(code=code)).status == 401
    assert (await server.get("room", Cookie=f"{SESSION_COOKIE}={cookie}")).status == 200
    server.clock.now += SESSION_LIFETIME
    assert (await server.get("room", Cookie=f"{SESSION_COOKIE}={cookie}")).status == 401

    assert (await server.pair()).status == 200
    assert (await server.pair("other")).status == 200
    csrf = await server.csrf()
    backup_code = await server.issue()
    assert (
        await server.post("room", "admin/revoke", Authorization=regular_auth)
    ).status == 403
    assert (
        await server.post(
            "room", "admin/revoke", Authorization=f"Bearer {server.admin_token}"
        )
    ).status == 200
    assert (await server.post("room", "action", _LAMP, csrf=csrf)).status == 401
    assert (await server.pair(code=backup_code)).status == 401
    assert (await server.get("other")).status == 200
    assert code not in caplog.text and cookie not in caplog.text
    assert not server.service_calls


@pytest.mark.parametrize("dashboard_server", ["http", "ipv6"], indirect=True)
async def test_local_only_and_https_default(dashboard_server):
    server = dashboard_server
    anonymous = await server.get("guest")
    assert anonymous.status == 200
    state = await anonymous.json()
    assert state["access_mode"] == "local_only"
    csrf = state["csrf_token"]
    assert (await server.post("guest", "action", _LAMP)).status == 403
    assert (await server.post("guest", "action", _LAMP, csrf="ä" * 64)).status == 403
    assert (await server.post("guest", "action", _LAMP, csrf=csrf)).status == 200
    assert server.service_calls == [{"entity_id": "light.guest", "brightness_pct": 55}]
    assert (
        await server.post("guest", "pair", {"code": "invalid"}, csrf=csrf)
    ).status == 403

    refused = await server.get("room")
    assert refused.status == 403 and (await refused.json())["error"] == "https_required"
    admin = await server.post(
        "room", "admin/pair", Authorization=f"Bearer {server.admin_token}"
    )
    assert admin.status == 403


@pytest.mark.parametrize("dashboard_server", ["outside"], indirect=True)
async def test_outside_network_cannot_read_or_mutate(dashboard_server):
    server = dashboard_server
    refused = await server.get("guest")
    assert (
        refused.status == 403 and (await refused.json())["error"] == "network_forbidden"
    )
    assert (await server.post("guest", "action", _LAMP)).status == 403
    assert not server.service_calls


async def test_untrusted_origin_host_and_no_cors(dashboard_server):
    server = dashboard_server
    state = await server.get("guest")
    csrf = (await state.json())["csrf_token"]
    for headers in (
        {"Origin": _OTHER_ORIGIN},
        {"Origin": "null"},
        {"Host": "another.example"},
        {"Host": "dashboard.example"},
        {"Sec-Fetch-Site": "same-site"},
    ):
        result = await server.post("guest", "action", _LAMP, csrf=csrf, **headers)
        assert result.status == 403
        assert "Access-Control-Allow-Origin" not in result.headers
    missing_origin = await server.client.post(
        f"{API_PATH}/guest/action", json=_LAMP, headers={CSRF_HEADER: csrf}
    )
    assert missing_origin.status == 403
    cross_origin = await server.get("guest", Origin=_OTHER_ORIGIN)
    assert cross_origin.status == 403
    assert "Access-Control-Allow-Origin" not in cross_origin.headers
    assert not server.service_calls


async def test_forwarded_and_cloud_boundaries(dashboard_server, monkeypatch):
    server = dashboard_server
    for header in ("Forwarded", "X-Real-IP", "X-Forwarded-Host", "X-Forwarded-Proto"):
        assert (await server.get("guest", **{header: "127.0.0.1"})).status == 403
    forwarded_for = {"X-Forwarded-For": "127.0.0.50"}
    assert (
        await server.get("guest", **forwarded_for)
    ).status == 400  # HA rejects first
    server.hass.http.trusted_proxies.append(ipaddress.ip_network("127.0.0.1/32"))
    assert (await server.get("guest", **forwarded_for)).status == 403
    assert (
        await server.get("guest")
    ).status == 403  # known peer missing proxy metadata
    server.hass.http.trusted_proxies.clear()
    monkeypatch.setattr(views, "is_cloud_request", SimpleNamespace(get=lambda: True))
    assert (await server.get("guest")).status == 403


async def test_bounded_strict_json_and_typed_payloads(dashboard_server):
    server = dashboard_server
    csrf = await server.csrf("guest")
    headers = {
        "Origin": server.origin,
        CSRF_HEADER: csrf,
        "Content-Type": "application/json",
    }
    for body in (
        b"{" * 2049,
        b"[",
        b"[]",
        b"\xff",
        b'{"value":NaN}',
        b'{"value":Infinity}',
        b'{"value":1,"value":2}',
    ):
        result = await server.client.post(
            f"{API_PATH}/guest/action", headers=headers, data=body
        )
        assert result.status == 400, await result.text()

    async def chunks():
        yield b"x" * 1700
        yield b"x" * 1700

    chunked = await server.client.post(
        f"{API_PATH}/guest/action", headers=headers, data=chunks()
    )
    assert (
        chunked.status == 400 and (await chunked.json())["error"] == "request_too_large"
    )
    result = await server.client.post(
        f"{API_PATH}/guest/action",
        headers={**headers, "Content-Type": "text/plain"},
        data="{}",
    )
    assert result.status == 400
    for payload in (
        {**_LAMP, "value": True},
        {**_LAMP, "value": -1},
        {**_LAMP, "value": 101},
        {**_LAMP, "value": "0"},
        {**_LAMP, "entity_id": "light.other"},
        {**_LAMP, "domain": "light"},
    ):
        assert (await server.post("guest", "action", payload, csrf=csrf)).status == 400
    assert (
        await server.post("guest", "action", {**_LAMP, "target": "other"}, csrf=csrf)
    ).status == 403
    server.hass.states.async_set("light.guest", "unavailable")
    assert (await server.post("guest", "action", _LAMP, csrf=csrf)).status == 503
    assert not server.service_calls


async def test_pairing_budget_and_shutdown(dashboard_server):
    server = dashboard_server
    response = await server.get("room")
    csrf = (await response.json())["csrf_token"]
    code = await server.issue()
    for _ in range(8):
        rejected = await server.post("room", "pair", {"code": "x"}, csrf=csrf)
        assert rejected.status == 401
    throttled = await server.post("room", "pair", {"code": code}, csrf=csrf)
    assert throttled.status == 429 and throttled.headers["Retry-After"] == "60"
    server.clock.now += 60
    assert (await server.post("room", "pair", {"code": code}, csrf=csrf)).status == 200
    server.hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await server.hass.async_block_till_done()
    assert (await server.get("room")).status == 503

    # A new Core runtime starts with a new key and no credentials.
    after_restart = CredentialStore(server.clock)
    key = after_restart.csrf_token("pair", "room", _TLS_ORIGIN, "127.0.0.1")
    assert key != csrf
    assert after_restart.exchange("room", _TLS_ORIGIN, code) is None


async def test_concurrent_pairing_and_session_budget(dashboard_server):
    server = dashboard_server
    response = await server.get("room")
    csrf = (await response.json())["csrf_token"]
    code = await server.issue()
    attempts = await asyncio.gather(
        server.post("room", "pair", {"code": code}, csrf=csrf),
        server.post("room", "pair", {"code": code}, csrf=csrf),
    )
    assert sorted(result.status for result in attempts) == [200, 401]
    for _ in range(60):
        assert (await server.get("room")).status == 200
    assert (await server.get("room")).status == 429
    assert (await server.get("guest")).status == 200
    server.clock.now += 60
    assert (await server.get("room")).status == 200


async def test_editor_requires_direct_admin_access_and_registers_panel(
    dashboard_server,
):
    server = dashboard_server
    panel = server.hass.data[DATA_PANELS]["restricted-dashboard-admin"]
    assert panel.require_admin is True
    assert panel.component_name == "custom"
    custom = panel.config["_panel_custom"]
    assert custom["name"] == "restricted-dashboard-editor"
    assert custom["module_url"] == "/restricted-dashboard/assets/editor.js"

    paired = await server.pair()
    cookie = paired.cookies[SESSION_COOKIE].value
    admin = {"Authorization": f"Bearer {server.admin_token}"}
    for method in ("GET", "POST"):
        for headers, status in (
            ({}, 401),
            ({"Cookie": f"{SESSION_COOKIE}={cookie}"}, 401),
            ({"Authorization": f"Bearer {server.user_token}"}, 403),
            ({**admin, "Origin": _OTHER_ORIGIN}, 403),
            ({**admin, "Sec-Fetch-Site": "cross-site"}, 403),
            ({**admin, "X-Real-IP": "127.0.0.1"}, 403),
        ):
            denied = await server.client.request(
                method,
                _EDITOR_PATH,
                headers={"Origin": server.origin, **headers},
                json={} if method == "POST" else None,
            )
            assert denied.status == status
            assert "Access-Control-Allow-Origin" not in denied.headers
            assert "light.room" not in await denied.text()
    missing_origin = await server.client.post(_EDITOR_PATH, json={}, headers=admin)
    assert missing_origin.status == 403
    config = await server.editor_snapshot()
    assert config.keys() == {"revision", "dashboards", "choices"}
    assert set(config["dashboards"]) == {"room", "other", "guest"}
    assert "light.room" in str(config["choices"]["lights"])
    assert all(
        value not in str(config) for value in (cookie, server.admin_token, "sensitive")
    )


@pytest.mark.parametrize(
    ("dashboard_server", "reason"),
    [("http", "https_required"), ("outside", "network_forbidden")],
    indirect=["dashboard_server"],
)
async def test_editor_network_and_tls_boundary(dashboard_server, reason):
    server = dashboard_server
    headers = {"Authorization": f"Bearer {server.admin_token}", "Origin": server.origin}
    for method in ("GET", "POST"):
        response = await server.client.request(
            method, _EDITOR_PATH, headers=headers, json={} if method == "POST" else None
        )
        assert response.status == 403 and await response.json() == {"error": reason}


async def test_editor_registry_choices_and_account_discovery(
    dashboard_server, monkeypatch
):
    server = dashboard_server
    registry = er.async_get(server.hass)
    for domain, platform, name, device_class in (
        ("cover", "overkiz", "south", "shutter"),
        ("cover", "overkiz", "entry", "garage"),
        ("cover", "unrelated", "west", "shutter"),
        ("media_player", "sonos", "speaker", None),
        ("media_player", "music_assistant", "desk", None),
        ("media_player", "unrelated", "stereo", None),
    ):
        entry = registry.async_get_or_create(
            domain,
            platform,
            name,
            suggested_object_id=name,
            original_device_class=device_class,
        )
        server.hass.states.async_set(entry.entity_id, "idle")
    server.hass.states.async_set("script.bedtime", "off")
    choices = (await server.editor_snapshot())["choices"]
    for category, entity in (
        ("covers", "cover.south"),
        ("sonos", "media_player.speaker"),
        ("music_assistant", "media_player.desk"),
        ("scripts", "script.bedtime"),
    ):
        assert [item["id"] for item in choices[category]] == [entity]

    calls = []

    async def accounts(hass, entity_id):
        calls.append(entity_id)
        return {"test-user": "Test account"}

    monkeypatch.setattr(views, "async_spotify_accounts", accounts)
    payload = {"operation": "accounts", "entity_id": "media_player.desk"}
    auth = {"Authorization": f"Bearer {server.admin_token}"}
    for invalid in ({**payload, "entity_id": "light.room"}, {**payload, "extra": 1}):
        assert (await server.post("admin", "config", invalid, **auth)).status == 400
    assert not calls
    response = await server.post("admin", "config", payload, **auth)
    assert response.status == 200 and await response.json() == {
        "accounts": {"test-user": "Test account"}
    }
    assert calls == ["media_player.desk"]
    guest = await (await server.get("guest")).json()
    assert "choices" not in guest and "test-user" not in str(guest)
    assert "media_player.desk" not in str(guest)


async def test_editor_rejects_bad_schema_without_changing_live_permissions(
    dashboard_server,
):
    server = dashboard_server
    snapshot = await server.editor_snapshot()
    room = snapshot["dashboards"]["room"]
    assert (await server.pair()).status == 200
    for invalid in (
        {},
        {**room, "allowed_networks": ["0.0.0.0/0"]},
        {
            **room,
            "lights": {"lamp": {"entity_id": "switch.other", "actions": ["turn_on"]}},
        },
        {**room, "scripts": {"lamp": "script.duplicate"}},
        {**room, "access_mode": "open"},
    ):
        result = await server.edit(snapshot, "update", "room", invalid)
        assert result.status == 400 and await result.json() == {
            "error": "invalid_configuration"
        }
    assert (await server.edit(snapshot, "delete", "room", room)).status == 400
    assert (await server.edit(snapshot, "create", "INVALID", room)).status == 400
    assert (await server.edit(snapshot, "create", "room", room)).status == 409
    assert (await server.edit(snapshot, "update", "missing", room)).status == 409
    assert await server.editor_snapshot() == snapshot
    assert (await server.get("room")).status == 200


async def test_editor_revokes_only_changed_dashboard_on_update_and_delete(
    dashboard_server,
):
    server = dashboard_server
    assert (await server.pair("room")).status == 200
    assert (await server.pair("other")).status == 200
    pending = await server.issue("room")
    other_pending = await server.issue("other")
    old_csrf = await server.csrf("room")
    snapshot = await server.editor_snapshot()
    room = snapshot["dashboards"]["room"]
    unchanged = await server.edit(snapshot, "update", "room", room)
    assert await unchanged.json() == snapshot
    assert (await server.get("room")).status == 200

    revised = {**room, "title": "Changed room", "scripts": {"bed": "script.bedtime"}}
    response = await server.edit(snapshot, "update", "room", revised)
    assert response.status == 200, await response.text()
    changed = await response.json()
    assert changed["revision"] != snapshot["revision"]
    assert changed["dashboards"]["room"] == revised
    assert (await server.get("room")).status == 401
    assert (await server.post("room", "action", _LAMP, csrf=old_csrf)).status == 401
    assert (await server.pair("room", pending)).status == 401
    assert (await server.get("other")).status == 200
    server.client.session.cookie_jar.clear()
    assert (await server.pair("other", other_pending)).status == 200

    assert (await server.pair("room")).status == 200
    guest = await (await server.get("room")).json()
    assert guest["title"] == "Changed room" and set(guest["scripts"]) == {"bed"}
    assert all(key not in guest for key in ("choices", "dashboards", "revision"))
    assert "script.bedtime" not in str(guest) and "light.other" not in str(guest)
    pending = await server.issue("room")
    deleted = await server.edit(changed, "delete", "room")
    assert deleted.status == 200
    after_delete = await deleted.json()
    assert "room" not in after_delete["dashboards"]
    assert (await server.get("room")).status == 401
    recreated = await server.edit(after_delete, "create", "room", room)
    assert recreated.status == 200
    # Reusing the alias must never resurrect the original session or pending code.
    assert (await server.get("room")).status == 401
    assert (await server.pair("room", pending)).status == 401
    assert (await server.get("other")).status == 200
    assert not server.service_calls


async def test_editor_concurrent_updates_reject_stale_revision(dashboard_server):
    server = dashboard_server
    before = await server.editor_snapshot()
    room = before["dashboards"]["room"]
    updates = await asyncio.gather(
        server.edit(before, "update", "room", {**room, "title": "First"}),
        server.edit(before, "update", "room", {**room, "title": "Second"}),
    )
    saved, stale = sorted(updates, key=lambda response: response.status)
    assert saved.status == 200
    assert stale.status == 409 and await stale.json() == {"error": "stale_revision"}
    winner = await saved.json()
    assert await server.editor_snapshot() == winner
    assert winner["revision"] != before["revision"]
    assert winner["dashboards"]["room"]["title"] in ("First", "Second")
    assert (await server.edit(before, "delete", "room")).status == 409


async def test_editor_failed_write_keeps_live_state_and_credentials(
    dashboard_server, monkeypatch
):
    server = dashboard_server
    before = await server.editor_snapshot()
    assert (await server.pair()).status == 200
    save = Store.async_save

    async def lost_write(store, data):
        if store.key != f"{DOMAIN}.dashboards":
            await save(store, data)

    # Core can log a disk error and return from async_save without raising.
    with monkeypatch.context() as patch:
        patch.setattr(Store, "async_save", lost_write)
        refused = await server.edit(before, "delete", "room")
    assert refused.status == 503 and await refused.json() == {"error": "storage_error"}
    assert await server.editor_snapshot() == before
    assert (await server.get("room")).status == 200
    assert (await server.edit(before, "delete", "room")).status == 200
    assert (await server.get("room")).status == 401


async def test_editor_blocks_in_flight_local_action_after_permissions_change(
    dashboard_server, monkeypatch
):
    server = dashboard_server
    before = await server.editor_snapshot()
    csrf = await server.csrf("guest")
    entered = asyncio.Event()
    resume = asyncio.Event()
    execute = views.async_execute_action

    async def pause_before_dispatch(*args, **kwargs):
        entered.set()
        await resume.wait()
        await execute(*args, **kwargs)

    monkeypatch.setattr(views, "async_execute_action", pause_before_dispatch)
    action = asyncio.create_task(server.post("guest", "action", _LAMP, csrf=csrf))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        revised = before["dashboards"]["guest"]
        revised["lights"]["lamp"]["actions"] = ["turn_on"]
        result = await server.edit(before, "update", "guest", revised)
        assert result.status == 200
    finally:
        resume.set()
    assert (await action).status == 401
    assert (await server.post("guest", "action", _LAMP, csrf=csrf)).status == 403
    assert not server.service_calls


@pytest.mark.parametrize("dashboard_server", ["empty"], indirect=True)
async def test_editor_creates_guest_dashboard_from_empty_yaml(dashboard_server):
    server = dashboard_server
    snapshot = await server.editor_snapshot()
    assert snapshot["dashboards"] == {}
    assert (await server.get("guest")).status == 401
    guest = _server_config()["dashboards"]["guest"]
    created = await server.edit(snapshot, "create", "guest", guest)
    assert created.status == 200, await created.text()
    csrf = await server.csrf("guest")
    assert (await server.post("guest", "action", _LAMP, csrf=csrf)).status == 200
    assert server.service_calls == [{"entity_id": "light.guest", "brightness_pct": 55}]
    removed = await server.edit(await created.json(), "delete", "guest")
    assert (await removed.json())["dashboards"] == {}
    assert (await server.get("guest")).status == 401


def _gui_entry(*, allowed_networks=None) -> ConfigEntry:
    return ConfigEntry(
        domain=DOMAIN,
        source=SOURCE_USER,
        title="Restricted Dashboard",
        data={
            "allowed_networks": allowed_networks or ["127.0.0.0/8"],
            "allowed_origins": [_TLS_ORIGIN],
        },
        discovery_keys=MappingProxyType({}),
        minor_version=1,
        options={},
        subentries_data=None,
        unique_id=DOMAIN,
        version=1,
    )


@pytest.mark.parametrize("dashboard_server", ["gui"], indirect=True)
async def test_gui_entry_opens_component_editor_and_restores_rooms_after_reload(
    dashboard_server,
):
    server = dashboard_server
    hass = server.hass
    panel_path = "restricted-dashboard-admin"
    assert panel_path not in hass.data.get(DATA_PANELS, {})
    assert (await server.get("room")).status == 503
    entry = _gui_entry()
    assert await restricted_dashboard.async_setup_entry(hass, entry)
    panel = hass.data[DATA_PANELS][panel_path]
    assert panel.require_admin is True
    assert panel.config_panel_domain == DOMAIN

    snapshot = await server.editor_snapshot()
    assert snapshot["dashboards"] == {}
    assert any(item["id"] == "light.room" for item in snapshot["choices"]["lights"])
    room = _server_config()["dashboards"]["room"]
    saved = await server.edit(snapshot, "create", "room", room)
    assert saved.status == 200, await saved.text()
    configured = await saved.json()
    assert (await server.pair()).status == 200
    previously_valid_csrf = await server.csrf()
    unredeemed_code = await server.issue()

    assert await restricted_dashboard.async_unload_entry(hass, entry)
    assert panel_path not in hass.data.get(DATA_PANELS, {})
    disabled = await server.get("room")
    assert disabled.status == 503
    assert await disabled.json() == {"error": "unavailable"}
    assert (
        await server.post("room", "action", _LAMP, csrf=previously_valid_csrf)
    ).status == 503
    assert not server.service_calls

    assert await restricted_dashboard.async_setup_entry(hass, entry)
    restored = await server.editor_snapshot()
    assert restored["dashboards"] == configured["dashboards"]
    assert restored["revision"] != configured["revision"]
    assert (await server.get("room")).status == 401
    assert (await server.pair(code=unredeemed_code)).status == 401
    assert (await server.pair()).status == 200
    fresh_csrf = await server.csrf()
    assert (await server.post("room", "action", _LAMP, csrf=fresh_csrf)).status == 200
    assert server.service_calls == [{"entity_id": "light.room", "brightness_pct": 55}]


async def test_yaml_settings_take_precedence_over_gui_entry(dashboard_server):
    server = dashboard_server
    hass = server.hass
    entry = _gui_entry(allowed_networks=["192.0.2.0/24"])
    before = await server.editor_snapshot()
    assert (await server.pair()).status == 200

    assert await restricted_dashboard.async_setup_entry(hass, entry)
    assert await server.editor_snapshot() == before
    assert (await server.get("room")).status == 200
    assert await restricted_dashboard.async_unload_entry(hass, entry)
    assert await server.editor_snapshot() == before
    assert (await server.get("room")).status == 200


async def test_editor_reloads_storage_and_discards_changed_or_removed_yaml_seeds(
    dashboard_server,
):
    server = dashboard_server
    snapshot = await server.editor_snapshot()
    for key in ("room", "other"):
        dashboard = {**snapshot["dashboards"][key], "title": f"Saved {key}"}
        response = await server.edit(snapshot, "update", key, dashboard)
        assert response.status == 200
        snapshot = await response.json()
    removed = await server.edit(snapshot, "delete", "guest")
    extra = {
        "title": "New dashboard",
        "covers": {"shade": {"entity_id": "cover.south", "actions": ["open_cover"]}},
        "players": {
            "desk": {
                "provider": "music_assistant",
                "entity_id": "media_player.desk",
                "actions": ["play_spotify"],
            }
        },
        "spotify": {
            "username": "private-ma-account",
            "player": "desk",
            "presets": {
                "morning": {"title": "Morning", "uri": "spotify:playlist:" + "A" * 22}
            },
        },
    }
    added = await server.edit(await removed.json(), "create", "extra", extra)
    assert added.status == 200, await added.text()
    expected = await added.json()
    assert (await server.pair("extra")).status == 200
    public = await (await server.get("extra")).json()
    assert public["players"]["desk"]["spotify_presets"] == {
        "morning": {"title": "Morning"}
    }
    for private in (
        "private-ma-account",
        "spotify://",
        "media_player.desk",
        "cover.south",
    ):
        assert private not in str(public)

    async def restart(raw):
        editor = DashboardEditor(server.hass, parse_config(raw), CredentialStore())
        await editor.async_load()
        return editor.snapshot()

    normal = await restart(_server_config())
    assert normal["dashboards"] == expected["dashboards"]
    assert normal["revision"] != expected["revision"]
    raw = _server_config()
    raw["dashboards"]["room"]["title"] = "New YAML title"
    del raw["dashboards"]["other"]
    changed = (await restart(raw))["dashboards"]
    assert set(changed) == {"room", "extra"}
    assert changed["room"]["title"] == "New YAML title"
    assert changed["extra"] == expected["dashboards"]["extra"]
    restored = (await restart(_server_config()))["dashboards"]
    assert restored["room"]["title"] == "Private room"
    assert restored["other"]["title"] == "Private other"
    assert "guest" not in restored


def test_invalid_configuration_prevents_view_setup():
    bad = _server_config()
    bad["allowed_networks"] = []
    with pytest.raises(validation.Invalid):
        parse_config(bad)


@pytest.mark.parametrize("suffix", ["", ".corrupt.test"])
async def test_editor_unreadable_storage_cannot_restore_yaml_grants(
    dashboard_server, suffix
):
    server = dashboard_server
    path = Path(server.hass.config.path(".storage", f"{DOMAIN}.dashboards{suffix}"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    editor = DashboardEditor(
        server.hass, parse_config(_server_config()), CredentialStore()
    )
    with pytest.raises(HomeAssistantError, match="Restore Restricted Dashboard"):
        await editor.async_load()


async def test_editor_changed_local_entity_requires_a_new_proof(dashboard_server):
    server = dashboard_server
    snapshot = await server.editor_snapshot()
    old = await server.csrf("guest")
    dashboard = snapshot["dashboards"]["guest"]
    dashboard["lights"]["lamp"]["entity_id"] = "light.other"
    assert (await server.edit(snapshot, "update", "guest", dashboard)).status == 200
    assert (await server.post("guest", "action", _LAMP, csrf=old)).status == 403
    assert not server.service_calls
    fresh = await server.csrf("guest")
    assert fresh != old
    assert (await server.post("guest", "action", _LAMP, csrf=fresh)).status == 200
    assert server.service_calls[0]["entity_id"] == "light.other"


async def test_editor_accepts_room_larger_than_guest_request_limit(dashboard_server):
    server = dashboard_server
    snapshot = await server.editor_snapshot()
    room = {
        "title": "Multiple lights",
        "lights": {
            f"light_{n}": {
                "entity_id": f"light.room_{n}",
                "actions": ["turn_on", "turn_off"],
            }
            for n in range(40)
        },
    }
    added = await server.edit(snapshot, "create", "large", room)
    assert added.status == 200
    assert (await added.json())["dashboards"]["large"]["lights"] == room["lights"]
    rejected = await server.edit(
        await added.json(), "update", "large", {**room, "title": "a" * 65536}
    )
    assert rejected.status == 400
    assert await rejected.json() == {"error": "request_too_large"}


async def test_music_library_requires_session_and_csrf(dashboard_server, monkeypatch):
    """Scope library requests to the paired browser and the configured room."""
    server = dashboard_server
    snapshot = await server.editor_snapshot()
    room = snapshot["dashboards"]["room"]
    room["players"]["speaker"] = {
        "entity_id": "media_player.test_speaker",
        "provider": "music_assistant",
        "actions": ["play", "pause"],
    }
    room["music_library"] = {
        "player": "speaker",
        "username": "private_test_profile",
        "spotify": True,
    }
    assert (await server.edit(snapshot, "update", "room", room)).status == 200
    query = {"operation": "search", "query": "example"}
    assert (await server.post("room", "music", query)).status == 401
    assert (await server.pair("room")).status == 200
    state = await (await server.get("room")).json()
    assert state["music_library"] == {
        "player": "speaker",
        "available": False,
        "spotify": True,
        "queue_supported": False,
        "playback_supported": False,
    }
    assert "private_test_profile" not in str(state)
    assert "music_library" not in await (await server.get("guest")).json()

    reached = []

    async def lookup(_self, hass, dashboard, payload, *, session, authorize):
        assert hass is server.hass and authorize()
        assert dashboard.music_library.username == "private_test_profile"
        assert payload == query
        reached.append(session)
        return {"items": [{"id": "test-item", "title": "Sample", "type": "track"}]}

    monkeypatch.setattr(views.MusicLibrary, "async_request", lookup)
    csrf = state["csrf_token"]
    assert (await server.post("room", "music", query)).status == 403
    assert (await server.post("other", "music", query, csrf=csrf)).status == 401
    assert (
        await server.post("room", "music", query, csrf=csrf, Origin=_OTHER_ORIGIN)
    ).status == 403
    assert not reached
    found = await server.post("room", "music", query, csrf=csrf)
    assert found.status == 200 and found.headers["Cache-Control"] == "no-store"
    assert (await found.json())["items"][0]["id"] == "test-item"
    assert reached == [csrf]
    assert (
        await server.post(
            "room", "admin/revoke", Authorization=f"Bearer {server.admin_token}"
        )
    ).status == 200
    assert (await server.post("room", "music", query, csrf=csrf)).status == 401


async def test_music_account_discovery_is_admin_only(dashboard_server, monkeypatch):
    """Discover candidates without exposing another room's source or username."""
    server = dashboard_server

    async def accounts(hass, entity_id, *, spotify):
        assert hass is server.hass
        assert entity_id == "media_player.test_speaker" and spotify is True
        return {"music_test": "Spotify test source"}

    monkeypatch.setattr(views, "async_music_accounts", accounts)
    body = {
        "operation": "music_accounts",
        "entity_id": "media_player.test_speaker",
        "spotify": True,
    }
    assert (await server.post("admin", "config", body)).status == 401
    assert (
        await server.post(
            "admin", "config", body, Authorization=f"Bearer {server.user_token}"
        )
    ).status == 403
    admin = {"Authorization": f"Bearer {server.admin_token}"}
    assert (
        await server.post("admin", "config", {**body, "spotify": "true"}, **admin)
    ).status == 400
    result = await server.post("admin", "config", body, **admin)
    assert result.status == 200
    assert await result.json() == {"accounts": {"music_test": "Spotify test source"}}


def test_music_library_requires_approved_output_and_consistent_profile():
    config = _server_config()
    room = config["dashboards"]["room"]
    player = {
        "entity_id": "media_player.test_speaker",
        "provider": "music_assistant",
        "actions": ["play", "pause", "play_spotify"],
    }
    room["players"] = {"speaker": player}
    room["spotify"] = {
        "player": "speaker",
        "username": "room_profile",
        "presets": {
            "test": {"uri": "spotify:playlist:" + "0" * 22, "title": "Sample playlist"}
        },
    }
    library = {"player": "speaker", "username": "room_profile", "spotify": True}
    room["music_library"] = library
    settings = parse_config(config)
    assert settings.dashboards["room"].music_library.username == "room_profile"
    assert settings.dashboards["other"].music_library is None
    for changes in (
        {"player": "unknown"},
        {"username": "other_profile"},
        {"spotify": "true"},
        {"extra": "not permitted"},
    ):
        room["music_library"] = {**library, **changes}
        with pytest.raises(validation.Invalid):
            parse_config(config)

    room["music_library"] = library
    del room["spotify"]
    room["players"] = {"speaker": {**player, "actions": ["play"]}}
    assert parse_config(config).dashboards["room"].music_library.spotify is True
    room["players"]["speaker"]["provider"] = "sonos"
    with pytest.raises(validation.Invalid):
        parse_config(config)


async def test_guest_sonos_card_uses_public_bundle_and_scoped_state(dashboard_server):
    server = dashboard_server
    snapshot = await server.editor_snapshot()
    room = snapshot["dashboards"]["room"]
    room["players"]["speaker"] = {
        "entity_id": "media_player.test_native_sonos",
        "actions": ["play"],
        "sonos_card": True,
    }
    assert (await server.edit(snapshot, "update", "room", room)).status == 200
    assert (await server.get("room")).status == 401
    assert (await server.pair("room")).status == 200
    state = await (await server.get("room")).json()
    assert state["players"]["speaker"]["sonos_card"] is True
    assert "media_player.test_native_sonos" not in str(state)

    from homeassistant.components.media_player.const import DATA_COMPONENT

    entity_id = "media_player.test_native_sonos"
    registry = er.async_get(server.hass)
    registry.async_get_or_create(
        "media_player",
        "sonos",
        "test_native_sonos",
        suggested_object_id="test_native_sonos",
    )
    attrs = {"group_members": [entity_id], "media_album_name": "Guest Album"}
    server.hass.states.async_set(entity_id, "playing", attrs)

    async def get_image():
        return b"cover", "image/jpeg"

    entity = SimpleNamespace(media_image_hash="cover1", async_get_media_image=get_image)
    server.hass.data[DATA_COMPONENT] = SimpleNamespace(
        get_entity={entity_id: entity}.get
    )
    state = await (await server.get("room")).json()
    assert state["players"]["speaker"]["album"] == "Guest Album"
    body = {"target": "speaker", "artwork": "cover1"}
    assert (await server.post("room", "artwork", body)).status == 403
    response = await server.post("room", "artwork", body, csrf=state["csrf_token"])
    assert await response.json() == {"image": "data:image/jpeg;base64,Y292ZXI="}
    server.hass.states.async_set(
        entity_id, "playing", {"group_members": [entity_id, "media_player.other"]}
    )
    assert (
        await server.post("room", "artwork", body, csrf=state["csrf_token"])
    ).status == 403

    shell = await server.client.get("/restricted-dashboard/room")
    shell_csp = shell.headers["Content-Security-Policy"]
    assert "frame-src 'self'" in shell_csp
    assert "frame-ancestors 'none'" in shell_csp

    frame = await server.client.get("/restricted-dashboard/assets/sonos-frame.html")
    assert frame.status == 200
    frame_csp = frame.headers["Content-Security-Policy"]
    assert "sandbox allow-scripts" in frame_csp and "allow-same-origin" not in frame_csp
    assert "frame-ancestors 'self'" in frame_csp
    assert frame.headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "sonos-frame.js" in await frame.text()

    bundle = await server.client.get(
        "/restricted-dashboard/assets/vendors/custom-sonos-card-10.12.0.js",
        headers={"Origin": "null"},
    )
    assert bundle.status == 200
    assert bundle.headers["Access-Control-Allow-Origin"] == "*"
    assert bundle.headers["Cross-Origin-Resource-Policy"] == "cross-origin"
    assert bundle.content_type == "text/javascript"
    assert b"sonos-card" in await bundle.read()


def test_sonos_card_rejects_non_sonos_player():
    config = _server_config()
    config["dashboards"]["room"]["players"] = {
        "speaker": {
            "entity_id": "media_player.test_ma",
            "provider": "music_assistant",
            "actions": ["play"],
            "sonos_card": True,
        }
    }
    with pytest.raises(validation.Invalid, match="native Sonos player"):
        parse_config(config)
