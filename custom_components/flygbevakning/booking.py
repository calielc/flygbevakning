"""Turning bookings (image, PDF or text read by an AI task) into calendar events."""

from __future__ import annotations

import datetime as dt
import json
import re

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import CONF_AI_TASK, CONF_AIRPORT, CONF_AIRPORT_NAME, CONF_HOURS_BEFORE, CONF_LOCATION, FLIGHT_RE
from .i18n import LANG_NAMES, t

TIME_RE = re.compile(r"^([01]?\d|2[0-3])[:.]([0-5]\d)$")


def norm_time(val) -> str | None:
    if not val:
        return None
    m = TIME_RE.match(str(val).strip())
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def norm_date(val) -> str | None:
    if not val:
        return None
    d = dt_util.parse_date(str(val).strip())
    return d.isoformat() if d else None


def parse_json(text: str) -> dict:
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s, flags=re.IGNORECASE | re.MULTILINE)
    start, end = s.find("{"), s.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in the answer")
    return json.loads(s[start : end + 1])


def ai_task_entity(hass: HomeAssistant, conf: dict) -> str | None:
    if conf.get(CONF_AI_TASK) and hass.states.get(conf[CONF_AI_TASK]):
        return conf[CONF_AI_TASK]
    ids = [s.entity_id for s in hass.states.async_all("ai_task")]
    return ids[0] if ids else None


def prompt(lang: str) -> str:
    today = dt_util.now().date().isoformat()
    city_lang = LANG_NAMES.get(lang, "English")
    return (
        f"Today's date is {today}. You are reading a flight booking, itinerary, boarding pass or a short text about a "
        "flight. Answer ONLY with valid JSON, no markdown: "
        '{"flights": [{"number": flight number without spaces (e.g. "QR168") or null if it is not shown, "airline": '
        'airline name or IATA code (also from a logo) or null, "from": IATA code of the departure '
        f'airport, "to": IATA code of the arrival airport, "from_name": the city name in {city_lang}, "to_name": the '
        f'city name in {city_lang}, "dep_date": "YYYY-MM-DD", "dep_time": "HH:MM" (local time at the departure '
        'airport), "arr_date": "YYYY-MM-DD", "arr_time": "HH:MM" (local time at the arrival airport), "terminal": '
        'departure terminal or null, "booking_ref": booking reference or null, "who": list of the passengers\' first '
        'names}], "note": short comment or "", "question": "" (see below)}. '
        "If it is instead a car park booking (airport parking), answer "
        '{"flights": [], "parking": {"name": the car park / company name as written, "address": street address or '
        'null, "from_date": "YYYY-MM-DD" drop-off date or null, "to_date": "YYYY-MM-DD" pick-up date or null, '
        '"shuttle_minutes": minutes by shuttle to the terminal if stated or null, "who": first names}, "note": "", "question": ""}. '
        "One object per flight leg, including connections. If the year is missing, choose the next occurrence from "
        "today. If only the flight number and date are given without times, use the flight's regular schedule if you "
        f"know it and say so in note. Do not invent anything you do not know – leave it null. Write note in {city_lang}. "
        "question: if something essential is missing and cannot be looked up, ask the user ONE short question about it "
        f"in {city_lang}, otherwise \"\". Do not ask about a flight number when route, date and time are known (it is "
        "looked up), nor about parking dates (they are taken as the trip's departure and return). If the text from "
        "the user answers an earlier question, use the answer."
    )


def clean_leg(b: dict) -> dict | None:
    num = re.sub(r"\s+", "", str(b.get("number") or "")).upper()
    if not FLIGHT_RE.match(num):
        num = ""  # looked up in Flightradar24 from route and time (lookup.py) – needs from, to, date and time
        if not (b.get("from") and b.get("to") and norm_date(b.get("dep_date")) and norm_time(b.get("dep_time"))):
            return None
    who = b.get("who") or []
    if isinstance(who, str):
        who = [w for w in re.split(r"\s*(?:,|&|\band\b|\boch\b)\s*", who) if w]
    return {
        "number": num,
        "from": re.sub(r"[^A-Z]", "", str(b.get("from") or "").upper())[:3],
        "to": re.sub(r"[^A-Z]", "", str(b.get("to") or "").upper())[:3],
        "from_name": str(b.get("from_name") or "").strip()[:60] or None,
        "to_name": str(b.get("to_name") or "").strip()[:60] or None,
        "dep_date": norm_date(b.get("dep_date")),
        "dep_time": norm_time(b.get("dep_time")),
        "arr_date": norm_date(b.get("arr_date")),
        "arr_time": norm_time(b.get("arr_time")),
        "terminal": str(b.get("terminal")).strip()[:10] if b.get("terminal") else None,
        "booking_ref": str(b.get("booking_ref")).strip()[:20] if b.get("booking_ref") else None,
        "who": [str(w).strip()[:40] for w in who if str(w).strip()][:10],
        "airline": str(b.get("airline") or "").strip()[:40],
    }


