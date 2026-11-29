"""Flight Watch (Flygbevakning): follows flights from your calendars and notifies chosen phones.

Calendar events with a line like "Flight: QR168 ARN→DOH 2026-11-12 14:55" are watched. Near departure or
landing, Flightradar24 (optional HACS integration), Swedavia's open board and the other airport's own open
board are read, and a notification is sent when the time, status, gate or baggage belt changes.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.start import async_at_started

from .const import DEFAULTS, DOMAIN, FR24_EVENTS
from .watcher import Watcher

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


def entry_conf(entry: ConfigEntry) -> dict:
    return {**DEFAULTS, **entry.data, **entry.options}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    watcher = Watcher(hass, entry_conf(entry))
    await watcher.async_load()
    hass.data.setdefault(DOMAIN, {})["watcher"] = watcher
    entry.runtime_data = watcher

    async def _scan(*_: Any) -> None:
        await watcher.scan_calendars()
        await watcher.poll()

    async def _rescan(*_: Any) -> None:
        await watcher.scan_calendars()

    for ev_type in FR24_EVENTS:
        entry.async_on_unload(hass.bus.async_listen(ev_type, watcher.on_fr24))
    # The "Show in the car" button on the notifications.
    entry.async_on_unload(hass.bus.async_listen("mobile_app_notification_action", watcher.on_action))
    entry.async_on_unload(async_track_time_change(hass, watcher.poll, minute=list(range(0, 60, 5)), second=15))
    entry.async_on_unload(async_track_time_change(hass, _rescan, minute=[3, 33], second=0))
    entry.async_on_unload(entry.add_update_listener(_reload))

    async def _svc_refresh(call: ServiceCall) -> dict:
        watcher._cache.clear()
        await _scan()
        return {"flights": watcher.upcoming()}

    async def _svc_details(call: ServiceCall) -> dict:
        """What Flightradar24 knows about gate/baggage/terminal for a tracked flight."""
        info = await watcher.fr24_details(str(call.data.get("flight", "")).upper())
        return info or {"error": "the flight is not tracked in Flightradar24 right now"}

    hass.services.async_register(DOMAIN, "refresh", _svc_refresh, supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(
        DOMAIN, "details", _svc_details, schema=vol.Schema({vol.Required("flight"): cv.string}),
        supports_response=SupportsResponse.ONLY,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    from .panel import async_setup_panel  # noqa: PLC0415

    try:
        await async_setup_panel(hass)
    except Exception:  # noqa: BLE001
        _LOGGER.exception("The Flights page could not be started")

    # Right away when Home Assistant is running, otherwise once it has started (safe to unload either way).
    entry.async_on_unload(async_at_started(hass, _scan))
    return True


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        from .panel import async_remove_panel  # noqa: PLC0415

        async_remove_panel(hass)
        for svc in ("refresh", "details"):
            hass.services.async_remove(DOMAIN, svc)
        hass.data.get(DOMAIN, {}).pop("watcher", None)
    return ok
