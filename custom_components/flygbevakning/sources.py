"""Parsers for the open flight boards and Flightradar24 (pure functions, no Home Assistant state)."""

from __future__ import annotations

import datetime as dt
import html
import re

from homeassistant.util import dt as dt_util

from .const import AENA_STATUS, ALIAS, AVINOR_STATUS, KEF_STATUS


def _utc(val: str | None) -> dt.datetime | None:
    return dt_util.parse_datetime(val) if val else None


def _hm(t: dt.datetime | None) -> str:
    return dt_util.as_local(t).strftime("%H:%M") if t else "–"


def _num(val) -> str:
    return str(val or "").replace(" ", "").upper()


def candidates(number: str) -> set[str]:
    """The flight number with the airline's other codes (U2123 → EZY123, EJU123 …)."""
    m = re.match(r"([A-Z0-9]{2,3}?)(\d+)$", _num(number))
    if not m:
        return {_num(number)}
    pre, digits = m.group(1), m.group(2).lstrip("0") or "0"
    pres = {pre, *ALIAS.get(pre, [])} | {k for k, v in ALIAS.items() if pre in v}
    return {p + d for p in pres for d in {digits, m.group(2)}}


def parse_flight(raw: dict, kind: str, lang: str = "en") -> dict:
    """What we care about from a row on Swedavia's board."""
    sfx = "Swedish" if lang == "sv" else "English"
    times = raw.get("departureTime" if kind == "departures" else "arrivalTime") or {}
    loc = raw.get("locationAndStatus") or {}
    bag = raw.get("baggage") or {}
    return {
        "id": raw.get("flightId"),
        "planerad": times.get("scheduledUtc"),
        "beraknad": times.get("estimatedUtc"),
        "faktisk": times.get("actualUtc"),
        "status_kod": loc.get("flightLegStatus"),
        "status": loc.get(f"flightLegStatus{sfx}") or loc.get("flightLegStatusEnglish"),
        "terminal": loc.get("terminal"),
        "gate": loc.get("gate"),
        "gate_status": loc.get(f"gateAction{sfx}") or loc.get("gateActionEnglish"),
        "bagageband": bag.get("baggageClaimUnit"),
        "forsta_vaskan": bag.get("firstBagUtc"),
        "anmarkning": ", ".join(r.get("text", "") for r in raw.get(f"remarks{sfx}") or [] if r.get("text")),
    }


def find_on_board(board: list[dict], number: str) -> dict | None:
    for raw in board:
        if raw.get("flightId") == number:
            return raw
    for raw in board:  # booked on a codeshare number
        if number in (raw.get("codeShareData") or []):
            return raw
    return None



def norm_hamad(row: dict) -> dict:
    ok = lambda v: v if v not in (None, "", "NA") else None  # noqa: E731
    return {
        "disk": ok(row.get("checkInCounterDisplay")), "gate": ok(row.get("gateNoGeneral")),
        "oppnar": _epoch(row["gateOpenGeneral"]) if ok(row.get("gateOpenGeneral")) else None,
        "bagage": ok(row.get("BaggageBelt")),
        "status": ((row.get("lang") or {}).get("en") or {}).get("flightStatus"),
        "lyft": bool(ok(row.get("airborneTime")) or ok(row.get("actualTimeOfDep"))),
        "landat": bool(ok(row.get("actualTimeOfArr"))),
    }


def norm_kef(row: dict) -> dict:
    st = KEF_STATUS.get(row.get("status") or "")
    return {
        "gate": row.get("gatePublic") or row.get("gate") or None, "bagage": row.get("belt") or None,
        "status": st, "lyft": st == "Departed", "landat": st in ("Landed", "Bags on Belt", "All Bags on Belt"),
        "klar": st == "All Bags on Belt",
    }


def norm_dxb(row: dict) -> dict:
    st = row.get("flightStatus")
    return {
        "terminal": row.get("aircraftTerminal"), "gate": (row.get("gateNumber") or "").strip() or None,
        "bagage": (row.get("baggageBeltNumber") or "").strip() or None, "status": st,
        "lyft": st == "Departed", "landat": st in ("Landed", "Arrived") or bool(row.get("actualLandingTime")),
    }


