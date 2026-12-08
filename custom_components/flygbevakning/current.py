"""Each traveler's current flight as plain values, from the watcher's data and Flightradar24."""

from __future__ import annotations

import datetime as dt

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.util import dt as dt_util

from .const import DOMAIN, WATCH_AFTER, WATCH_BEFORE
from .sources import _epoch, _utc

# A long flight from home is still under way after WATCH_AFTER.
GIVE_UP = {"arrivals": WATCH_AFTER, "departures": dt.timedelta(hours=18)}
KEEP_AFTER_LANDING = dt.timedelta(minutes=45)  # long enough to fetch the bags
STATUSES = ["scheduled", "left_gate", "in_air", "landed", "arrived", "cancelled"]


def traveler_device(traveler: str) -> DeviceInfo:
    """One device per traveler, holding their tracker and flight sensors."""
    return DeviceInfo(identifiers={(DOMAIN, f"traveler_{traveler.casefold()}")}, entry_type=DeviceEntryType.SERVICE,
                      translation_key="traveler", translation_placeholders={"name": traveler})


def _parse(value) -> dt.datetime | None:
    return dt_util.parse_datetime(value) if value else None


def _landed(watcher, f: dict) -> dt.datetime | None:
    fl = watcher.fr24_flight(f["nummer"]) or {}
    home = (f.get("senast") or {}).get("faktisk") if f["typ"] == "arrivals" else None
    return _epoch(fl.get("time_real_arrival")) or _parse(f.get("landade")) or _utc(home)


def current_flight(watcher, traveler: str) -> dict | None:
    """The traveler's flight from a day before until shortly after landing; with a connection, the earliest leg."""
    now = dt_util.now()
    mine = []
    for f in watcher.flights.values():
        sched = _parse(f.get("planerad_lokal"))
        if not sched or traveler not in watcher.travelers_of(f):
            continue
        if not sched - WATCH_BEFORE <= now <= sched + GIVE_UP[f["typ"]]:
            continue
        landed = _landed(watcher, f)
        if landed and now - landed > KEEP_AFTER_LANDING:
            continue
        if not landed and "arrived_gate" in (f.get("fr24_handelser") or []):
            continue
        mine.append((sched, f))
    return min(mine, key=lambda x: x[0])[1] if mine else None


# Attribute name → Flightradar24 field (after "airport_origin_" / "airport_destination_").
AIRPORT_FIELDS = {"name": "name", "city": "city", "country": "country_name", "country_code": "country_code",
                  "latitude": "latitude", "longitude": "longitude", "time_zone": "timezone_abbr"}


def airport(watcher, f: dict, end: str) -> dict:
    """What is known about the "origin" or "destination" airport. Kept with the flight, because
    Flightradar24 forgets it after arrival."""
    fl = watcher.fr24_flight(f["nummer"]) or {}
    found = {key: fl[f"airport_{end}_{field}"] for key, field in AIRPORT_FIELDS.items()
             if fl.get(f"airport_{end}_{field}") not in (None, "", "N/A")}
    # The same number can fly another route on another day.
    if found and fl.get(f"airport_{end}_code_iata") in (None, f["fran" if end == "origin" else "till"]):
        f.setdefault("flygplatser", {})[end] = found
    return (f.get("flygplatser") or {}).get(end) or {}


def values(watcher, f: dict) -> dict:
    """Everything the per-traveler sensors show."""
    fl = watcher.fr24_flight(f["nummer"]) or {}
    last = f.get("senast") or {}
    other = f.get("fjarr") or {}  # the other airport's own board
    seen = f.get("fr24_handelser") or []
    arriving = f["typ"] == "arrivals"

    def times(side: str) -> tuple[dt.datetime | None, dt.datetime | None]:
        """(timetable, best known) for "departure" or "arrival"."""
        at_home = arriving == (side == "arrival")
        sched = _epoch(fl.get(f"time_scheduled_{side}"))
        best = _epoch(fl.get(f"time_real_{side}")) or _epoch(fl.get(f"time_estimated_{side}"))
        if at_home:
            sched = _utc(last.get("planerad")) or sched or _parse(f.get("planerad_lokal"))
            best = _utc(last.get("faktisk")) or _utc(last.get("beraknad")) or best
        return sched, best or sched

    dep_sched, departure = times("departure")
    arr_sched, arrival = times("arrival")
    landed = _landed(watcher, f)

    if last.get("status_kod") == "CAN":
        status = "cancelled"
    elif "arrived_gate" in seen:
        status = "arrived"
    elif "landed" in seen or landed:
        status = "landed"
    elif "took_off" in seen or fl.get("time_real_departure") or last.get("status_kod") in ("AIR", "ACT"):
        status = "in_air"
    elif "left_gate" in seen:
        status = "left_gate"
    else:
        status = "scheduled"

    # Gate and terminal are the next ones the traveler walks through.
    end = "origin" if status in ("scheduled", "left_gate", "cancelled") else "destination"
    at_home = arriving == (end == "destination")
    gate = (last.get("gate") if at_home else other.get("gate")) or fl.get(f"airport_{end}_gate")
    terminal = (last.get("terminal") if at_home else None) or fl.get(f"airport_{end}_terminal")
    belt = (last.get("bagageband") if arriving else other.get("bagage")) or fl.get("airport_destination_baggage")

    sched, best = (arr_sched, arrival) if arr_sched else (dep_sched, departure)
    delay = round((best - sched).total_seconds() / 60) if sched and best else None

    progress = None
    if status in ("scheduled", "left_gate"):
        progress = 0
    elif status in ("landed", "arrived"):
        progress = 100
    elif status == "in_air" and departure and arrival and arrival > departure:
        share = (dt_util.utcnow() - departure) / (arrival - departure)
        progress = round(min(max(share, 0), 0.99) * 100)

    return {
        "status": status,
        "origin": f["fran"],
        "destination": f["till"],
        "departure": departure,
        "arrival": arrival,
        "delay": delay,
        "progress": progress,
        "terminal": str(terminal) if terminal else None,
        "gate": str(gate) if gate else None,
        "baggage_belt": str(belt) if belt else None,
    }
