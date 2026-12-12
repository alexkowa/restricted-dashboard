"""One revocable sleep timer per room, independent of browser activity."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from time import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from .actions import ActionError, async_execute_action, async_validate_action
from .auth import CredentialStore
from .config import Settings, is_alias


@dataclass(slots=True)
class _Timer:
    target: str
    ends_at: int
    authorized: Callable[[], bool]
    cancel: Callable[[], None]


class SleepTimers:
    """Hold only in-memory timers bound to the initiating dashboard and output."""

    def __init__(
        self, hass: HomeAssistant, settings: Settings, credentials: CredentialStore
    ) -> None:
        self.hass = hass
        self.settings = settings
        self.credentials = credentials
        self._timers: dict[str, _Timer] = {}

    def close(self) -> None:
        """Drop all timers when the integration stops or reloads."""
        for timer in self._timers.values():
            timer.cancel()
        self._timers.clear()

    def snapshot(self, room: str) -> dict[str, Any] | None:
        """Only report live timers, never the physical output or session."""
        if (timer := self._timers.get(room)) is None:
            return None
        if not timer.authorized():
            self._timers.pop(room).cancel()
            return None
        return {"target": timer.target, "ends_at": timer.ends_at}

    async def async_set(
        self, room: str, payload: dict[str, Any], origin: str, digest: bytes | None
    ) -> None:
        """Validate an explicit pause permission before replacing a room timer."""
        alias, minutes = payload.get("target"), payload.get("minutes")
        if (
            payload.keys() != {"target", "minutes"}
            or not is_alias(alias)
            or type(minutes) is not int
            or minutes not in (0, 15, 30, 45, 60)
        ):
            raise ActionError(400, "invalid_action")
        dashboard = self.settings.dashboards[room]
        player = dashboard.players.get(alias)
        if (
            not dashboard.kids
            or not dashboard.kids.sleep_timer
            or not player
            or "pause" not in player.actions
        ):
            raise ActionError(403, "action_forbidden")

        previous = self._timers.get(room)
        if minutes == 0:
            # Even an unavailable or grouped speaker's timer can be cancelled.
            if previous:
                if previous.target != alias:
                    raise ActionError(409, "stale_revision")
                self._timers.pop(room).cancel()
            return

        registry = er.async_get(self.hass)
        entry = registry.async_get(player.entity_id)
        if entry is None:
            raise ActionError(503, "target_unavailable")

        def authorized() -> bool:
            return (
                not self.credentials.closed
                and self.settings.dashboards.get(room) is dashboard
                and dashboard.players.get(alias) is player
                and registry.async_get(player.entity_id) is entry
                and (
                    dashboard.access_mode == "local_only"
                    or (
                        digest is not None
                        and self.credentials.session_valid(room, origin, digest)
                    )
                )
            )

        pause = {"target": alias, "action": "pause"}
        await async_validate_action(self.hass, dashboard, pause)
        if not authorized():
            raise ActionError(401, "pairing_required")
        if self._timers.get(room) is not previous:
            raise ActionError(409, "stale_revision")

        def current() -> bool:
            return self._timers.get(room) is timer and authorized()

        async def expire(_now: datetime) -> None:
            try:
                if current():
                    # Repeat the live provider and topology checks. Recheck the
                    # timer after those awaits, immediately before dispatch.
                    await async_execute_action(
                        self.hass, dashboard, pause, authorize=current
                    )
            except ActionError:
                # A stale output or revoked grant must never be retried later.
                pass
            finally:
                if self._timers.get(room) is timer:
                    del self._timers[room]

        delay = minutes * 60
        timer = _Timer(
            alias,
            int(time()) + delay,
            authorized,
            async_call_later(self.hass, delay, expire),
        )
        self._timers[room] = timer
        if previous:
            previous.cancel()
