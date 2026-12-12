"""Home Assistant views for the browser dashboard and administrator controls."""

import asyncio
import base64
import hmac
import json
import re
from collections.abc import Callable
from functools import wraps
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from typing import Any

import probatio as validation
from aiohttp import web
from aiohttp.web_protocol import RequestPayloadError
from aiohttp.web_urldispatcher import AbstractRoute
from hass_nabucasa.remote import is_cloud_request
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.http import HomeAssistantView, request_handler_factory

from .actions import ActionError, async_execute_action
from .auth import CredentialStore
from .config import Dashboard, Network, Settings, is_alias, normalize_origin
from .const import (
    API_PATH,
    CSRF_HEADER,
    MAX_REQUEST_BYTES,
    PAIR_LIFETIME,
    SESSION_COOKIE,
    SESSION_LIFETIME,
    SHELL_PATH,
)
from .editor import DashboardEditor, StaleRevision
from .forecast import DailyForecasts
from .music_library import MusicLibrary, async_music_accounts
from .permissions import sonos_artwork_player, state_snapshot
from .spotify import async_spotify_accounts
from .timers import SleepTimers

_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}
_SHELL_HEADERS = {
    **_SECURITY_HEADERS,
    "Content-Security-Policy": _SECURITY_HEADERS["Content-Security-Policy"]
    + "; frame-src 'self'",
}
_FRAME_HEADERS = {
    **_SECURITY_HEADERS,
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
        "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; "
        "sandbox allow-scripts"
    ),
    "X-Frame-Options": "SAMEORIGIN",
}
_FRONTEND = Path(__file__).parent / "frontend"
_SONOS_BUNDLE = "custom-sonos-card-10.12.0.js"
_FORWARDING_HEADERS = {"forwarded", "x-real-ip", "via"}
_JSON_CONTENT_TYPE = re.compile(
    r"application/json(?:;\s*charset=utf-8)?", re.IGNORECASE
)
_BODY_TIMEOUT = 3

type Address = IPv4Address | IPv6Address


class RequestError(Exception):
    """An expected HTTP failure with a public error code and optional context."""

    def __init__(self, status: int, code: str, **fields: Any) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.fields = fields


def _json(payload: dict | None = None, status: int = 200) -> web.Response:
    response = web.json_response(
        {} if payload is None else payload, status=status, headers=_SECURITY_HEADERS
    )
    if status == 429:
        response.headers["Retry-After"] = "60"
    return response


def _safe_errors(handler: Callable) -> Callable:
    """Keep request validation and device errors free of internal details."""

    @wraps(handler)
    async def wrapped(*args: Any, **kwargs: Any) -> web.Response:
        try:
            return await handler(*args, **kwargs)
        except RequestError as err:
            return _json({"error": err.code, **err.fields}, err.status)
        except ActionError as err:
            return _json({"error": err.code}, err.status)

    return wrapped


def _address(value: str) -> Address:
    address = ip_address(value)
    if isinstance(address, IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _client_origin(
    request: web.Request,
    settings: Settings,
    trusted_proxies: tuple[Network, ...],
    *,
    check_fetch_site: bool = True,
) -> tuple[str, str]:
    """Require a direct, allowed peer and the exact configured browser origin."""
    if is_cloud_request.get() or any(
        name.lower() in _FORWARDING_HEADERS or name.lower().startswith("x-forwarded-")
        for name in request.headers
    ):
        raise RequestError(403, "proxy_forbidden")

    transport = request.transport
    peer = transport.get_extra_info("peername") if transport is not None else None
    if not isinstance(peer, tuple) or not peer or request.remote is None:
        raise RequestError(403, "proxy_forbidden")
    try:
        socket_address = ip_address(peer[0])
        address = _address(peer[0])
        remote = _address(request.remote)
    except ValueError:
        raise RequestError(403, "proxy_forbidden") from None
    if address != remote or any(
        address in network or socket_address in network for network in trusted_proxies
    ):
        raise RequestError(403, "proxy_forbidden")
    if not any(address in network for network in settings.allowed_networks):
        raise RequestError(403, "network_forbidden")

    scheme = "https" if transport.get_extra_info("ssl_object") is not None else "http"
    hosts = request.headers.getall("Host", [])
    if request.scheme != scheme or len(hosts) != 1:
        raise RequestError(403, "host_forbidden")
    try:
        origin = normalize_origin(f"{scheme}://{hosts[0]}")
    except ValueError:
        raise RequestError(403, "host_forbidden") from None
    if origin not in settings.allowed_origins:
        raise RequestError(403, "host_forbidden")

    supplied_origins = request.headers.getall("Origin", [])
    if (supplied_origins or request.method != "GET") and supplied_origins != [origin]:
        raise RequestError(403, "origin_forbidden")
    if check_fetch_site and request.headers.get("Sec-Fetch-Site") not in (
        None,
        "none",
        "same-origin",
    ):
        raise RequestError(403, "origin_forbidden")
    if request.query_string:
        raise RequestError(400, "invalid_request")
    return str(address), origin


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"Unexpected JSON constant {value}")


