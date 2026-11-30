"""Constants for Flight Watch (Flygbevakning)."""

from __future__ import annotations

import datetime as dt
import re

DOMAIN = "flygbevakning"
SIGNAL = f"{DOMAIN}_update"
PANEL_PATH = "flights"
STATIC_URL = "/flygbevakning_static"

# Swedavia's public flight board (same one swedavia.se uses, no API key).
BOARD = "https://www.swedavia.se/services/publicflightsboard/v3/{kind}/{lang}/{airport}/{date}"
SWEDAVIA_AIRPORTS = {"ARN", "GOT", "BMA", "MMX", "LLA", "UME", "OSD", "VBY", "KRN", "RNB"}
# Calendar line that marks a flight: "Flight: QR168 ARN→DOH 2026-11-12 14:55" (time at the home airport),
# optionally followed by "(DOH 2026-11-12 22:15)" = local time at the other airport.
MARKER = re.compile(
    r"(?:Flyg|Flight|Fly|Lento|Flug|Vol|Vuelo|Volo|Vlucht|Lot|Voo):\s*([A-Z0-9]{2}\d{1,4}[A-Z]?)\s+([A-Z]{3})\s*(?:→|->|-)\s*"
    r"([A-Z]{3})\s+(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})(?:\s*\(\s*[A-Z]{3}\s+(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2})\s*\))?"
)
FLIGHT_RE = re.compile(r"^[A-Z0-9]{2}\d{1,4}[A-Z]?$")
WATCH_BEFORE = dt.timedelta(hours=24)  # start watching this long before
WATCH_AFTER = dt.timedelta(hours=4)  # stop this long after the scheduled time
DELAY_NOTIFY_MIN = 10  # a new estimate this far off = notification
QUIET_ETA_MIN = 3  # smaller changes of the estimate are written to the flight's log without a notification
CACHE = dt.timedelta(minutes=4)
BEFORE_LANDING = dt.timedelta(hours=1)
MAX_BYTES = 15 * 1024 * 1024

# Notification categories (each can be switched off in the options).
CATEGORIES = ("delay", "progress", "gate", "baggage", "reminder", "leave")

FR24_ADD = "text.flightradar24_add_to_track"
FR24_REMOVE = "text.flightradar24_remove_from_track"
FR24_TRACKED = "sensor.flightradar24_additional_tracked"
# Add to Flightradar24 this long before the scheduled time at the home airport.
FR24_BEFORE = {"arrivals": dt.timedelta(hours=10), "departures": dt.timedelta(hours=3)}
FR24_EVENTS = {
    "flightradar24_tracked_left_gate": "left_gate",
    "flightradar24_tracked_took_off": "took_off",
    "flightradar24_tracked_landed": "landed",
    "flightradar24_tracked_arrived_gate": "arrived_gate",
}

# Config keys
CONF_AIRPORT = "airport"
CONF_AIRPORT_NAME = "airport_name"
CONF_LOCATION = "location"
CONF_CALENDARS = "calendars"
CONF_SAVE_CALENDAR = "save_calendar"
CONF_HOURS_BEFORE = "hours_before"
CONF_NOTIFY_ALL = "notify_all"
CONF_TRAVELERS = "travelers"
CONF_TRAVELER_NOTIFY = "traveler_notify"
CONF_AI_TASK = "ai_task"
CONF_FR24 = "flightradar24"
CONF_SWEDAVIA = "swedavia"
CONF_BAGGAGE = "baggage"
CONF_GATE = "gate"
CONF_LIVE_ACTIVITY = "live_activity"  # one live, updating notification per flight (off by default)
CONF_OTHER_AIRPORTS = "other_airports"
CONF_CATEGORIES = "categories"
CONF_ORIGIN = "origin"  # zone to drive from (default zone.home)
CONF_AIRPORT_COORDS = "airport_coords"  # {"latitude", "longitude"}
CONF_PICKUP_MARGIN = "pickup_margin"  # be at the airport this many minutes after landing when picking up
CONF_LEAVE_LEAD = "leave_lead"  # notify this many minutes before it's time to leave
CONF_NAVIGATOR = "navigator"  # app for the "Navigate there" button: apple, google or waze
NAVIGATORS = ("apple", "google", "waze")
LIVE_ACTION = "FLYGBEVAKNING_LIVE|"  # notification button that starts the Live Activity on that phone
# Android: deliver at once, and show in Android Auto / Android Automotive. iPhone ignores these keys.
ANDROID_DATA = {"priority": "high", "ttl": 0, "car_ui": True}

