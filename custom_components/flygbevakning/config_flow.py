"""Set-up and options in the UI: airport and calendars → phones and travelers → extras."""

from __future__ import annotations

import re
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .watcher import lookup_airport
from .const import (
    CATEGORIES, CONF_AI_TASK, CONF_AIRPORT, CONF_AIRPORT_COORDS, CONF_AIRPORT_NAME, CONF_LEAVE_LEAD, CONF_ORIGIN,
    CONF_PICKUP_MARGIN, CONF_BAGGAGE, CONF_CALENDARS, CONF_CATEGORIES, CONF_LIVE_ACTIVITY, CONF_NAVIGATOR, NAVIGATORS,
    CONF_FR24, CONF_GATE, CONF_HOURS_BEFORE, CONF_LOCATION, CONF_NOTIFY_ALL, CONF_OTHER_AIRPORTS,
    CONF_SAVE_CALENDAR, CONF_SWEDAVIA, CONF_TRAVELER_NOTIFY, CONF_TRAVELERS, DEFAULTS, DOMAIN, SWEDAVIA_AIRPORTS,
)

SKIP_NOTIFY = {"notify", "send_message", "persistent_notification"}


def _notify_options(hass: HomeAssistant) -> list[selector.SelectOptionDict]:
    out = []
    for svc in sorted(hass.services.async_services_for_domain("notify")):
        if svc in SKIP_NOTIFY:
            continue
        label = svc.removeprefix("mobile_app_").replace("_", " ").strip().title()
        out.append(selector.SelectOptionDict(value=f"notify.{svc}", label=f"{label} ({svc})"))
    return out


def _phones(hass: HomeAssistant) -> selector.SelectSelector:
    return selector.SelectSelector(selector.SelectSelectorConfig(
        options=_notify_options(hass), multiple=True, custom_value=True, mode=selector.SelectSelectorMode.DROPDOWN))


def _airport_schema(c: dict) -> vol.Schema:
    return vol.Schema({
        vol.Required(CONF_AIRPORT, default=c.get(CONF_AIRPORT, "")): selector.TextSelector(),
        vol.Optional(CONF_AIRPORT_NAME, description={"suggested_value": c.get(CONF_AIRPORT_NAME)}): selector.TextSelector(),
        vol.Optional(CONF_LOCATION, description={"suggested_value": c.get(CONF_LOCATION)}): selector.TextSelector(),
        vol.Required(CONF_CALENDARS, default=c.get(CONF_CALENDARS, [])): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="calendar", multiple=True)),
        vol.Optional(CONF_SAVE_CALENDAR, description={"suggested_value": c.get(CONF_SAVE_CALENDAR)}): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="calendar")),
        vol.Required(CONF_HOURS_BEFORE, default=c.get(CONF_HOURS_BEFORE, DEFAULTS[CONF_HOURS_BEFORE])): selector.NumberSelector(
            selector.NumberSelectorConfig(min=0, max=6, step=0.5, unit_of_measurement="h", mode=selector.NumberSelectorMode.BOX)),
    })


def _check_airport(data: dict) -> dict[str, str]:
    code = str(data.get(CONF_AIRPORT) or "").strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        return {CONF_AIRPORT: "invalid_airport"}
    data[CONF_AIRPORT] = code
    if not data.get(CONF_AIRPORT_NAME):
        data[CONF_AIRPORT_NAME] = code
    return {}


def _notify_schema(hass: HomeAssistant, c: dict) -> vol.Schema:
    return vol.Schema({
        vol.Optional(CONF_NOTIFY_ALL, default=c.get(CONF_NOTIFY_ALL, [])): _phones(hass),
        vol.Optional(CONF_TRAVELERS, default=c.get(CONF_TRAVELERS, [])): selector.TextSelector(
            selector.TextSelectorConfig(multiple=True)),
    })


def _clean_travelers(data: dict) -> None:
    seen: list[str] = []
    for n in data.get(CONF_TRAVELERS) or []:
        n = str(n).strip()
        if n and n.casefold() not in {x.casefold() for x in seen}:
            seen.append(n[:40])
    data[CONF_TRAVELERS] = seen


def _traveler_schema(hass: HomeAssistant, c: dict) -> vol.Schema:
    per = c.get(CONF_TRAVELER_NOTIFY) or {}
    return vol.Schema({vol.Optional(name, default=per.get(name, [])): _phones(hass) for name in c.get(CONF_TRAVELERS) or []})


