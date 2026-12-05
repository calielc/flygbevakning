"""Drives and parks at the airport (2.5.0): a traveler drives themselves to a car park (e.g. Arlanda P1).

Departure: "time to leave" goes to the traveler's own phone, with the drive to the car park plus the shuttle to the
terminal. Arrival: nobody needs to pick up, so the others get an ETA home instead – first at landing (bags + shuttle
+ the drive from the car park), then while driving, from the traveler's phone position, and finally "is home"."""
from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

from .const import ANDROID_DATA, NOMINATIM, PANEL_PATH, USER_AGENT

if TYPE_CHECKING:
    from .watcher import Watcher

_LOGGER = logging.getLogger(__name__)
SHUTTLE = 15  # minutes between the car park and the terminal
BAGS = 25  # minutes from landing to the bags when the airport does not say
LIVE_FOR = dt.timedelta(hours=4)  # follow the drive home at most this long after landing


async def geocode(w: Watcher, place: str, address: str = "") -> tuple[float, float] | None:
    import aiohttp
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    sess = async_get_clientsession(w.hass)
    city = w.home_name.split()[-1]
    qs = ([address] if address else []) + [f"{place} {w.home_name}", f"{place} {city}", place]
    for q in dict.fromkeys(qs):
        try:
            async with sess.get(NOMINATIM, params={"q": q, "format": "jsonv2", "limit": "1"},
                                headers={"User-Agent": USER_AGENT}, timeout=aiohttp.ClientTimeout(total=15)) as r:
                js = await r.json(content_type=None) if r.status == 200 else []
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Nominatim %s: %s", q, err)
            return None
        if js:
            return float(js[0]["lat"]), float(js[0]["lon"])
    return None


def _hm(t: dt.datetime) -> str:
    return dt_util.as_local(t).strftime("%H:%M")


def _tracker(w: Watcher, name: str) -> Any:
    """The traveler's phone position: notify.mobile_app_<x> → device_tracker.<x> (GPS)."""
    for svc in (w.conf.get("traveler_notify") or {}).get(name) or []:
        if svc.startswith("notify.mobile_app_"):
            st = w.hass.states.get("device_tracker." + svc.removeprefix("notify.mobile_app_"))
            if st:
                return st
    return None


async def _send(w: Watcher, f: dict, phones: list[str], text: str, nav: tuple[float, float] | None = None) -> None:
    fkey = w._key_of(f)
    page = f"/{PANEL_PATH}?f={fkey}" if fkey else f"/{PANEL_PATH}"
    data: dict[str, Any] = {"tag": f"park-{f['nummer']}-{f['datum']}", "url": page, "clickAction": page,
                            "push": {"interruption-level": "time-sensitive"}, **ANDROID_DATA}
    url = w.nav_url(nav) if nav else None
    if url:
        data["url"] = data["clickAction"] = url
        data["actions"] = [{"action": "URI", "title": w._t("act_drive"), "uri": url}]
    for target in dict.fromkeys(p for p in phones if isinstance(p, str) and "." in p):
        dom, svc = target.split(".", 1)
        try:
            await w.hass.services.async_call(dom, svc, {"title": "🅿️ " + f["parkering"]["namn"], "message": text,
                                                        "data": data}, blocking=False)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Notification to %s failed: %s", target, err)


def _log(f: dict, now: dt.datetime, text: str) -> None:
    f["notiser"] = (f.get("notiser") or [])[-20:] + [{"tid": now.isoformat(), "text": [text], "kalla": "parking"}]


async def check(w: Watcher, f: dict, now: dt.datetime) -> None:
    p = f.get("parkering")
    if not p:
        return
    xy = (p["lat"], p["lon"])
    who = f"{f['vem']}: " if f.get("vem") else ""
    on_board = w.travelers_of(f)
    last = f.get("senast") or {}
    shuttle = int(p.get("buss") or SHUTTLE)
    if f["typ"] == "departures":
        if p.get("aka"):
            return
        sched = dt_util.parse_datetime(last.get("planerad") or "") or dt_util.parse_datetime(f["planerad_lokal"])
        be = sched - dt.timedelta(hours=float(w.conf.get("hours_before", 2)))
        if now >= be or be - now > dt.timedelta(hours=4):
            return
        mins = await w.drive_minutes(w._origin_xy(), xy)
        if mins is None:
            return
        leave = be - dt.timedelta(minutes=mins + shuttle)
        if now < leave - dt.timedelta(minutes=int(w.conf.get("leave_lead", 10))):
            return
        p["aka"] = now.isoformat()
        text = w._t("park_dep", who=who, place=p["namn"], leave=_hm(leave), min=mins, bus=shuttle, be=_hm(be))
        _log(f, now, text)
        await _send(w, f, sorted(w._phones_of(on_board)) or list(w.conf.get("notify_all") or []), text, xy)
        return

    # Arrival: ETA home for everyone else.
    land = dt_util.parse_datetime(last.get("faktisk") or "") or dt_util.parse_datetime(f.get("landade") or "")
    if not land or p.get("hemma") or now - land > LIVE_FOR:
        return
    mine = w._phones_of(on_board)
    others = [x for x in w.conf.get("notify_all") or [] if x not in mine]
    st = next((s for n in on_board if (s := _tracker(w, n))), None)
    if st is not None and st.state == "home" and p.get("eta"):
        p["hemma"] = now.isoformat()
        text = w._t("park_home", who=who)
        _log(f, now, text)
        await _send(w, f, others, text)
        return
    bags = dt_util.parse_datetime(last.get("forsta_vaskan") or "") or land + dt.timedelta(minutes=BAGS)
    driving = False
    start, origin = max(bags, now) + dt.timedelta(minutes=shuttle), xy
    if st is not None and st.attributes.get("latitude") is not None:
        here = (float(st.attributes["latitude"]), float(st.attributes["longitude"]))
        away = abs(here[0] - xy[0]) + abs(here[1] - xy[1]) > 0.02  # ~2 km from the car park
        apt = await w.airport_xy()
        near_apt = apt and abs(here[0] - apt[0]) + abs(here[1] - apt[1]) < 0.04
        if away and not near_apt and now > land + dt.timedelta(minutes=20):
            driving, start, origin = True, now, here
    if p.get("eta") and not driving and p.get("eta_live") is not None:
        return
    fresh = p.get("eta_tid") and now - dt_util.parse_datetime(p["eta_tid"]) < dt.timedelta(minutes=5)
    if fresh:
        return
    mins = await w.drive_minutes(origin, w._origin_xy())
    if mins is None:
        return
    eta = start + dt.timedelta(minutes=mins)
    old = dt_util.parse_datetime(p.get("eta") or "")
    p["eta_tid"] = now.isoformat()
    if old and abs(eta - old) < dt.timedelta(minutes=10) and (not driving or p.get("eta_live")):
        return
    p["eta"] = eta.isoformat()
    if driving:
        p["eta_live"] = True
        text = w._t("park_eta_live", who=who, eta=_hm(eta), min=mins)
    else:
        p["eta_live"] = False
        text = w._t("park_eta", who=who, land=_hm(land), eta=_hm(eta), place=p["namn"], min=mins)
    _log(f, now, text)
    await _send(w, f, others, text)
