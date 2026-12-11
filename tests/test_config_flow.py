"""Verify the native setup and network reconfiguration forms."""

from types import MappingProxyType
from unittest.mock import Mock

import pytest
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntries,
    ConfigEntry,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.restricted_dashboard.config_flow import (
    RestrictedDashboardConfigFlow,
)
from custom_components.restricted_dashboard.const import (
    DOMAIN,
    PANEL_PATH,
    YAML_CONFIGURED,
)

_VALID_INPUT = {
    "allowed_networks": " 192.168.50.0/24\n\n2001:DB8::/32\n192.168.50.0/24",
    "allowed_origins": "HTTPS://HA.example.test:443\nhttp://ha.example.test:8123",
}
_CANONICAL = {
    "allowed_networks": ["192.168.50.0/24", "2001:db8::/32"],
    "allowed_origins": ["http://ha.example.test:8123", "https://ha.example.test"],
}


@pytest.fixture
async def flow(tmp_path):
    """Run config flow steps with a real Core entry manager."""
    hass = HomeAssistant(str(tmp_path))
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    flow = RestrictedDashboardConfigFlow()
    flow.hass = hass
    flow.context = {"source": SOURCE_USER}
    flow.flow_id = "test-flow"
    flow.handler = DOMAIN
    return flow


async def test_setup_form_requires_explicit_access(flow):
    result = await flow.async_step_user()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}
    schema = result["data_schema"]
    assert {str(marker) for marker in schema.schema} == set(_VALID_INPUT)
    assert all(selector.config["multiline"] for selector in schema.schema.values())
    assert all(not marker.description for marker in schema.schema)


@pytest.mark.parametrize(
    ("updates", "errors"),
    [
        (
            {"allowed_networks": " \n", "allowed_origins": "\n"},
            {
                "allowed_networks": "invalid_networks",
                "allowed_origins": "invalid_origins",
            },
        ),
        (
            {"allowed_networks": "192.168.50.12/24"},
            {"allowed_networks": "invalid_networks"},
        ),
        (
            {"allowed_origins": "https://ha.example.test/path"},
            {"allowed_origins": "invalid_origins"},
        ),
        (
            {"allowed_origins": "http://ha.example.test"},
            {"allowed_origins": "https_required"},
        ),
    ],
)
async def test_setup_rejects_invalid_access_and_keeps_inputs(flow, updates, errors):
    user_input = _VALID_INPUT | updates
    result = await flow.async_step_user(user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors
    assert {
        str(marker): marker.description["suggested_value"]
        for marker in result["data_schema"].schema
    } == user_input


async def test_setup_normalizes_networks_and_links_to_component_editor(flow):
    result = await flow.async_step_user(_VALID_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == _CANONICAL
    assert result["description_placeholders"] == {"editor_path": f"/{PANEL_PATH}"}


async def test_yaml_settings_take_precedence(flow):
    flow.hass.data[YAML_CONFIGURED] = True
    for handler in (flow.async_step_user, flow.async_step_reconfigure):
        result = await handler()
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "configured_in_yaml"


async def test_reconfigure_prefills_and_reloads_when_access_changes(flow, monkeypatch):
    entries = flow.hass.config_entries
    entry = ConfigEntry(
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title="Restricted Dashboard",
        data=_CANONICAL,
        options={},
        source=SOURCE_USER,
        unique_id=None,
        discovery_keys=MappingProxyType({}),
        subentries_data=None,
    )
    entries._entries[entry.entry_id] = entry
    flow.context = {"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    reload_entry = Mock()
    monkeypatch.setattr(entries, "async_schedule_reload", reload_entry)

    result = await flow.async_step_reconfigure()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert {
        str(marker): marker.description["suggested_value"]
        for marker in result["data_schema"].schema
    } == {key: "\n".join(items) for key, items in _CANONICAL.items()}

    result = await flow.async_step_reconfigure(_VALID_INPUT)
    assert result["reason"] == "reconfigure_successful"
    reload_entry.assert_not_called()

    result = await flow.async_step_reconfigure(
        _VALID_INPUT | {"allowed_networks": "192.168.51.0/24"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == _CANONICAL | {"allowed_networks": ["192.168.51.0/24"]}
    reload_entry.assert_called_once_with(entry.entry_id)
