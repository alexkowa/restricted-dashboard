"""Configure Restricted Dashboard through Home Assistant."""

from typing import Any, override

import probatio as validation
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.selector import TextSelector

from .config import parse_config
from .const import DOMAIN, PANEL_PATH, YAML_CONFIGURED

_FIELDS = {
    "allowed_networks": "invalid_networks",
    "allowed_origins": "invalid_origins",
}
_FORM_SCHEMA = validation.Schema(
    {validation.Required(field): TextSelector({"multiline": True}) for field in _FIELDS}
)


def _validate_form(
    user_input: dict[str, Any],
) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Validate the form with the same network and origin rules as YAML."""
    raw = {}
    errors = {}
    for field, error in _FIELDS.items():
        raw[field] = [
            line.strip()
            for line in user_input.get(field, "").splitlines()
            if line.strip()
        ]
        if not raw[field]:
            errors[field] = error
    if errors:
        return {}, errors

    try:
        settings = parse_config({**raw, "dashboards": {}})
    except validation.MultipleInvalid as err:
        for error in err.errors:
            if error.path and error.path[0] in _FIELDS:
                field = error.path[0]
                errors[field] = _FIELDS[field]
        return {}, errors or {"base": "invalid_configuration"}
    except validation.Invalid:
        return {}, {"base": "invalid_configuration"}

    if not any(origin.startswith("https://") for origin in settings.allowed_origins):
        return {}, {"allowed_origins": "https_required"}
    return {
        "allowed_networks": list(
            dict.fromkeys(str(network) for network in settings.allowed_networks)
        ),
        "allowed_origins": sorted(settings.allowed_origins),
    }, {}


class RestrictedDashboardConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up or reconfigure the approved dashboard networks and addresses."""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask the administrator for explicit dashboard network access."""
        if self.hass.data.get(YAML_CONFIGURED, False):
            return self.async_abort(reason="configured_in_yaml")

        errors = {}
        if user_input is not None:
            data, errors = _validate_form(user_input)
            if not errors:
                return self.async_create_entry(
                    title="Restricted Dashboard",
                    data=data,
                    description_placeholders={"editor_path": f"/{PANEL_PATH}"},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_FORM_SCHEMA, user_input),
            errors=errors,
            last_step=True,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update the allowed networks and origins for a UI-managed entry."""
        if self.hass.data.get(YAML_CONFIGURED, False):
            return self.async_abort(reason="configured_in_yaml")

        entry = self._get_reconfigure_entry()
        errors = {}
        if user_input is None:
            suggested = {field: "\n".join(entry.data[field]) for field in _FIELDS}
        else:
            suggested = user_input
            data, errors = _validate_form(user_input)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data=data, reload_even_if_entry_is_unchanged=False
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(_FORM_SCHEMA, suggested),
            errors=errors,
            last_step=True,
        )