DEFAULTS = {
    CONF_HOURS_BEFORE: 2.0,
    CONF_NOTIFY_ALL: [],
    CONF_TRAVELERS: [],
    CONF_TRAVELER_NOTIFY: {},
    CONF_FR24: True,
    CONF_SWEDAVIA: False,
    CONF_BAGGAGE: True,
    CONF_GATE: True,
    CONF_LIVE_ACTIVITY: False,
    CONF_NAVIGATOR: "apple",
    CONF_OTHER_AIRPORTS: True,
    CONF_CATEGORIES: list(CATEGORIES),
    CONF_ORIGIN: "zone.home",
    CONF_PICKUP_MARGIN: 15,
    CONF_LEAVE_LEAD: 10,
}
NOMINATIM = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "HomeAssistant-flygbevakning"

# Airports with their own open flight board (gate, check-in, baggage belt).
HAMAD = "https://dohahamadairport.com/webservices/fids?type={kind}&startTime={start}&endTime={end}&globalSearch={num}"
KEF_URL = "https://www.kefairport.is/en/flights"
DXB_URL = "https://dubaiairports.ae/docs/passengerslibraries/flights-library/flights-data.json"
LGW_URL = "https://www.gatwickairport.com/flights"
LTN_URL = "https://www.london-luton.co.uk/flights"
FRA_URL = "https://www.frankfurt-airport.com/en/_jcr_content.flights.json/filter?perpage=50&lang=en&page=1&flighttype={kind}&time={time}"
SAW_URL = "https://www.sabihagokcen.aero/flight-search-results.find({num})"
AENA_URL = "https://www.aena.es/sites/Satellite?pagename=AENA_ConsultarVuelos&airport={apt}&flightType={typ}&dosDias=si"
# name, time zone, approx. flight time to/from Stockholm (fallback when the other end's time is unknown)
# and source.
REMOTE = {
    "DOH": {"namn": "Doha", "tz": "Asia/Qatar", "timmar": 6.5, "kalla": "hamad"},
    "DXB": {"namn": "Dubai", "tz": "Asia/Dubai", "timmar": 6.2, "kalla": "dxb"},
    "DWC": {"namn": "Dubai World Central", "tz": "Asia/Dubai", "timmar": 6.2, "kalla": "dxb"},
    "KEF": {"namn": "Keflavík", "tz": "Atlantic/Reykjavik", "timmar": 3.2, "kalla": "kef"},
    "LGW": {"namn": "Gatwick", "tz": "Europe/London", "timmar": 2.5, "kalla": "lgw"},
    "LTN": {"namn": "Luton", "tz": "Europe/London", "timmar": 2.4, "kalla": "ltn"},
    "FRA": {"namn": "Frankfurt", "tz": "Europe/Berlin", "timmar": 2.1, "kalla": "fra"},
    "SAW": {"namn": "Sabiha Gökçen", "tz": "Europe/Istanbul", "timmar": 3.6, "kalla": "saw"},
}
# Aena airports in Spain (same open board for all).
for _iata, _namn, _tim, _tz in [
    ("ALC", "Alicante", 3.9, "Europe/Madrid"), ("AGP", "Málaga", 4.2, "Europe/Madrid"),
    ("BCN", "Barcelona", 3.2, "Europe/Madrid"), ("MAD", "Madrid", 3.7, "Europe/Madrid"),
    ("PMI", "Palma", 3.3, "Europe/Madrid"), ("IBZ", "Ibiza", 3.5, "Europe/Madrid"),
    ("VLC", "Valencia", 3.6, "Europe/Madrid"), ("SVQ", "Sevilla", 4.1, "Europe/Madrid"),
    ("RMU", "Murcia", 3.9, "Europe/Madrid"), ("GRX", "Granada", 4.0, "Europe/Madrid"),
    ("MAH", "Menorca", 3.2, "Europe/Madrid"), ("BIO", "Bilbao", 3.2, "Europe/Madrid"),
    ("TFS", "Tenerife Sur", 5.6, "Atlantic/Canary"), ("TFN", "Tenerife Norte", 5.6, "Atlantic/Canary"),
    ("LPA", "Gran Canaria", 5.6, "Atlantic/Canary"), ("ACE", "Lanzarote", 5.3, "Atlantic/Canary"),
    ("FUE", "Fuerteventura", 5.4, "Atlantic/Canary"),
]:
    REMOTE[_iata] = {"namn": _namn, "tz": _tz, "timmar": _tim, "kalla": "aena"}
