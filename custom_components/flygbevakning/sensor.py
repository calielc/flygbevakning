"""Sensor: the next watched flight."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SIGNAL


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([NextFlight(entry.runtime_data)])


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
