"""Device tracker per traveler: the plane's position while they are on a flight, from Flightradar24."""

from __future__ import annotations

import datetime as dt

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .const import CONF_TRAVELERS, DOMAIN, FR24_TRACKED, SIGNAL
from .current import traveler_device
from .sources import _epoch

SAME_FLIGHT = dt.timedelta(hours=12)  # the same number flies every day: the timetable must match the booking
AT_GATE = dt.timedelta(minutes=30)  # give up this long after landing if "arrived at the gate" never comes


def _number(value) -> float | None:
    """Flightradar24 sends "N/A" for values it does not have."""
    return value if isinstance(value, (int, float)) else None


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    watcher = entry.runtime_data
    async_add_entities(TravelerTracker(watcher, name) for name in watcher.conf.get(CONF_TRAVELERS) or [])


class TravelerTracker(TrackerEntity):
    """Has a position only from leaving the gate until arriving, so a person falls back to their phone otherwise."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = None  # the device's name
    _attr_icon = "mdi:airplane"

    def __init__(self, watcher, traveler: str) -> None:
        self.watcher = watcher
        self.traveler = traveler
        self._attr_unique_id = f"{DOMAIN}_tracker_{traveler.casefold()}"
        self._attr_device_info = traveler_device(traveler)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._upd))
        # Flightradar24 updates far more often than the watcher polls.
        self.async_on_remove(async_track_state_change_event(self.hass, FR24_TRACKED, self._upd))

    @callback
    def _upd(self, *_) -> None:
        self.async_write_ha_state()

    @property
    def _flight(self) -> tuple[dict, dict] | None:
        """The traveler's flight that is under way now: (booking, Flightradar24 data)."""
        now = dt_util.utcnow()
        for f in self.watcher.flights.values():
            if self.traveler not in self.watcher.travelers_of(f):
                continue
            seen = f.get("fr24_handelser") or []
            if "arrived_gate" in seen:
                continue
            fl = self.watcher.fr24_flight(f["nummer"])
            if not fl or fl.get("latitude") is None or fl.get("longitude") is None:
                continue
            side = "departure" if f["typ"] == "departures" else "arrival"
            timetable = _epoch(fl.get(f"time_scheduled_{side}"))
            booked = dt_util.parse_datetime(f.get("planerad_lokal") or "")
            if timetable and booked and abs(timetable - booked) > SAME_FLIGHT:
                continue
            landed = _epoch(fl.get("time_real_arrival"))
            if landed and now - landed > AT_GATE:
                continue
            # Before leaving the gate the traveler may not even be on board.
            if "left_gate" in seen or "took_off" in seen or fl.get("time_real_departure") or (_number(fl.get("altitude")) or 0) > 0:
                return f, fl
        return None

    @property
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def latitude(self) -> float | None:
        cur = self._flight
        return cur[1]["latitude"] if cur else None

    @property
    def longitude(self) -> float | None:
        cur = self._flight
        return cur[1]["longitude"] if cur else None

    @property
    def extra_state_attributes(self) -> dict:
        cur = self._flight
        if not cur:
            return {}
        f, fl = cur
        return {
            "flight": f["nummer"],
            "from": f["fran"],
            "to": f["till"],
            "altitude": _number(fl.get("altitude")),
            "ground_speed": _number(fl.get("ground_speed")),
        }
