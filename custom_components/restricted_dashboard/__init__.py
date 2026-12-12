"""Set up Restricted Dashboard from a config entry or existing YAML."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.typing import ConfigType
from homeassistant.util.hass_dict import HassKey

from .auth import CredentialStore
from .config import CONFIG_SCHEMA as CONFIG_SCHEMA
from .config import Settings, parse_config
from .const import DOMAIN, PANEL_PATH, SHELL_PATH, YAML_CONFIGURED
from .editor import DashboardEditor
from .timers import SleepTimers
from .views import (
    DashboardAdminView,
    DashboardEditorView,
    DashboardMutationView,
    DashboardRoute,
    DashboardShellView,
    DashboardStateView,
    DashboardView,
    SonosBundleView,
    SonosFrameView,
)

_FRONTEND = Path(__file__).parent / "frontend"
_ASSETS = (
    "app.js",
    "kids.js",
    "kids.css",
    "kids-music.js",
    "kids-music.css",
    "style.css",
    "editor.js",
    "editor.css",
    "sonos-frame.js",
    "locales/en.json",
    "locales/de.json",
)
_GUEST_AND_PAIRING_VIEWS = (
    DashboardShellView,
    DashboardStateView,
    DashboardMutationView,
    DashboardAdminView,
    SonosFrameView,
    SonosBundleView,
)


@dataclass(slots=True)
class DashboardSite:
    """Hold the routes for one currently configured dashboard installation."""

    html: bytes
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    views: dict[type[DashboardView], DashboardView] = field(default_factory=dict)
    editor: DashboardEditor | None = None
    entry_id: str | None = None

    def close(self) -> None:
        """Invalidate sessions and discard pending music references."""
        if self.editor is not None:
            self.editor.credentials.close()
        if isinstance(
            view := self.views.get(DashboardMutationView), DashboardMutationView
        ):
            view.library.close()
            view.timers.close()
        if isinstance(state := self.views.get(DashboardStateView), DashboardStateView):
            state.forecasts.close()
        self.views.clear()


_DATA_SITE = HassKey[DashboardSite]("restricted_dashboard_site")


async def _async_activate(
    hass: HomeAssistant, settings: Settings, entry_id: str | None = None
) -> bool:
    site = hass.data[_DATA_SITE]
    async with site.lock:
        if site.editor is not None:
            return False
        credentials = CredentialStore()
        editor = DashboardEditor(hass, settings, credentials)
        await editor.async_load()
        if hass.is_stopping:
            return False
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_PATH,
            webcomponent_name="restricted-dashboard-editor",
            sidebar_title="Restricted Dashboard",
            sidebar_icon="mdi:tablet-dashboard",
            module_url=f"{SHELL_PATH}/assets/editor.js",
            require_admin=True,
            config_panel_domain=DOMAIN if entry_id is not None else None,
        )
        timers = SleepTimers(hass, settings, credentials)
        site.views.update(
            (view, view(hass, settings, credentials, site.html, timers))
            for view in _GUEST_AND_PAIRING_VIEWS
        )
        site.views[DashboardEditorView] = DashboardEditorView(editor, timers)
        site.editor = editor
        site.entry_id = entry_id
    return True


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register routes once, allowing config entries to be loaded and unloaded."""
    hass.data[YAML_CONFIGURED] = DOMAIN in config
    html = await hass.async_add_executor_job((_FRONTEND / "index.html").read_bytes)
    site = hass.data[_DATA_SITE] = DashboardSite(html)
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                f"{SHELL_PATH}/assets/{asset}", str(_FRONTEND / asset), False
            )
            for asset in _ASSETS
        ]
    )
    for view in (*_GUEST_AND_PAIRING_VIEWS, DashboardEditorView):
        hass.http.register_view(DashboardRoute(view, site.views))

    @callback
    def close_credentials(_event: Event) -> None:
        """Invalidate in-memory sessions before Core stops."""
        site.close()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, close_credentials)

    if DOMAIN in config:
        return await _async_activate(hass, parse_config(config[DOMAIN]))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Load the admin editor using the allowlists entered in the setup form."""
    if hass.data[YAML_CONFIGURED]:
        return True
    settings = parse_config({**entry.data, "dashboards": {}})
    return await _async_activate(hass, settings, entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Close the config entry's editor and sessions before allowing reload."""
    site = hass.data[_DATA_SITE]
    async with site.lock:
        if site.entry_id == entry.entry_id and site.editor is not None:
            site.close()
            frontend.async_remove_panel(hass, PANEL_PATH)
            await site.editor.async_close()
            site.editor = None
            site.entry_id = None
    return True