def _unique_json_object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


async def _json_body(
    request: web.Request, limit: int = MAX_REQUEST_BYTES
) -> dict[str, Any]:
    content_types = request.headers.getall("Content-Type", [])
    if (
        len(content_types) != 1
        or not _JSON_CONTENT_TYPE.fullmatch(content_types[0])
        or request.headers.getall("Content-Encoding", []) not in ([], ["identity"])
    ):
        raise RequestError(400, "invalid_request")
    if request.content_length is not None and request.content_length > limit:
        raise RequestError(400, "request_too_large")

    try:
        async with asyncio.timeout(_BODY_TIMEOUT):
            body = bytearray()
            async for chunk in request.content.iter_chunked(limit + 1):
                body.extend(chunk)
                if len(body) > limit:
                    raise RequestError(400, "request_too_large")
        payload = json.loads(
            body.decode("utf-8"),
            parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_json_object,
        )
    except (
        ValueError,
        RecursionError,
        TimeoutError,
        ConnectionError,
        RequestPayloadError,
    ):
        raise RequestError(400, "invalid_request") from None
    if not isinstance(payload, dict):
        raise RequestError(400, "invalid_request")
    return payload


class DashboardView(HomeAssistantView):
    """Shared security controls for the dashboard routes."""

    requires_auth = False
    max_body_size = MAX_REQUEST_BYTES

    def __init__(
        self,
        hass: HomeAssistant,
        settings: Settings,
        credentials: CredentialStore,
        html: bytes,
        timers: SleepTimers,
    ) -> None:
        self.hass = hass
        self.settings = settings
        self.credentials = credentials
        self.html = html
        self.timers = timers

    def _boundary(
        self, request: web.Request, *, check_fetch_site: bool = True
    ) -> tuple[str, str]:
        if self.credentials.closed:
            raise RequestError(503, "unavailable")
        return _client_origin(
            request,
            self.settings,
            tuple(self.hass.http.trusted_proxies),
            check_fetch_site=check_fetch_site,
        )

    def _dashboard(self, dashboard_id: str, origin: str) -> Dashboard | None:
        if not is_alias(dashboard_id):
            raise RequestError(404, "not_found")
        dashboard = self.settings.dashboards.get(dashboard_id)
        if (
            dashboard is None or dashboard.access_mode == "paired"
        ) and not origin.startswith("https://"):
            raise RequestError(403, "https_required")
        return dashboard

    def _allow(self, category: str, key: str | bytes) -> None:
        if not self.credentials.allow(category, key):
            raise RequestError(429, "rate_limited")

    def _session(
        self, request: web.Request, dashboard_id: str, origin: str
    ) -> bytes | None:
        return self.credentials.authenticate(
            dashboard_id, origin, request.cookies.get(SESSION_COOKIE)
        )

    def _check_csrf(self, request: web.Request, expected: str) -> None:
        values = request.headers.getall(CSRF_HEADER, [])
        if (
            len(values) != 1
            or len(values[0]) != len(expected)
            or not values[0].isascii()
            or not hmac.compare_digest(values[0], expected)
        ):
            raise RequestError(403, "csrf_forbidden")

    def _pairing_required(
        self, dashboard_id: str, origin: str, client: str
    ) -> RequestError:
        return RequestError(
            401,
            "pairing_required",
            csrf_token=self.credentials.csrf_token(
                "pair", dashboard_id, origin, client
            ),
        )


