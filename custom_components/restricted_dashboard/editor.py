"""Persistent dashboard overrides shared by the admin editor and guest views."""

import asyncio
import hashlib
import json
import re
import secrets
from dataclasses import asdict
from pathlib import Path
from typing import Any

import probatio as validation
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from .auth import CredentialStore
from .config import PLAYER_PROVIDERS, Dashboard, Settings, is_alias, parse_config
from .const import DOMAIN
from .kids import is_temperature
from .permissions import SHADE_CLASSES


class StaleRevision(Exception):
    """The editor's copy predates another save or restart."""


def _serialize(dashboard: Dashboard) -> dict:
    """Return a JSON round-trippable mapping in the YAML input format."""
    raw = asdict(dashboard)
    raw["scripts"] = {
        alias: script.entity_id for alias, script in dashboard.scripts.items()
    }
    for optional in ("spotify", "music_library", "kids"):
        if raw[optional] is None:
            del raw[optional]
    for group in ("lights", "players", "covers"):
        for target in raw[group].values():
            target["actions"] = list(target["actions"])
    for player in raw["players"].values():
        if not player["sonos_card"]:
            del player["sonos_card"]
    return raw


def _fingerprint(dashboard: Dashboard) -> str:
    data = json.dumps(_serialize(dashboard), sort_keys=True).encode()
    return hashlib.sha256(data).hexdigest()


def _choices(hass: HomeAssistant) -> dict[str, list[dict[str, str]]]:
    """Only administrators receive entity IDs and registry-derived choices."""
    choices = {
        key: []
        for key in (
            "lights",
            "covers",
            "scripts",
            "weather",
            "calendar",
            "temperature",
            *PLAYER_PROVIDERS,
        )
    }
    for state in hass.states.async_all(
        ["light", "cover", "media_player", "script", "weather", "sensor", "calendar"]
    ):
        if state.domain in ("weather", "calendar"):
            key = state.domain
        elif state.domain == "sensor":
            if not is_temperature(state):
                continue
            key = "temperature"
        elif state.domain in ("light", "script"):
            key = f"{state.domain}s"
        else:
            entry = er.async_get(hass).async_get(state.entity_id)
            if entry is None or entry.disabled:
                continue
            if state.domain == "cover":
                if (
                    entry.platform != "overkiz"
                    or entry.original_device_class not in SHADE_CLASSES
                ):
                    continue
                key = "covers"
            elif entry.platform in PLAYER_PROVIDERS:
                key = entry.platform
            else:
                continue
        choices[key].append({"id": state.entity_id, "name": state.name})
    for items in choices.values():
        items.sort(key=lambda item: item["name"].casefold())
    return choices


class DashboardEditor:
    """Commit one validated dashboard at a time without rewriting configuration.yaml."""

    def __init__(
        self, hass: HomeAssistant, settings: Settings, credentials: CredentialStore
    ) -> None:
        self.hass = hass
        self.settings = settings
        self.credentials = credentials
        self._store = Store[dict](
            hass, 1, f"{DOMAIN}.dashboards", private=True, atomic_writes=True
        )
        self._lock = asyncio.Lock()
        self._revision = secrets.token_hex(16)
        self._seeds = {
            key: _fingerprint(value) for key, value in settings.dashboards.items()
        }
        self._changes: dict[str, dict] = {}

    def _parse(self, key: str, raw: dict) -> Dashboard:
        return parse_config(
            {
                "allowed_networks": [
                    str(network) for network in self.settings.allowed_networks
                ],
                "allowed_origins": sorted(self.settings.allowed_origins),
                "dashboards": {key: raw},
            }
        ).dashboards[key]

    async def _persist(self, changes: dict) -> None:
        await self._store.async_save(changes)
        # Core's Store can log a failed disk write without raising it to the caller.
        if await self._store.async_load() != changes:
            raise HomeAssistantError("Could not verify saved dashboard configuration")

    def _has_unreadable_store(self) -> bool:
        # Store also returns None for an empty envelope or a file it has moved
        # aside after a decoding failure. Do not silently restore YAML grants.
        path = Path(self._store.path)
        return path.exists() or any(path.parent.glob(path.name + ".corrupt.*"))

    async def async_load(self) -> None:
        """A changed or removed YAML seed invalidates only its own override."""
        saved = await self._store.async_load()
        if saved is None:
            if await self.hass.async_add_executor_job(self._has_unreadable_store):
                raise HomeAssistantError(
                    "Restore Restricted Dashboard storage from backup"
                )
            return
        if not isinstance(saved, dict):
            raise HomeAssistantError("Invalid Restricted Dashboard storage")
        for key, change in saved.items():
            if (
                not is_alias(key)
                or not isinstance(change, dict)
                or change.keys() != {"seed", "dashboard"}
            ):
                raise HomeAssistantError("Invalid Restricted Dashboard configuration")
            seed = change["seed"]
            if seed is not None and (
                not isinstance(seed, str) or not re.fullmatch(r"[a-f0-9]{64}", seed)
            ):
                raise HomeAssistantError("Invalid Restricted Dashboard seed")
            if seed != self._seeds.get(key):
                continue
            if change["dashboard"] is None:
                self.settings.dashboards.pop(key, None)
            else:
                self.settings.dashboards[key] = self._parse(key, change["dashboard"])
            self._changes[key] = change
        if self._changes != saved:
            await self._persist(self._changes)

    async def async_close(self) -> None:
        """Revoke runtime credentials and wait for any active save to finish."""
        self.credentials.close()
        async with self._lock:
            pass

    def snapshot(self) -> dict[str, Any]:
        """Get the current administrator view without network or auth secrets."""
        return {
            "revision": self._revision,
            "dashboards": {
                key: _serialize(value)
                for key, value in self.settings.dashboards.items()
            },
            "choices": _choices(self.hass),
        }

    async def async_change(self, payload: dict) -> None:
        """Serialize concurrent writes and revoke access before publishing a change."""
        operation = payload.get("operation")
        key = payload.get("dashboard_id")
        fields = {"revision", "operation", "dashboard_id"}
        if operation in ("create", "update"):
            fields.add("dashboard")
        elif operation != "delete":
            raise validation.Invalid("Invalid editor operation")
        if payload.keys() != fields or not is_alias(key):
            raise validation.Invalid("Invalid dashboard request")
        async with self._lock:
            if self.credentials.closed:
                raise HomeAssistantError("Integration is stopping")
            current = self.settings.dashboards.get(key)
            if payload["revision"] != self._revision or (current is None) != (
                operation == "create"
            ):
                raise StaleRevision
            dashboard = (
                None
                if operation == "delete"
                else self._parse(key, payload["dashboard"])
            )
            if current == dashboard:
                return
            changes = self._changes.copy()
            if dashboard is None and key not in self._seeds:
                del changes[key]
            else:
                changes[key] = {
                    "seed": self._seeds.get(key),
                    "dashboard": _serialize(dashboard) if dashboard else None,
                }
            await self._persist(changes)
            self._changes = changes
            self.credentials.change_dashboard(
                key,
                local=dashboard is not None and dashboard.access_mode == "local_only",
            )
            if dashboard is None:
                del self.settings.dashboards[key]
            else:
                self.settings.dashboards[key] = dashboard
            self._revision = secrets.token_hex(16)