def norm_aena(row: dict) -> dict:
    ok = lambda v: v if v not in (None, "", "null") else None  # noqa: E731
    typ = row.get("tipoVuelo") or "S"
    st = AENA_STATUS.get(typ, {}).get(row.get("estado") or "")
    desk = ok(row.get("mostradorDesde"))
    if desk and ok(row.get("mostradorHasta")) and row["mostradorHasta"] != desk:
        desk = f"{desk} - {row['mostradorHasta']}"
    term = ok(row.get("terminal"))
    return {
        "disk": desk, "gate": ok(row.get("puertaPrimera")), "bagage": ok(row.get("cintaPrimera")),
        "terminal": term if term and term != "NTERM" else None, "status": st,
        "lyft": st == "Departed", "landat": st in ("Landed", "Arrived"),
        "klar": typ == "L" and row.get("estado") == "BOR",
    }


LGW_STATUS = [
    ("bags delivered", "All Bags on Belt"), ("baggage in hall", "Bags on Belt"), ("landed", "Landed"),
    ("departed", "Departed"), ("taxied", "Departed"), ("gate closed", "Gate Closed"), ("final call", "Final Call"),
    ("boarding", "Boarding"), ("go to gate", "Gate Open"), ("cancelled", "Cancelled"), ("delayed", "Delayed"),
]


def _lgw_status(text: str) -> str | None:
    low = (text or "").lower()
    return next((v for k, v in LGW_STATUS if low.startswith(k)), None)


def parse_lgw(page: str, kind: str) -> dict[str, dict]:
    """Gatwick board (HTML): flight number → normalised row."""
    out = {}
    for m in re.finditer(r'<tr class="flight-line[^"]*" id="([A-Z0-9]+)_[\d-]+_([AD])">(.*?)</tr>', page, re.S):
        cells = [html.unescape(c).strip() for c in re.findall(r'<td class="d-none d-md-table-cell">\s*([^<]*?)\s*</td>', m.group(3))]
        if len(cells) < 3:
            continue
        st = _lgw_status(cells[1])
        row = {"status": st, "lyft": st == "Departed", "landat": st in ("Landed", "Bags on Belt", "All Bags on Belt"),
               "klar": st == "All Bags on Belt"}
        if m.group(2) == "D":
            row["gate"] = cells[2] if cells[2] not in ("", "-") else None
            row["terminal"] = cells[3] if len(cells) > 3 else None
        out[_num(cells[0]) or m.group(1)] = row
    return out


SAW_STATUS = {
    "departed": "Departed", "gate-closed": "Gate Closed", "boarding": "Boarding", "last-call": "Final Call",
    "landed": "Landed", "delayed": "Delayed", "cancelled": "Cancelled", "canceled": "Cancelled",
    "baggage": "Bags on Belt", "diverted": "Diverted",
}


def parse_saw(page: str, kind: str, number: str, local: dt.datetime) -> dict | None:
    """Sabiha Gökçen search page: the row closest to the expected (local) time."""
    best = None
    for table in re.split(r'class="feedtable fids-table ', page)[1:]:
        if not table.startswith("is-arrival" if kind == "arrivals" else "is-departure"):
            continue
        for row in re.findall(r'<div class="fids-tr">(.*?)track-cell', table, re.S):
            cells = {k.split()[0]: html.unescape(v).strip() for k, v in re.findall(r'<span class="([\w -]+)">([^<]*)</span>', row)}
            st_cls = re.search(r'class="remark status-([a-z-]+)"', row)
            if _num(cells.get("flight")) not in candidates(number) or not re.match(r"\d\d:\d\d$", cells.get("scheduled", "")):
                continue
            hh, mm = map(int, cells["scheduled"].split(":"))
            diffs = [abs((local.replace(hour=hh, minute=mm, second=0, microsecond=0) + dt.timedelta(days=d) - local).total_seconds()) for d in (-1, 0, 1)]
            if best is None or min(diffs) < best[0]:
                st = SAW_STATUS.get(st_cls.group(1) if st_cls else "")
                belt = re.sub(r"^CAR0?", "", cells.get("carousel", "")) or None
                best = (min(diffs), {
                    "disk": cells.get("counter") or None, "gate": cells.get("gate") or None, "bagage": belt,
                    "status": st, "lyft": st == "Departed", "landat": st in ("Landed", "Bags on Belt"),
                })
    return best[1] if best and best[0] < 6 * 3600 else None


