"""Exercise the dashboard through Core's real HTTP routing and HA authentication."""

import asyncio
import ipaddress
import ssl
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from types import SimpleNamespace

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
from homeassistant.components.http.server import HomeAssistantHTTP
from homeassistant.config_entries import ConfigEntries
from homeassistant.const import (
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.http import HomeAssistantView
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

_HTTP_ORIGIN = "http://dashboard.example:8123"
_TLS_ORIGIN = "https://dashboard.example:8123"
_ALTERNATE_ORIGIN = "https://alternate.example:8123"
_OTHER_ORIGIN = "https://other.example:8123"
_LAMP = {"target": "lamp", "action": "set_brightness", "value": 55}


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
    assert await restricted_dashboard.async_setup(
        hass, restricted_dashboard.CONFIG_SCHEMA({DOMAIN: raw})
    )
    use_tls = mode == "tls"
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
    for asset in ("app.js", "style.css", "locales/en.json", "locales/de.json"):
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


def test_invalid_configuration_prevents_view_setup():
    bad = _server_config()
    bad["allowed_networks"] = []
    with pytest.raises(validation.Invalid):
        parse_config(bad)