class DashboardRoute(HomeAssistantView):
    """Route each request to the active site's view for its entire lifetime."""

    def __init__(
        self,
        view_type: type[DashboardView],
        active: dict[type[DashboardView], DashboardView],
    ) -> None:
        self.url = view_type.url
        self.name = view_type.name
        self.requires_auth = view_type.requires_auth
        self.max_body_size = view_type.max_body_size
        self._view_type = view_type
        self._active = active

    def register(
        self, hass: HomeAssistant, app: web.Application, router: web.UrlDispatcher
    ) -> list[AbstractRoute]:
        """Use HA's view wrapper without its automatic configured CORS policy."""
        assert self.url is not None
        routes = []
        for method in ("get", "post"):
            if not hasattr(self._view_type, method):
                continue

            @_safe_errors
            async def dispatch(
                request: web.Request, _method: str = method, **params: str
            ) -> web.Response:
                if (view := self._active.get(self._view_type)) is None:
                    raise RequestError(503, "unavailable")
                return await getattr(view, _method)(request, **params)

            wrapped = request_handler_factory(hass, self, dispatch)
            routes.append(
                router.add_route(method.upper(), self.url, wrapped, name=self.name)
            )
        return routes


class DashboardShellView(DashboardView):
    """Serve the same application shell for every valid dashboard path."""

    url = f"{SHELL_PATH}/{{dashboard_id}}"
    name = "restricted_dashboard:shell"

    @_safe_errors
    async def get(self, request: web.Request, dashboard_id: str) -> web.Response:
        self._boundary(request, check_fetch_site=False)
        if not is_alias(dashboard_id):
            raise RequestError(404, "not_found")
        return web.Response(
            body=self.html, content_type="text/html", headers=_SHELL_HEADERS
        )


class SonosFrameView(DashboardView):
    """Serve the isolated frame used by the optional Sonos Card."""

    url = f"{SHELL_PATH}/assets/sonos-frame.html"
    name = "restricted_dashboard:sonos-frame"

    @_safe_errors
    async def get(self, request: web.Request) -> web.FileResponse:
        self._boundary(request, check_fetch_site=False)
        return web.FileResponse(_FRONTEND / "sonos-frame.html", headers=_FRAME_HEADERS)


class SonosBundleView(DashboardView):
    """Serve the pinned public module to the sandbox's opaque origin."""

    url = f"{SHELL_PATH}/assets/vendors/{_SONOS_BUNDLE}"
    name = "restricted_dashboard:sonos-bundle"

    async def get(self, _request: web.Request) -> web.FileResponse:
        return web.FileResponse(
            _FRONTEND / "vendors" / _SONOS_BUNDLE,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=31536000, immutable",
                "Content-Type": "text/javascript",
                "Cross-Origin-Resource-Policy": "cross-origin",
                "X-Content-Type-Options": "nosniff",
            },
        )


class DashboardStateView(DashboardView):
    """Expose the current scoped state and a matching CSRF proof."""

    url = f"{API_PATH}/{{dashboard_id}}/state"
    name = "restricted_dashboard:state"

    def __init__(
        self,
        hass: HomeAssistant,
        settings: Settings,
        credentials: CredentialStore,
        html: bytes,
        timers: SleepTimers,
    ) -> None:
        super().__init__(hass, settings, credentials, html, timers)
        self.forecasts = DailyForecasts(hass)

    @_safe_errors
    async def get(self, request: web.Request, dashboard_id: str) -> web.Response:
        client, origin = self._boundary(request)
        self._allow("state_ip", client)
        dashboard = self._dashboard(dashboard_id, origin)
        if dashboard is None:
            raise self._pairing_required(dashboard_id, origin, client)
        if dashboard.access_mode == "paired":
            digest = self._session(request, dashboard_id, origin)
            if digest is None:
                raise self._pairing_required(dashboard_id, origin, client)
            self._allow("state_session", digest)
            purpose, key = "session", digest.hex()
        else:
            purpose, key = "local", client

        result = state_snapshot(self.hass, dashboard)
        if (
            dashboard.kids
            and dashboard.kids.weather
            and (days := self.forecasts.snapshot(dashboard.kids.weather))
        ):
            result["kids"]["forecast"] = days
        if timer := self.timers.snapshot(dashboard_id):
            result["sleep_timer"] = timer
        result["access_mode"] = dashboard.access_mode
        result["csrf_token"] = self.credentials.csrf_token(
            purpose, dashboard_id, origin, key
        )
        return _json(result)


