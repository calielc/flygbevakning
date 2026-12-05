"""Flight number from Flightradar24 when a booking only shows route and times (2.4.0).

Some airline apps (e.g. Qatar Airways' "Trip to …" view) show airports, date and times but no flight number. The
number is then looked up in Flightradar24's airport timetable: a departure from the same airport, to the same
destination, at the same local time (and by the same airline when known). The timetable only reaches about a day
back and a day ahead, so for later dates the same departure time on a day it does cover is used – flight numbers
follow the timetable (QR168 always leaves Arlanda at 14:55)."""
from __future__ import annotations

import datetime as dt
import logging
import re

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util

from .const import USER_AGENT

_LOGGER = logging.getLogger(__name__)
SCHEDULE = "https://api.flightradar24.com/common/v1/airport.json"
SLACK = 30  # minutes between the booked time and the timetable


async def _page(hass: HomeAssistant, airport: str, ts: int) -> list[dict] | None:
    params = {"code": airport, "plugin[]": "schedule", "plugin-setting[schedule][mode]": "departures",
              "plugin-setting[schedule][timestamp]": str(ts), "page": "1", "limit": "100"}
    sess = async_get_clientsession(hass)
    try:
        async with sess.get(SCHEDULE, params=params, headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                            timeout=aiohttp.ClientTimeout(total=20)) as r:
            if r.status != 200:  # 400 = outside the window the timetable covers
                return None
            js = await r.json(content_type=None)
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug("FR24 timetable %s: %s", airport, err)
        return None
    try:
        return js["result"]["response"]["airport"]["pluginData"]["schedule"]["departures"]["data"] or []
    except (KeyError, TypeError):
        return []


def _airline_ok(f: dict, airline: str) -> bool:
    if not airline:
        return True
    a = airline.strip().upper()
    info = f.get("airline") or {}
    codes = {str((info.get("code") or {}).get(k) or "").upper() for k in ("iata", "icao")}
    name = str(info.get("name") or "").upper()
    num = str(((f.get("identification") or {}).get("number") or {}).get("default") or "").upper()
    return a in codes or (len(a) > 3 and (a in name or name in a)) or (len(a) == 2 and num.startswith(a))


def match(rows: list[dict], dest: str, minute: int, airline: str) -> tuple[str, int] | None:
    """Best row: (flight number, minutes off) for departures to dest near minute-of-day (local)."""
    best = None
    for row in rows:
        f = row.get("flight") or {}
        try:
            if f["airport"]["destination"]["code"]["iata"] != dest:
                continue
            t = f["time"]["scheduled"]["departure"] + f["airport"]["origin"]["timezone"]["offset"]
            num = f["identification"]["number"]["default"]
        except (KeyError, TypeError):
            continue
        if not num or not _airline_ok(f, airline):
            continue
        local = dt.datetime.fromtimestamp(t, dt.UTC)
        off = abs(local.hour * 60 + local.minute - minute)
        off = min(off, 1440 - off)
        if off <= SLACK and (best is None or off < best[1]):
            best = (re.sub(r"\s+", "", num).upper(), off)
    return best


async def find_number(hass: HomeAssistant, leg: dict, airline: str = "") -> str | None:
    src, dest, day, hhmm = leg.get("from"), leg.get("to"), leg.get("dep_date"), leg.get("dep_time")
    if not (src and dest and day and hhmm):
        return None
    h, m = (int(x) for x in hhmm.split(":"))
    minute = h * 60 + m
    now = dt_util.utcnow()
    first = await _page(hass, src, int(now.timestamp()))
    if not first:
        return None
    try:
        offset = int(first[0]["flight"]["airport"]["origin"]["timezone"]["offset"])
    except (KeyError, TypeError, ValueError):
        offset = 0
    today = (now + dt.timedelta(seconds=offset)).date()
    want = dt.date.fromisoformat(day)
    days = list(dict.fromkeys(
        ([want] if abs((want - today).days) <= 1 else []) + [today, today + dt.timedelta(days=1), today - dt.timedelta(days=1)]))
    for d in days:
        local = dt.datetime.combine(d, dt.time(h, m), dt.UTC)
        ts = int(local.timestamp()) - offset - (SLACK + 15) * 60
        rows = await _page(hass, src, ts)
        if rows and (hit := match(rows, dest, minute, airline)):
            _LOGGER.debug("FR24: %s %s→%s %s = %s (from %s)", airline, src, dest, hhmm, hit[0], d)
            return hit[0]
    return None