# Aena status codes (inferred from the board times): departures (S) and arrivals (L).
# Avinor (all Norwegian airports): open and free to use.
AVINOR_URL = "https://asrv.avinor.no/XmlFeed/v1.0?airport={apt}&TimeFrom=6&TimeTo=24&direction={dir}"
AVINOR_STATUS = {"A": "Arrived", "D": "Departed", "C": "Cancelled", "E": "New Time"}
for _iata, _namn, _tim in [
    ("OSL", "Oslo", 1.0), ("BGO", "Bergen", 1.3), ("TRD", "Trondheim", 1.2), ("SVG", "Stavanger", 1.3),
    ("TOS", "Tromsø", 2.0), ("BOO", "Bodø", 1.8), ("AES", "Ålesund", 1.3), ("KRS", "Kristiansand", 1.1),
]:
    REMOTE[_iata] = {"namn": _namn, "tz": "Europe/Oslo", "timmar": _tim, "kalla": "avinor"}
AENA_STATUS = {
    "S": {"EMB": "Boarding", "ULL": "Final Call", "CER": "Gate Closed", "BOR": "Departed", "RET": "Delayed",
          "CAN": "Cancelled"},
    "L": {"FNL": "Final Approach", "LND": "Landed", "IBK": "Arrived", "BOR": "Arrived", "RET": "Delayed",
          "CAN": "Cancelled", "DES": "Diverted"},
}
# Airlines with different codes on different boards (IATA in the booking, ICAO on the board).
ALIAS = {
    "U2": ["EZY", "EJU", "EZS", "EC", "DS"], "DS": ["EZS"], "EC": ["EJU"], "BA": ["BAW"], "W6": ["WZZ", "W4", "W9"],
    "FR": ["RYR"], "BY": ["TOM"], "LS": ["EXS"], "VY": ["VLG"], "FI": ["ICE"], "SK": ["SAS"],
    "DY": ["NAX", "NSZ", "D8", "IBK"], "D8": ["IBK", "DY"], "QR": ["QTR"], "EK": ["UAE"], "TK": ["THY"],
    "PC": ["PGT"], "VF": ["TKJ"], "AF": ["AFR"], "FZ": ["FDB"], "G9": ["ABY"], "EY": ["ETD"], "IB": ["IBE"], "UX": ["AEA"],
}


KEF_STATUS = {
    "ATD": "Departed", "ON": "Landed", "LND": "Landed", "BDO": "Boarding", "BDF": "Final Call",
    "BDC": "Gate Closed", "CNL": "Cancelled", "DLY": "Delayed", "FBB": "Bags on Belt", "LBB": "All Bags on Belt",
}
# Board status (English, as the boards report it) → translation key.
STATUS_KEY = {
    "Departed": "departed", "Airborne": "departed", "Boarding": "boarding", "Final Call": "final_call",
    "Gate Open": "gate_open", "Gate Closed": "gate_closed", "Delayed": "delayed", "Cancelled": "cancelled",
    "Landed": "landed", "Arrived": "landed", "Diverted": "diverted", "New Time": "new_time",
    "Bags on Belt": "bags_on_belt", "All Bags on Belt": "all_bags_on_belt", "Final Approach": "final_approach",
    "Off Block": "off_block",
}