class DashboardMutationView(DashboardView):
    """Exchange credentials, execute scoped actions, or log out."""

    url = f"{API_PATH}/{{dashboard_id}}/{{operation:pair|action|logout|music|artwork|timer}}"
    name = "restricted_dashboard:mutation"

    def __init__(
        self,
        hass: HomeAssistant,
        settings: Settings,
        credentials: CredentialStore,
        html: bytes,
        timers: SleepTimers,
    ) -> None:
        super().__init__(hass, settings, credentials, html, timers)
        self.library = MusicLibrary()

    @_safe_errors
    async def post(
        self, request: web.Request, dashboard_id: str, operation: str
    ) -> web.Response:
        client, origin = self._boundary(request)
        ip_budget = {
            "pair": "pair_ip",
            "music": "music_ip",
        }.get(operation, "mutation_ip")
        self._allow(ip_budget, client)
        dashboard = self._dashboard(dashboard_id, origin)
        paired = dashboard is None or dashboard.access_mode == "paired"

        if operation == "pair":
            if not paired:
                raise RequestError(403, "action_forbidden")
            self._check_csrf(
                request,
                self.credentials.csrf_token("pair", dashboard_id, origin, client),
            )
            self._allow("pair_dashboard", dashboard_id)
            return await self._pair(request, dashboard_id, origin)

        digest = self._session(request, dashboard_id, origin) if paired else None
        if dashboard is None or (paired and digest is None):
            raise self._pairing_required(dashboard_id, origin, client)
        if digest is not None:
            self._allow(
                "music_session" if operation == "music" else "mutation_session",
                digest,
            )
        purpose, key = (
            ("session", digest.hex()) if digest is not None else ("local", client)
        )
        proof = self.credentials.csrf_token(purpose, dashboard_id, origin, key)
        self._check_csrf(request, proof)

        def still_authorized() -> bool:
            return (
                not self.credentials.closed
                and self.settings.dashboards.get(dashboard_id) is dashboard
                and (
                    digest is None
                    or self._session(request, dashboard_id, origin) == digest
                )
            )

        payload = await _json_body(request)
        if self.credentials.closed:
            raise RequestError(503, "unavailable")
        if not still_authorized():
            raise self._pairing_required(dashboard_id, origin, client)
        if operation == "logout":
            if digest is None or payload:
                raise RequestError(400, "invalid_request")
            self.credentials.revoke_session(dashboard_id, digest)
            response = _json()
            response.set_cookie(
                SESSION_COOKIE,
                "",
                path=f"{API_PATH}/{dashboard_id}/",
                max_age=0,
                secure=True,
                httponly=True,
                samesite="Strict",
            )
            return response

        if operation == "timer":
            await self.timers.async_set(dashboard_id, payload, origin, digest)
            timer = self.timers.snapshot(dashboard_id)
            return _json({"sleep_timer": timer} if timer else {})

        if operation == "artwork":
            alias = payload.get("target")
            if payload.keys() != {"target", "artwork"} or not isinstance(alias, str):
                raise RequestError(400, "invalid_request")
            player = dashboard.players.get(alias)
            entity = sonos_artwork_player(self.hass, player) if player else None
            if (
                not entity
                or not payload["artwork"]
                or entity.media_image_hash != payload["artwork"]
            ):
                raise RequestError(403, "action_forbidden")
            try:
                async with asyncio.timeout(6):
                    data, mime = await entity.async_get_media_image()
            except TimeoutError, OSError, HomeAssistantError:
                return _json({})
            if not still_authorized():
                raise self._pairing_required(dashboard_id, origin, client)
            if (
                sonos_artwork_player(self.hass, player) is not entity
                or entity.media_image_hash != payload["artwork"]
                or not data
                or len(data) > 2_000_000
                or mime not in ("image/jpeg", "image/png", "image/webp")
            ):
                return _json({})
            encoded = base64.b64encode(data).decode("ascii")
            return _json({"image": f"data:{mime};base64,{encoded}"})

        if operation == "music":
            result = await self.library.async_request(
                self.hass, dashboard, payload, session=proof, authorize=still_authorized
            )
            if not still_authorized():
                raise self._pairing_required(dashboard_id, origin, client)
            return _json(result)

        await async_execute_action(
            self.hass, dashboard, payload, authorize=still_authorized
        )
        return _json()

    async def _pair(
        self, request: web.Request, dashboard_id: str, origin: str
    ) -> web.Response:
        payload = await _json_body(request)
        if payload.keys() != {"code"} or not isinstance(code := payload["code"], str):
            raise RequestError(400, "invalid_request")
        if self.credentials.closed:
            raise RequestError(503, "unavailable")
        try:
            credential = self.credentials.exchange(dashboard_id, origin, code)
        except OverflowError:
            raise RequestError(429, "session_limit") from None
        if credential is None:
            raise RequestError(401, "invalid_pairing_code")

        response = _json()
        response.set_cookie(
            SESSION_COOKIE,
            credential,
            path=f"{API_PATH}/{dashboard_id}/",
            max_age=SESSION_LIFETIME,
            secure=True,
            httponly=True,
            samesite="Strict",
        )
        return response


