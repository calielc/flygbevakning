"""Flight Watch (Flygbevakning): follows flights from your calendars and notifies chosen phones.

Calendar events with a line like "Flight: QR168 ARN→DOH 2026-11-12 14:55" are watched. Near departure or
landing, Flightradar24 (optional HACS integration), Swedavia's open board and the other airport's own open
board are read, and a notification is sent when the time, status, gate or baggage belt changes.
"""

from __future__ import annotations

import logging
from typing import Any


from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.start import async_at_started

from .const import CONF_TRAVELERS, DEFAULTS, DOMAIN, FR24_EVENTS
from .current import current_flight
from .watcher import Watcher

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.DEVICE_TRACKER, Platform.SENSOR]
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

    hass.services.async_register(DOMAIN, "refresh", _svc_refresh, supports_response=SupportsResponse.OPTIONAL)

    async def _svc_parking(call: ServiceCall) -> dict:
        who = [str(call.data["traveler"]).strip()]
        place = str(call.data.get("place") or "").strip()
        if not place:  # off: every upcoming flight of the traveler
            for key, f in list(watcher.flights.items()):
                if f.get("parkering") and set(watcher.travelers_of(f)) & set(who):
                    await watcher.set_parking(key, "")
            return {"flights": []}
        d = call.data
        res = await watcher.attach_parking(
            who, place, str(d.get("address") or ""), str(d["from_date"]) if d.get("from_date") else None,
            str(d["to_date"]) if d.get("to_date") else None, int(d["shuttle_minutes"]) if d.get("shuttle_minutes") else None)
        if isinstance(res, str):
            raise HomeAssistantError(res)
        return {"flights": res}

    hass.services.async_register(DOMAIN, "parking", _svc_parking, supports_response=SupportsResponse.OPTIONAL)

    async def _svc_clear(call: ServiceCall) -> dict:
        name = str(call.data.get("traveler") or "").strip()
        travelers = watcher.conf.get(CONF_TRAVELERS) or []
        traveler = next((x for x in travelers if x.casefold() == name.casefold()), None)
        if not traveler:
            raise ServiceValidationError(f"Unknown traveler: {name!r}. Travelers: {', '.join(travelers)}")
        f = current_flight(watcher, traveler)
        if not f:
            return {"cleared": None}
        await watcher.clear_flight(f, traveler)
        return {"cleared": f["nummer"]}

    async def _svc_set(call: ServiceCall) -> dict:
        name = str(call.data.get("traveler") or "").strip()
        travelers = watcher.conf.get(CONF_TRAVELERS) or []
        traveler = next((x for x in travelers if x.casefold() == name.casefold()), None)
        if not traveler:
            raise ServiceValidationError(f"Unknown traveler: {name!r}. Travelers: {', '.join(travelers)}")
        try:
            return await watcher.set_flight(traveler, str(call.data.get("flight") or ""))
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

    hass.services.async_register(DOMAIN, "set_current_flight", _svc_set, supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "clear_current_flight", _svc_clear, supports_response=SupportsResponse.OPTIONAL)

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
        hass.services.async_remove(DOMAIN, "refresh")
        hass.services.async_remove(DOMAIN, "clear_current_flight")
        hass.services.async_remove(DOMAIN, "set_current_flight")
        hass.data.get(DOMAIN, {}).pop("watcher", None)
    return ok
