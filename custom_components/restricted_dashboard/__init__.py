"""Set up Restricted Dashboard from Home Assistant's YAML configuration."""

from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.typing import ConfigType

from .auth import CredentialStore
from .config import CONFIG_SCHEMA as CONFIG_SCHEMA
from .config import parse_config
from .const import DOMAIN, SHELL_PATH
from .views import (
    DashboardAdminView,
    DashboardMutationView,
    DashboardShellView,
    DashboardStateView,
)

_FRONTEND = Path(__file__).parent / "frontend"
_ASSETS = ("app.js", "style.css", "locales/en.json", "locales/de.json")


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register local assets and scoped routes."""
    if DOMAIN not in config:
        return True

    settings = parse_config(config[DOMAIN])
    credentials = CredentialStore()
    html = await hass.async_add_executor_job((_FRONTEND / "index.html").read_bytes)
    await hass.http.async_register_static_paths(
        [
            StaticPathConfig(
                f"{SHELL_PATH}/assets/{asset}", str(_FRONTEND / asset), False
            )
            for asset in _ASSETS
        ]
    )
    for view in (
        DashboardShellView,
        DashboardStateView,
        DashboardMutationView,
        DashboardAdminView,
    ):
        hass.http.register_view(view(hass, settings, credentials, html))

    @callback
    def close_credentials(_event: Event) -> None:
        """Invalidate in-memory sessions before Core stops."""
        credentials.close()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, close_credentials)
    return True