class AdminView(DashboardView):
    """Require both Core's authentication and a direct administrator request."""

    requires_auth = True

    def _admin_origin(self, request: web.Request) -> str:
        client, origin = self._boundary(request)
        self._allow("admin_ip", client)
        auth_headers = request.headers.getall("Authorization", [])
        user = request.get(KEY_HASS_USER)
        # HA validates the bearer before dispatch. Require non-ambient authentication
        # explicitly rather than accepting a signed URL or a transport/system user.
        if (
            len(auth_headers) != 1
            or not auth_headers[0].startswith("Bearer ")
            or user is None
            or not user.is_admin
        ):
            raise RequestError(403, "admin_required")
        return origin


class DashboardAdminView(AdminView):
    """Manage a dashboard through HA's authenticated administrator API."""

    url = f"{API_PATH}/{{dashboard_id}}/admin/{{operation:pair|revoke}}"
    name = "restricted_dashboard:admin"

    @_safe_errors
    async def post(
        self, request: web.Request, dashboard_id: str, operation: str
    ) -> web.Response:
        origin = self._admin_origin(request)
        dashboard = self._dashboard(dashboard_id, origin)
        if dashboard is None:
            raise RequestError(404, "not_found")
        if dashboard.access_mode != "paired":
            raise RequestError(403, "action_forbidden")
        if await _json_body(request):
            raise RequestError(400, "invalid_request")
        if self.credentials.closed:
            raise RequestError(503, "unavailable")
        if self.settings.dashboards.get(dashboard_id) is not dashboard:
            raise RequestError(409, "stale_revision")
        if operation == "pair":
            return _json(
                {
                    "code": self.credentials.issue_code(dashboard_id),
                    "expires_in": PAIR_LIFETIME,
                }
            )
        self.credentials.revoke_dashboard(dashboard_id)
        return _json()


class DashboardEditorView(AdminView):
    """Read or edit a single room using the signed-in HA administrator's session."""

    url = f"{API_PATH}/admin/config"
    name = "restricted_dashboard:editor"
    max_body_size = 65536

    def __init__(self, editor: DashboardEditor, timers: SleepTimers) -> None:
        super().__init__(editor.hass, editor.settings, editor.credentials, b"", timers)
        self.editor = editor

    def _authorize(self, request: web.Request) -> None:
        origin = self._admin_origin(request)
        if not origin.startswith("https://"):
            raise RequestError(403, "https_required")

    @_safe_errors
    async def get(self, request: web.Request) -> web.Response:
        self._authorize(request)
        return _json(self.editor.snapshot())

    @_safe_errors
    async def post(self, request: web.Request) -> web.Response:
        self._authorize(request)
        payload = await _json_body(request, self.max_body_size)
        if self.credentials.closed:
            raise RequestError(503, "unavailable")
        if (operation := payload.get("operation")) in ("accounts", "music_accounts"):
            entity = payload.get("entity_id")
            fields = {"operation", "entity_id"}
            if operation == "music_accounts":
                fields.add("spotify")
            if (
                payload.keys() != fields
                or not isinstance(entity, str)
                or not entity.startswith("media_player.")
                or not valid_entity_id(entity)
                or (
                    operation == "music_accounts"
                    and type(payload["spotify"]) is not bool
                )
            ):
                raise RequestError(400, "invalid_request")
            if operation == "music_accounts":
                accounts = await async_music_accounts(
                    self.hass, entity, spotify=payload["spotify"]
                )
            else:
                accounts = await async_spotify_accounts(self.hass, entity)
            if self.credentials.closed:
                raise RequestError(503, "unavailable")
            return _json({"accounts": accounts})
        try:
            # Finish the durable update even if the administrator closes the tab.
            await asyncio.shield(
                self.hass.async_create_task(self.editor.async_change(payload))
            )
        except StaleRevision:
            raise RequestError(409, "stale_revision") from None
        except validation.Invalid, ValueError, TypeError:
            raise RequestError(400, "invalid_configuration") from None
        except HomeAssistantError, OSError:
            raise RequestError(503, "storage_error") from None
        return _json(self.editor.snapshot())