def _extras_schema(c: dict) -> vol.Schema:
    fields: dict[Any, Any] = {
        vol.Required(CONF_ORIGIN, default=c.get(CONF_ORIGIN, "zone.home")): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="zone")),
        vol.Optional(CONF_AIRPORT_COORDS, description={"suggested_value": c.get(CONF_AIRPORT_COORDS)}): selector.LocationSelector(
            selector.LocationSelectorConfig(radius=False)),
        vol.Required(CONF_PICKUP_MARGIN, default=c.get(CONF_PICKUP_MARGIN, 15)): selector.NumberSelector(
            selector.NumberSelectorConfig(min=0, max=90, step=5, unit_of_measurement="min", mode=selector.NumberSelectorMode.BOX)),
        vol.Required(CONF_LEAVE_LEAD, default=c.get(CONF_LEAVE_LEAD, 10)): selector.NumberSelector(
            selector.NumberSelectorConfig(min=0, max=60, step=5, unit_of_measurement="min", mode=selector.NumberSelectorMode.BOX)),
        vol.Required(CONF_NAVIGATOR, default=c.get(CONF_NAVIGATOR, "apple")): selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(NAVIGATORS), translation_key="navigator",
                                          mode=selector.SelectSelectorMode.DROPDOWN)),
        vol.Optional(CONF_AI_TASK, description={"suggested_value": c.get(CONF_AI_TASK)}): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="ai_task")),
        vol.Required(CONF_CATEGORIES, default=c.get(CONF_CATEGORIES, list(CATEGORIES))): selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(CATEGORIES), multiple=True, translation_key="categories",
                                          mode=selector.SelectSelectorMode.LIST)),
        vol.Required(CONF_FR24, default=c.get(CONF_FR24, True)): selector.BooleanSelector(),
        vol.Required(CONF_OTHER_AIRPORTS, default=c.get(CONF_OTHER_AIRPORTS, True)): selector.BooleanSelector(),
        vol.Required(CONF_LIVE_ACTIVITY, default=c.get(CONF_LIVE_ACTIVITY, False)): selector.BooleanSelector(),
    }
    if str(c.get(CONF_AIRPORT, "")).upper() in SWEDAVIA_AIRPORTS:
        fields[vol.Required(CONF_GATE, default=c.get(CONF_GATE, True))] = selector.BooleanSelector()
        fields[vol.Required(CONF_BAGGAGE, default=c.get(CONF_BAGGAGE, True))] = selector.BooleanSelector()
        fields[vol.Required(CONF_SWEDAVIA, default=c.get(CONF_SWEDAVIA, False))] = selector.BooleanSelector()
    return vol.Schema(fields)


class _Steps:
    """The same steps for the first set-up and for Configure."""

    hass: HomeAssistant
    _conf: dict
    _section = False  # Configure: each part of the menu saves on its own

    async def _finish(self) -> ConfigFlowResult:  # pragma: no cover - implemented below
        raise NotImplementedError

    async def async_step_airport(self, user_input: dict | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_airport(user_input)
            if not errors:
                for k in (CONF_LOCATION, CONF_SAVE_CALENDAR):
                    if not user_input.get(k):
                        self._conf.pop(k, None)
                moved = user_input[CONF_AIRPORT] != self._conf.get(CONF_AIRPORT)
                self._conf.update(user_input)
                if moved or not self._conf.get(CONF_AIRPORT_COORDS):
                    xy = await lookup_airport(self.hass, self._conf[CONF_AIRPORT], self._conf[CONF_AIRPORT_NAME])
                    if xy:
                        self._conf[CONF_AIRPORT_COORDS] = {"latitude": xy[0], "longitude": xy[1]}
                    else:
                        self._conf.pop(CONF_AIRPORT_COORDS, None)
                return await (self._finish() if self._section else self.async_step_notify())
        return self.async_show_form(step_id="airport", data_schema=_airport_schema({**self._conf, **(user_input or {})}),
                                    errors=errors, last_step=self._section)

    async def async_step_notify(self, user_input: dict | None = None) -> ConfigFlowResult:
        if user_input is not None:
            _clean_travelers(user_input)
            self._conf.update(user_input)
            if self._conf[CONF_TRAVELERS]:
                return await self.async_step_travelers()
            self._conf[CONF_TRAVELER_NOTIFY] = {}
            return await (self._finish() if self._section else self.async_step_extras())
        return self.async_show_form(step_id="notify", data_schema=_notify_schema(self.hass, self._conf), last_step=False)

    async def async_step_travelers(self, user_input: dict | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._conf[CONF_TRAVELER_NOTIFY] = {n: list(user_input.get(n) or []) for n in self._conf[CONF_TRAVELERS]}
            return await (self._finish() if self._section else self.async_step_extras())
        return self.async_show_form(step_id="travelers", data_schema=_traveler_schema(self.hass, self._conf),
                                    description_placeholders={"names": ", ".join(self._conf[CONF_TRAVELERS])},
                                    last_step=self._section)

    async def async_step_extras(self, user_input: dict | None = None) -> ConfigFlowResult:
        if user_input is not None:
            for k in (CONF_AI_TASK, CONF_AIRPORT_COORDS):
                if not user_input.get(k):
                    self._conf.pop(k, None)
            for k in (CONF_PICKUP_MARGIN, CONF_LEAVE_LEAD):
                user_input[k] = int(user_input[k])
            self._conf.update(user_input)
            if self._conf[CONF_AIRPORT] not in SWEDAVIA_AIRPORTS:
                self._conf[CONF_SWEDAVIA] = False
            return await self._finish()
        return self.async_show_form(step_id="extras", data_schema=_extras_schema(self._conf), last_step=True)


class FlygbevakningConfigFlow(_Steps, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._conf: dict = {}

    async def async_step_user(self, user_input: dict | None = None) -> ConfigFlowResult:
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self.async_step_airport(user_input)

    async def _finish(self) -> ConfigFlowResult:
        return self.async_create_entry(title=f"{self._conf[CONF_AIRPORT_NAME]} ({self._conf[CONF_AIRPORT]})", data={},
                                       options=self._conf)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return FlygbevakningOptionsFlow()


class FlygbevakningOptionsFlow(_Steps, OptionsFlow):
    async def async_step_init(self, user_input: dict | None = None) -> ConfigFlowResult:
        self._conf = {**DEFAULTS, **self.config_entry.data, **self.config_entry.options}
        self._section = True
        return self.async_show_menu(step_id="init", menu_options=["extras", "notify", "airport"])

    async def _finish(self) -> ConfigFlowResult:
        self.hass.config_entries.async_update_entry(
            self.config_entry, title=f"{self._conf[CONF_AIRPORT_NAME]} ({self._conf[CONF_AIRPORT]})")
        return self.async_create_entry(data=self._conf)
