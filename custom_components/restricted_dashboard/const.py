"""Constants for Restricted Dashboard."""

from homeassistant.util.hass_dict import HassKey

DOMAIN = "restricted_dashboard"
PANEL_PATH = "restricted-dashboard-admin"
YAML_CONFIGURED = HassKey[bool]("restricted_dashboard_yaml_configured")
SHELL_PATH = "/restricted-dashboard"
API_PATH = "/api/restricted_dashboard"
SESSION_COOKIE = "__Secure-restricted_dashboard"
CSRF_HEADER = "X-CSRF-Token"

PAIR_LIFETIME = 5 * 60
SESSION_LIFETIME = 7 * 24 * 60 * 60
MAX_REQUEST_BYTES = 2048
