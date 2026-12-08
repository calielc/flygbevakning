"""Sensors: the next watched flight, and each traveler's current flight."""

from __future__ import annotations

import datetime as dt

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import CONF_TRAVELERS, DOMAIN, SIGNAL, WATCH_AFTER, WATCH_BEFORE

# A long flight from home is still under way after WATCH_AFTER.
GIVE_UP = {"arrivals": WATCH_AFTER, "departures": dt.timedelta(hours=18)}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    watcher = entry.runtime_data
    travelers = watcher.conf.get(CONF_TRAVELERS) or []
    async_add_entities([NextFlight(watcher), *(CurrentFlight(watcher, name) for name in travelers)])


class NextFlight(SensorEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "next_flight"
    _attr_unique_id = f"{DOMAIN}_nasta"
    _attr_icon = "mdi:airplane-clock"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, watcher) -> None:
        self.watcher = watcher

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._upd))

    @callback
    def _upd(self) -> None:
        self.async_write_ha_state()

    @property
    def _f(self):
        up = self.watcher.upcoming()
        return up[0] if up else None

    @property
    def native_value(self):
        f = self._f
        if not f:
            return None
        s = f.get("senast") or {}
        when = s.get("faktisk") or s.get("beraknad") or s.get("planerad")
        return dt_util.parse_datetime(when) if when else dt_util.parse_datetime(f["planerad_lokal"])

    @property
    def extra_state_attributes(self):
        f = self._f
        if not f:
            return {"upcoming": []}
        s = f.get("senast") or {}
        return {
            "flight": f["nummer"],
            "type": "departure" if f["typ"] == "departures" else "arrival",
            "traveler": f.get("vem"),
            "from": f["fran"],
            "to": f["till"],
            "scheduled": f["planerad_lokal"],
            "status": s.get("status"),
            "terminal": s.get("terminal"),
            "gate": s.get("gate"),
            "baggage_belt": s.get("bagageband"),
            "updated": f.get("uppdaterad"),
            "upcoming": [f"{x['nummer']} {x['planerad_lokal'][:16].replace('T', ' ')}" for x in self.watcher.upcoming()],
        }


class CurrentFlight(SensorEntity):
    """The flight number a traveler is on, from a day before the flight until it arrives."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "current_flight"
    _attr_icon = "mdi:airplane"

    def __init__(self, watcher, traveler: str) -> None:
        self.watcher = watcher
        self.traveler = traveler
        self._attr_unique_id = f"{DOMAIN}_current_{traveler.casefold()}"
        self._attr_translation_placeholders = {"name": traveler}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._upd))

    @callback
    def _upd(self) -> None:
        self.async_write_ha_state()

    @property
    def _f(self):
        now = dt_util.now()
        mine = []
        for f in self.watcher.flights.values():
            sched = dt_util.parse_datetime(f.get("planerad_lokal") or "")
            if not sched or self.traveler not in self.watcher.travelers_of(f):
                continue
            done = "arrived_gate" if f["typ"] == "arrivals" else "landed"
            if done in (f.get("fr24_handelser") or []):
                continue
            if sched - WATCH_BEFORE <= now <= sched + GIVE_UP[f["typ"]]:
                mine.append((sched, f))
        # With a connection, the earliest unfinished leg.
        return min(mine, key=lambda x: x[0])[1] if mine else None

    @property
    def native_value(self):
        f = self._f
        return f["nummer"] if f else None

    @property
    def extra_state_attributes(self):
        f = self._f
        if not f:
            return {}
        s = f.get("senast") or {}
        return {
            "type": "departure" if f["typ"] == "departures" else "arrival",
            "from": f["fran"],
            "to": f["till"],
            "scheduled": f["planerad_lokal"],
            "estimated": s.get("beraknad"),
            "actual": s.get("faktisk"),
            "status": s.get("status"),
            "terminal": s.get("terminal"),
            "gate": s.get("gate"),
            "baggage_belt": s.get("bagageband"),
        }
