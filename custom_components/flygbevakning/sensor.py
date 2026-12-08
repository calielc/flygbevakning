"""Sensors: the next watched flight, and each traveler's current flight."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import CONF_TRAVELERS, DOMAIN, SIGNAL
from .current import STATUSES, airport, current_flight, traveler_device, values

TRAVELER_SENSORS = (
    SensorEntityDescription(key="status", icon="mdi:airplane-marker", device_class=SensorDeviceClass.ENUM,
                            options=STATUSES),
    SensorEntityDescription(key="origin", icon="mdi:airplane-takeoff"),
    SensorEntityDescription(key="destination", icon="mdi:airplane-landing"),
    SensorEntityDescription(key="departure", device_class=SensorDeviceClass.TIMESTAMP),
    SensorEntityDescription(key="arrival", device_class=SensorDeviceClass.TIMESTAMP),
    SensorEntityDescription(key="delay", icon="mdi:clock-alert-outline", device_class=SensorDeviceClass.DURATION,
                            native_unit_of_measurement=UnitOfTime.MINUTES),
    SensorEntityDescription(key="progress", icon="mdi:progress-helper", native_unit_of_measurement=PERCENTAGE),
    SensorEntityDescription(key="terminal", icon="mdi:office-building"),
    SensorEntityDescription(key="gate", icon="mdi:gate"),
    SensorEntityDescription(key="baggage_belt", icon="mdi:bag-suitcase"),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    watcher = entry.runtime_data
    travelers = watcher.conf.get(CONF_TRAVELERS) or []
    async_add_entities([
        NextFlight(watcher),
        *(CurrentFlight(watcher, name) for name in travelers),
        *(TravelerSensor(watcher, name, d) for name in travelers for d in TRAVELER_SENSORS),
    ])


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
    """The flight number a traveler is on, from a day before the flight until shortly after landing."""

    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_translation_key = "current_flight"
    _attr_icon = "mdi:airplane"

    def __init__(self, watcher, traveler: str) -> None:
        self.watcher = watcher
        self.traveler = traveler
        self._attr_unique_id = f"{DOMAIN}_current_{traveler.casefold()}"
        self._attr_device_info = traveler_device(traveler)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._upd))

    @callback
    def _upd(self) -> None:
        self.async_write_ha_state()

    @property
    def _f(self):
        return current_flight(self.watcher, self.traveler)

    @property
    def native_value(self):
        f = self._f
        return f["nummer"] if f else None

    @property
    def extra_state_attributes(self):
        f = self._f
        if not f:
            return {}
        return {"type": "departure" if f["typ"] == "departures" else "arrival", **values(self.watcher, f)}


class TravelerSensor(CurrentFlight):
    """One value of the current flight, for use in automations and dashboards."""

    def __init__(self, watcher, traveler: str, description: SensorEntityDescription) -> None:
        super().__init__(watcher, traveler)
        self.entity_description = description
        self._attr_icon = description.icon
        self._attr_translation_key = f"flight_{description.key}"
        self._attr_unique_id = f"{DOMAIN}_{description.key}_{traveler.casefold()}"

    @property
    def native_value(self):
        f = self._f
        return values(self.watcher, f)[self.entity_description.key] if f else None

    @property
    def extra_state_attributes(self):
        key = self.entity_description.key
        if key not in ("origin", "destination") or not (f := self._f):
            return None
        return airport(self.watcher, f, key)