def parse_avinor(xml: str, number: str, local: dt.datetime) -> dict | None:
    """Avinor flight data (XML): the flight closest to the expected time."""
    best = None
    for f in re.findall(r"<flight [^>]*>(.*?)</flight>", xml, re.S):
        tag = lambda k: (re.search(rf"<{k}>([^<]*)</{k}>", f) or [None, None])[1]  # noqa: E731
        if _num(tag("flight_id")) not in candidates(number):
            continue
        t = _utc(tag("schedule_time"))
        if not t:
            continue
        diff = abs((t - local).total_seconds())
        if best is None or diff < best[0]:
            code = re.search(r'<status code="(\w)"', f)
            st = AVINOR_STATUS.get(code.group(1) if code else "")
            best = (diff, {"disk": tag("check_in"), "gate": tag("gate"), "bagage": tag("belt"), "status": st,
                           "lyft": st == "Departed", "landat": st == "Arrived"})
    return best[1] if best and best[0] < 6 * 3600 else None


FRA_STATUS = {
    "departed": "Departed", "off block": "Off Block", "gate open": "Gate Open", "boarding": "Boarding",
    "final call": "Final Call", "gate closing": "Gate Closed", "gate closed": "Gate Closed", "cancelled": "Cancelled",
    "landed": "Landed", "on position": "Arrived", "baggage delivery": "Bags on Belt",
    "baggage delivery finished": "All Bags on Belt", "delayed": "Delayed", "diverted": "Diverted",
}


def parse_fra(data: dict, kind: str, number: str, local: dt.datetime) -> dict | None:
    """Frankfurt search: the flight closest to the expected time."""
    best = None
    for x in (data.get(kind) or {}).get("data") or []:
        if not ({_num(x.get("fnr"))} | {_num(c) for c in x.get("cs") or []}) & candidates(number):
            continue
        t = dt_util.parse_datetime(re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", x.get("sched") or ""))
        if not t:
            continue
        diff = abs((t - local).total_seconds())
        if best is None or diff < best[0]:
            st = FRA_STATUS.get((x.get("status") or "").strip().lower())
            if kind == "arrivals" and st in ("Departed", "Off Block"):
                st = None  # refers to the departure at the other end
            best = (diff, {
                "disk": x.get("schalter") or None, "gate": x.get("gate") or None,
                "bagage": ", ".join(x.get("bag") or []) or None,
                "terminal": f"{x['terminal']}{x.get('halle') or ''}" if x.get("terminal") else None,
                "status": st, "lyft": st == "Departed", "landat": st in ("Landed", "Arrived", "Bags on Belt", "All Bags on Belt"),
                "klar": st == "All Bags on Belt",
            })
    return best[1] if best and best[0] < 6 * 3600 else None


def parse_ltn(page: str) -> dict:
    """Luton flight page for an arriving flight: baggage belt and status."""
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>", "", page, flags=re.S))))
    belt = re.search(r"Belt\s+([A-Z0-9]+)", text)
    head = re.search(r"Scheduled at \d\d:\d\d\s+(.{0,40}?)\s+Flight No", text)
    low = (head.group(1) if head else "").lower()
    st = ("All Bags on Belt" if "delivered" in low else "Landed" if ("landed" in low or "arrived" in low)
          else "Cancelled" if "cancel" in low else "Delayed" if "delay" in low else None)
    return {"bagage": belt.group(1) if belt else None, "status": st,
            "landat": st in ("Landed", "All Bags on Belt"), "klar": st == "All Bags on Belt"}



def _epoch(val) -> dt.datetime | None:
    try:
        return dt_util.utc_from_timestamp(float(val)) if val else None
    except (TypeError, ValueError):
        return None


def _iso(val) -> str | None:
    t = _epoch(val)
    return t.isoformat() if t else None


def parse_fr24(fl: dict, kind: str) -> dict:
    """Flightradar24 data in the same shape as the Swedavia row (times at the home airport)."""
    side = "departure" if kind == "departures" else "arrival"
    real = _iso(fl.get(f"time_real_{side}"))
    if real:
        code = "ACT" if kind == "departures" else "LAN"
    elif kind == "arrivals" and fl.get("time_real_departure"):
        code = "AIR"  # in the air
    else:
        code = "SCH"
    term = fl.get("airport_origin_terminal" if kind == "departures" else "airport_destination_terminal")
    return {
        "id": fl.get("flight_number"),
        "planerad": _iso(fl.get(f"time_scheduled_{side}")),
        "beraknad": _iso(fl.get(f"time_estimated_{side}")),
        "faktisk": real,
        "status_kod": code,
        "status": None,
        "terminal": f"T{term}" if term and not str(term).upper().startswith("T") else term,
        "gate": None,
        "gate_status": None,
        "bagageband": None,
        "forsta_vaskan": None,
        "anmarkning": "",
    }