def match_travelers(names: list[str], travelers: list[str], lang: str) -> list[str]:
    """Names the AI saw → the configured travelers (case-insensitive; "all" = everyone)."""
    want = {str(n).strip().casefold() for n in names}
    if want & {t(lang, "all").casefold(), "all", "alla", "everyone"}:
        return list(travelers)
    return [p for p in travelers if p.casefold() in want or p.split()[0].casefold() in want]


def prefix(who: list[str], travelers: list[str], lang: str) -> str:
    chosen = [n for n in travelers if n in who]
    if not chosen:
        return ""
    if len(chosen) == len(travelers) and len(travelers) > 1:
        return f"{t(lang, 'all')}: "
    if len(chosen) == 1:
        return f"{chosen[0]}: "
    return ", ".join(chosen[:-1]) + f" & {chosen[-1]}: "


def _at(day: str, hhmm: str) -> dt.datetime:
    return dt_util.start_of_local_day(dt_util.parse_date(day)).replace(hour=int(hhmm[:2]), minute=int(hhmm[3:]))


def flight_event(conf: dict, lang: str, leg: dict) -> dict | None:
    """A calendar event for a leg that departs from or lands at the home airport (None otherwise).

    Departure: "Be at <airport>" X hours before. Arrival: "Landing at <airport>". The marker line
    "Flight: QR168 ARN→DOH 2026-11-12 14:55 (DOH 2026-11-12 22:15)" is what the watcher follows.
    """
    home = conf[CONF_AIRPORT].upper()
    name = conf.get(CONF_AIRPORT_NAME) or home
    place = conf.get(CONF_LOCATION) or name
    before = dt.timedelta(hours=float(conf.get(CONF_HOURS_BEFORE, 2)))
    num, src, dst = leg["number"], leg["from"], leg["to"]
    if home not in (src, dst) or src == dst:
        return None
    route = f"{src}→{dst}"
    ref = t(lang, "ev_booking", ref=leg["booking_ref"]) + "\n" if leg.get("booking_ref") else ""
    mark = t(lang, "marker")
    if src == home:
        d, tm = leg.get("dep_date"), leg.get("dep_time")
        if not d or not tm:
            return None
        other = f" ({dst} {leg['arr_date']} {leg['arr_time']})" if leg.get("arr_date") and leg.get("arr_time") else ""
        dep = _at(d, tm)
        start = dep - before
        dest = leg.get("to_name") or dst
        term = t(lang, "terminal_part", t=leg["terminal"]) if leg.get("terminal") else ""
        return {
            "summary": t(lang, "ev_dep_title", airport=name, num=num, dest=dest),
            "start": start, "end": dep,
            "location": place + term.replace(",", "", 1) if term else place,
            "description": t(lang, "ev_dep_desc", time=tm, num=num, route=route, dest=dest)
            + f"\n{ref}{mark}: {num} {route} {d} {tm}{other}",
            "key": f"{num}_{d}_departures",
        }
    d, tm = leg.get("arr_date"), leg.get("arr_time")
    if not d or not tm:
        return None
    other = f" ({src} {leg['dep_date']} {leg['dep_time']})" if leg.get("dep_date") and leg.get("dep_time") else ""
    arr = _at(d, tm)
    origin = leg.get("from_name") or src
    return {
        "summary": t(lang, "ev_arr_title", airport=name, num=num, origin=origin),
        "start": arr, "end": arr + dt.timedelta(minutes=30),
        "location": place,
        "description": t(lang, "ev_arr_desc", time=tm, num=num, route=route, origin=origin)
        + f"\n{ref}{mark}: {num} {route} {d} {tm}{other}",
        "key": f"{num}_{d}_arrivals",
    }


async def create_event(hass: HomeAssistant, calendar: str, ev: dict) -> None:
    fmt = "%Y-%m-%d %H:%M:%S"
    await hass.services.async_call(
        "calendar", "create_event",
        {"summary": ev["summary"], "start_date_time": ev["start"].strftime(fmt), "end_date_time": ev["end"].strftime(fmt),
         "description": ev.get("description") or "", "location": ev.get("location") or ""},
        target={"entity_id": calendar}, blocking=True,
    )
