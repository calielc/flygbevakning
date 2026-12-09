"""The flight watcher: finds flights in calendars, follows them and sends notifications."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
from types import SimpleNamespace
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    ANDROID_DATA,
    AENA_URL, AVINOR_URL, BEFORE_LANDING, BOARD, CACHE, CONF_AIRPORT, CONF_AIRPORT_NAME, CONF_BAGGAGE,
    CONF_AIRPORT_COORDS, CONF_CALENDARS, CONF_CATEGORIES, CONF_FR24, CONF_LEAVE_LEAD, CONF_ORIGIN, CONF_PICKUP_MARGIN,
    CONF_LIVE_ACTIVITY, CONF_NAVIGATOR, LIVE_ACTION,
    NOMINATIM, PANEL_PATH, USER_AGENT, CONF_GATE, CONF_HOURS_BEFORE, CONF_NOTIFY_ALL, CONF_OTHER_AIRPORTS,
    CONF_SWEDAVIA, CONF_TRAVELER_NOTIFY, CONF_TRAVELERS, DELAY_NOTIFY_MIN, QUIET_ETA_MIN, DOMAIN, DXB_URL, FR24_ADD, FR24_BEFORE,
    FLIGHT_RE, FR24_EVENTS, FR24_REMOVE, FR24_TRACKED, FRA_URL, HAMAD, KEF_URL, LGW_URL, LTN_URL, MARKER, REMOTE, SAW_URL,
    SIGNAL, STATUS_KEY, SWEDAVIA_AIRPORTS, WATCH_AFTER, WATCH_BEFORE,
)
from . import live as live_activity
from . import parking
from .i18n import driver_labels, lang_of, status, t
from .sources import (
    _epoch, _hm, _num, _utc, candidates, find_on_board, norm_aena, norm_dxb, norm_hamad, norm_kef, parse_avinor,
    parse_flight, parse_fr24, parse_fra, parse_lgw, parse_ltn, parse_saw,
)

_LOGGER = logging.getLogger(__name__)

Line = tuple[str, str]  # (category, text)


class Watcher:
    def __init__(self, hass: HomeAssistant, conf: dict) -> None:
        self.hass = hass
        self.conf = conf
        self.store = Store(hass, 1, f"{DOMAIN}.flyg")
        self._remote_cache: dict[str, tuple[dt.datetime, Any]] = {}
        self.flights: dict[str, dict] = {}  # key "QR168_2026-11-12_departures"
        self._cache: dict[tuple[str, str], tuple[dt.datetime, list]] = {}
        self._airport_xy: tuple[float, float] | None = None
        self.last_parking = ""
        self._zones: dict[str, dt.tzinfo] = {}  # resolved in async_load, so no disk I/O on the event loop

    # ---- helpers
    @property
    def lang(self) -> str:
        return lang_of(self.hass)

    @property
    def home(self) -> str:
        return self.conf[CONF_AIRPORT].upper()

    @property
    def home_name(self) -> str:
        return self.conf.get(CONF_AIRPORT_NAME) or self.home

    @property
    def swedavia_ok(self) -> bool:
        return self.home in SWEDAVIA_AIRPORTS

    def _t(self, key: str, **kw) -> str:
        return t(self.lang, key, **kw)

    def _status(self, raw: str | None) -> str | None:
        return status(self.lang, raw, STATUS_KEY)

    def _prev(self, x) -> str:
        return self._t("prev", x=x) if x else ""

    async def async_load(self) -> None:
        self.flights = (await self.store.async_load()) or {}
        for name in {info["tz"] for info in REMOTE.values()}:
            zone = await dt_util.async_get_time_zone(name)
            if zone:
                self._zones[name] = zone

    def _zone(self, apt: str) -> dt.tzinfo:
        return self._zones.get(REMOTE[apt]["tz"]) or dt_util.get_default_time_zone()

    def _save(self) -> None:
        self.store.async_delay_save(lambda: self.flights, 5)
        async_dispatcher_send(self.hass, SIGNAL)

    # ---- calendars
    async def scan_calendars(self) -> None:
        now = dt_util.now()
        start, end = now - dt.timedelta(days=1), now + dt.timedelta(days=60)
        seen = set()
        for eid in self.conf.get(CONF_CALENDARS) or []:
            if self.hass.states.get(eid) is None:
                continue
            try:
                res = await self.hass.services.async_call(
                    "calendar", "get_events",
                    {"entity_id": eid, "start_date_time": start.isoformat(), "end_date_time": end.isoformat()},
                    blocking=True, return_response=True,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Could not read %s: %s", eid, err)
                continue
            evs = [SimpleNamespace(summary=e.get("summary"), description=e.get("description"))
                   for e in ((res or {}).get(eid) or {}).get("events") or []]
            for ev in evs:
                m = MARKER.search(ev.description or "")
                if not m:
                    continue
                num, src, dst, day, hhmm, o_day, o_hhmm = m.groups()
                kind = "departures" if src == self.home else "arrivals" if dst == self.home else None
                if not kind:
                    continue
                key = f"{num}_{day}_{kind}"
                seen.add(key)
                h, mi = map(int, hhmm.split(":"))
                sched = dt_util.start_of_local_day(dt.date.fromisoformat(day)).replace(hour=h, minute=mi)
                who = (ev.summary or "").split(":", 1)[0].strip() if ":" in (ev.summary or "") else ""
                drivers = self._drivers_in(ev.description or "")
                f = self.flights.setdefault(key, {"senast": None, "notiser": []})
                f.update(nummer=num, fran=src, till=dst, datum=day, typ=kind, planerad_lokal=sched.isoformat(),
                         titel=ev.summary, vem=who, kalender=eid,
                         skjuts=f["skjuts_byte"] if f.get("skjuts_byte") is not None else drivers,
                         andra_lokal=f"{o_day} {o_hhmm}" if o_day and o_hhmm else f.get("andra_lokal"))
        # Forget flights that are no longer in the calendar and have passed.
        for key in list(self.flights):
            f = self.flights[key]
            sched = dt_util.parse_datetime(f.get("planerad_lokal") or "")
            if key not in seen and (not sched or sched < now - dt.timedelta(days=3)):
                self.flights.pop(key)
        self._save()

    # ---- Swedavia
    async def _board(self, kind: str, day: str) -> list[dict]:
        now = dt_util.utcnow()
        hit = self._cache.get((kind, day))
        if hit and now - hit[0] < CACHE:
            return hit[1]
        url = BOARD.format(kind=kind, lang="sv" if self.lang == "sv" else "en", airport=self.home, date=day)
        sess = async_get_clientsession(self.hass)
        async with sess.get(url, headers={"Accept": "application/json"}, timeout=aiohttp.ClientTimeout(total=30)) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
        board = data.get("flights") or []
        self._cache[(kind, day)] = (now, board)
        return board

    def _swedavia_full(self) -> bool:
        return bool(self.conf.get(CONF_SWEDAVIA)) and self.swedavia_ok

    def _due(self, f: dict, now: dt.datetime) -> bool:
        sched = dt_util.parse_datetime(f.get("planerad_lokal") or "")
        if not sched:
            return False
        if f.get("fr24_klar") and (f["typ"] == "departures" or not self.conf.get(CONF_BAGGAGE) or f.get("bagage_klar")):
            return False
        if (f["typ"] == "departures" and (f.get("senast") or {}).get("faktisk")
                and not self._swedavia_full() and not self.conf.get(CONF_OTHER_AIRPORTS)):
            return False
        last = f.get("senast") or {}
        code = last.get("status_kod")
        if code == "CAN" or (f["typ"] == "departures" and code == "ACT"):
            return False  # cancelled or departed
        if f["typ"] == "arrivals" and last.get("forsta_vaskan"):
            return False  # landed and the bags are coming
        return sched - WATCH_BEFORE <= now <= sched + WATCH_AFTER

    # ---- Flightradar24
    def _fr24_ok(self) -> bool:
        return bool(self.conf.get(CONF_FR24)) and self.hass.states.get(FR24_ADD) is not None

    def fr24_flight(self, number: str) -> dict | None:
        st = self.hass.states.get(FR24_TRACKED)
        for fl in (st.attributes.get("flights") or []) if st else []:
            if isinstance(fl, dict) and str(fl.get("flight_number") or "").upper() == number:
                return fl
        return None

    def _fr24_tracked(self) -> set[str]:
        st = self.hass.states.get(FR24_TRACKED)
        out = set()
        for fl in (st.attributes.get("flights") or []) if st else []:
            if isinstance(fl, dict):
                out |= {str(fl.get("flight_number") or "").upper(), str(fl.get("callsign") or "").upper()}
        return out

    async def _fr24_set(self, entity: str, number: str) -> None:
        await self.hass.services.async_call("text", "set_value", {"entity_id": entity, "value": number}, blocking=True)

    async def fr24_sync(self, now: dt.datetime) -> None:
        """Add flights to Flightradar24 as they approach, remove them when done."""
        if not self._fr24_ok():
            return
        tracked = self._fr24_tracked()
        for f in self.flights.values():
            sched = dt_util.parse_datetime(f.get("planerad_lokal") or "")
            if not sched:
                continue
            num = f["nummer"]
            if f.get("borttagen") or f.get("fr24_klar") or now > sched + dt.timedelta(hours=8):
                if f.get("fr24") and num in tracked:
                    await self._fr24_set(FR24_REMOVE, num)
                f["fr24"] = None
                continue
            if sched - FR24_BEFORE[f["typ"]] <= now and num not in tracked:
                last = dt_util.parse_datetime(f.get("fr24_forsok") or "") if f.get("fr24_forsok") else None
                if last and now - last < dt.timedelta(minutes=30):
                    continue
                f["fr24_forsok"] = now.isoformat()
                try:
                    await self._fr24_set(FR24_ADD, num)
                    f["fr24"] = "tracked"
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("Could not add %s to Flightradar24: %s", num, err)

    def fr24_line(self, kind: str, ev: str, data: dict) -> Line | None:
        org = data.get("airport_origin_city") or data.get("airport_origin_name") or self._t("fr_origin")
        dst = data.get("airport_destination_city") or data.get("airport_destination_name") or self._t("fr_dest")
        eta = _epoch(data.get("time_estimated_arrival"))
        if ev == "left_gate":
            return ("progress", self._t("fr_left_gate", org=org))
        if ev == "took_off":
            # When the event fires, FR24's "real departure" can still be the off-block time from the gate,
            # so the event itself is the best take-off time.
            dep = dt_util.utcnow()
            txt = self._t("fr_took_off", org=org) + f" {_hm(dep)}"
            return ("progress", txt + (self._t("fr_eta", time=_hm(eta), dst=dst) if eta else ""))
        if ev == "landed":
            if kind == "arrivals" and self._swedavia_full():
                return None  # Swedavia reports the landing at home
            real = _epoch(data.get("time_real_arrival"))
            place = self.home_name if kind == "arrivals" else dst
            return ("progress", self._t("fr_landed", place=place, time=_hm(real or dt_util.utcnow())))
        if ev == "arrived_gate":
            return ("progress", self._t("fr_at_gate", place=self.home_name if kind == "arrivals" else dst))
        return None

    async def on_fr24(self, event) -> None:
        kind_ev = FR24_EVENTS.get(event.event_type)
        data = event.data or {}
        num = str(data.get("flight_number") or "").upper()
        now = dt_util.now()
        for f in self.flights.values():
            sched = dt_util.parse_datetime(f.get("planerad_lokal") or "")
            if f.get("borttagen") or f["nummer"] != num or not sched or abs(sched - now) > dt.timedelta(hours=20):
                continue
            seen = f.setdefault("fr24_handelser", [])
            if kind_ev in seen:
                continue
            seen.append(kind_ev)
            if kind_ev == "landed" and f["typ"] == "arrivals":
                f["landade"] = (_epoch(data.get("time_real_arrival")) or dt_util.utcnow()).isoformat()
            if (f["typ"] == "arrivals" and kind_ev == "arrived_gate") or (f["typ"] == "departures" and kind_ev == "landed"):
                f["fr24_klar"] = True
            line = self.fr24_line(f["typ"], kind_ev, data)
            if line:
                await self._log_and_notify(f, [line], now, "fr24")
            key = next((k for k, v in self.flights.items() if v is f), None)
            if key:
                try:
                    await live_activity.update(self, key, f, now, force=True)
                except Exception:  # noqa: BLE001
                    _LOGGER.exception("Live Activity for %s failed", key)
        self._save()

    # ---- changes against the last reading
    def changes(self, old: dict | None, new: dict, kind: str) -> list[Line]:
        old = old or {}
        out: list[Line] = []
        word = self._t("word_departure" if kind == "departures" else "word_landing")
        sched = _utc(new["planerad"])
        est, old_est = _utc(new["beraknad"]), _utc(old.get("beraknad"))
        if est and sched and not new["faktisk"]:
            diff = round((est - sched).total_seconds() / 60)
            moved = abs((est - old_est).total_seconds() / 60) if old_est else abs(diff)
            if moved >= DELAY_NOTIFY_MIN and abs(diff) >= DELAY_NOTIFY_MIN:
                sign = "+" if diff > 0 else "−"
                out.append(("delay", self._t("new_est", word=word, est=_hm(est), sched=_hm(sched), diff=f"{sign}{abs(diff)}")))
            elif old_est and moved >= DELAY_NOTIFY_MIN:
                out.append(("delay", self._t("back_on_time", word=word, est=_hm(est))))
        if new["status"] and new["status"] != old.get("status") and new["status_kod"] not in ("SCH",):
            out.append(("progress", new["status"]))
        if kind == "departures":
            if new["gate"] and new["gate"] != old.get("gate"):
                out.append(("gate", self._t("gate", gate=new["gate"]) + self._prev(old.get("gate"))))
            if new["gate_status"] and new["gate_status"] != old.get("gate_status"):
                out.append(("gate", new["gate_status"]))
        else:
            # The gate at home is only for the log (it rarely matters to whoever picks up).
            if new.get("gate") and new["gate"] != old.get("gate"):
                out.append(("quiet", f"{self._t('gate', gate=new['gate'])} – {self.home_name}" + self._prev(old.get("gate"))))
            if new["bagageband"] and new["bagageband"] != old.get("bagageband"):
                out.append(("baggage", self._t("belt", belt=new["bagageband"])))
            if new["forsta_vaskan"] and not old.get("forsta_vaskan"):
                out.append(("baggage", self._t("first_bag", time=_hm(_utc(new["forsta_vaskan"])))))
        return out

    async def baggage(self, f: dict, now: dt.datetime) -> list[Line]:
        """Gate (departure/arrival) and baggage (arrival) from Swedavia, when the home airport is a Swedavia one."""
        if self._swedavia_full() or not self.swedavia_ok:
            return []
        want_gate = bool(self.conf.get(CONF_GATE))
        want_bag = bool(self.conf.get(CONF_BAGGAGE)) and f["typ"] == "arrivals"
        if not (want_gate or want_bag) or f.get("bagage_klar"):
            return []
        last = f.get("senast") or {}
        when = _utc(last.get("faktisk")) or _utc(last.get("beraknad")) or dt_util.parse_datetime(f["planerad_lokal"])
        if not when:
            return []
        if f["typ"] == "departures":
            if now < when - dt.timedelta(hours=float(self.conf.get(CONF_HOURS_BEFORE, 2))):
                return []
            if last.get("faktisk") or now > when + dt.timedelta(hours=1):
                f["bagage_klar"] = True
                return []
        else:
            if now < when - dt.timedelta(minutes=30):
                return []
            if now > when + dt.timedelta(hours=2):
                f["bagage_klar"] = True
                return []
        try:
            raw = find_on_board(await self._board(f["typ"], f["datum"]), f["nummer"])
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Swedavia could not be read for %s: %s", f["nummer"], err)
            return []
        if raw is None:
            return []
        row = parse_flight(raw, f["typ"], self.lang)
        old = f.setdefault("bagage", {})
        # Shared memory with the main watcher: what has been reported is not sent again.
        sent = f.setdefault("meddelat", {})
        for k_old, k_sent in (("band", "bagageband"), ("gate", "gate"), ("gate_status", "gate_status"), ("forsta", "forsta_vaskan")):
            if sent.get(k_sent):
                old[k_old] = sent[k_sent]
        lines: list[Line] = []
        if want_gate and row["gate"] and row["gate"] != old.get("gate"):
            key = "gate" if f["typ"] == "departures" else "plane_gate"
            lines.append(("gate", self._t(key, gate=row["gate"]) + self._prev(old.get("gate"))))
            old["gate"] = sent["gate"] = row["gate"]
        if want_gate and f["typ"] == "departures" and row["gate_status"] and row["gate_status"] != old.get("gate_status"):
            old["gate_status"] = sent["gate_status"] = row["gate_status"]
            lines.append(("gate", row["gate_status"]))
        if not want_bag:
            return lines
        bag = raw.get("baggage") or {}
        if bag.get("baggageClaimUnit") and bag["baggageClaimUnit"] != old.get("band"):
            lines.append(("baggage", self._t("belt", belt=bag["baggageClaimUnit"]) + self._prev(old.get("band"))))
            old["band"] = sent["bagageband"] = bag["baggageClaimUnit"]
        if bag.get("firstBagUtc") and not old.get("forsta"):
            old["forsta"] = sent["forsta_vaskan"] = bag["firstBagUtc"]
            lines.append(("baggage", self._t("first_bag", time=_hm(_utc(bag["firstBagUtc"])))))
        elif bag.get("estimatedFirstBagUtc") and not old.get("forsta") and bag["estimatedFirstBagUtc"] != old.get("beraknad_forsta"):
            old["beraknad_forsta"] = bag["estimatedFirstBagUtc"]
            lines.append(("baggage", self._t("first_bag_est", time=_hm(_utc(bag["estimatedFirstBagUtc"])))))
        if bag.get("lastBagUtc") and not old.get("sista"):
            old["sista"] = bag["lastBagUtc"]
            f["bagage_klar"] = True
            lines.append(("baggage", self._t("all_bags", time=_hm(_utc(bag["lastBagUtc"])))))
        return lines

    async def _fetch(self, key: str, url: str, kind: str = "json", method: str = "GET") -> Any:
        """Fetch a board with a cache (the same board is shared by several flights)."""
        hit = self._remote_cache.get(key)
        if hit and dt_util.utcnow() - hit[0] < CACHE:
            return hit[1]
        sess = async_get_clientsession(self.hass)
        kw: dict[str, Any] = {"timeout": aiohttp.ClientTimeout(total=40)}
        if method == "POST":
            kw["data"] = b""
        async with sess.request(method, url, **kw) as r:
            r.raise_for_status()
            data = await r.json(content_type=None) if kind == "json" else await r.text()
        self._remote_cache[key] = (dt_util.utcnow(), data)
        return data

    async def _remote_rows(self, apt: str, kind: str, number: str, day: dt.datetime) -> list[dict]:
        """Rows for the flight from the other airport's own board, normalised."""
        src = REMOTE[apt]["kalla"]
        nums = candidates(number)
        arr = kind == "arrivals"
        if src == "hamad":
            start, end = f"{day:%d-%m-%Y}%2000:00:00", f"{day:%d-%m-%Y}%2023:59:59"
            data = await self._fetch(f"doh_{kind}_{number}_{day:%Y%m%d}", HAMAD.format(kind=kind, start=start, end=end, num=number))
            return [norm_hamad(x) for x in data.get("flights") or [] if _num(x.get("flightNumber")) in nums]
        if src == "kef":
            page = await self._fetch("kef", KEF_URL, "text")
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
            rows: list[dict] = []

            def walk(o: Any) -> None:
                if isinstance(o, dict):
                    if "flightNumber" in o and "belt" in o:
                        rows.append(o)
                    for v in o.values():
                        walk(v)
                elif isinstance(o, list):
                    for v in o:
                        walk(v)
                elif isinstance(o, str) and o[:1] in "[{" and "flightNumber" in o:
                    try:
                        walk(json.loads(o))  # the board is embedded as JSON text in the page
                    except ValueError:
                        pass

            walk(json.loads(m.group(1)) if m else {})
            return [norm_kef(x) for x in rows if _num(x.get("flightNumber")) in nums and bool(x.get("arrival")) == arr]
        if src == "dxb":
            data = await self._fetch("dxb", DXB_URL)
            flag = "A" if arr else "D"
            out = []
            for x in data.get("Flights") or []:
                if x.get("arrivalDepartureFlag") != flag or (x.get("homePort") and x["homePort"] != apt):
                    continue
                codes = {_num(x.get("flightNumber"))} | {_num(c) for c in str(x.get("jointFlightNumber") or "").split("\t")}
                if codes & nums:
                    when = _utc(x.get("scheduledOnblockTime") if arr else x.get("scheduledoffblockTime"))
                    if when is None or abs(when - day) < dt.timedelta(hours=14):
                        out.append(norm_dxb(x))
            return out
        if src == "aena":
            data = await self._fetch(f"aena_{apt}_{kind}", AENA_URL.format(apt=apt, typ="L" if arr else "S"), method="POST")
            want = f"{day:%d/%m/%Y}"
            out = []
            for x in data or []:
                codes = {_num(f"{x.get(k) or ''}{x.get('numVuelo') or ''}") for k in ("iataCompania", "compania", "oaciCompania")}
                if codes & nums and x.get("fecha") == want:
                    out.append(norm_aena(x))
            return out
        if src == "lgw":
            page = await self._fetch(f"lgw_{kind}", LGW_URL + ("" if arr else "?destination=D"), "text")
            rows_lgw = parse_lgw(page, kind)
            return [rows_lgw[n] for n in nums if n in rows_lgw][:1]
        if src == "fra":
            # The board gives at most 50 flights (~1 h) per call: start just before the expected time.
            frm = (day - dt.timedelta(minutes=40)).astimezone(dt.timezone.utc)
            frm = frm.replace(minute=frm.minute - frm.minute % 10, second=0, microsecond=0)
            data = await self._fetch(f"fra_{kind}_{frm:%Y%m%d%H%M}", FRA_URL.format(kind=kind, time=f"{frm:%Y-%m-%dT%H:%M:%S.000Z}"))
            row = parse_fra({kind: data}, kind, number, day)
            return [row] if row else []
        if src == "avinor":
            xml = await self._fetch(f"avinor_{apt}_{kind}", AVINOR_URL.format(apt=apt, dir="A" if arr else "D"), "text")
            row = parse_avinor(xml, number, day)
            return [row] if row else []
        if src == "saw":
            page = await self._fetch(f"saw_{number}", SAW_URL.format(num=number), "text")
            row = parse_saw(page, kind, number, day)
            return [row] if row else []
        if src == "ltn":
            if not arr:
                return []  # Luton's board only shows arrivals
            page = await self._fetch("ltn", LTN_URL, "text")
            listed = set(re.findall(r"fltnmbr=([A-Z0-9]+)", page))
            hit = next((n for n in nums if n in listed), None)
            if not hit:
                return []
            det = await self._fetch(f"ltn_{hit}", f"{LTN_URL}/flight-detail?fltnmbr={hit}", "text")
            return [parse_ltn(det)]
        return []

    def _remote_local(self, t: dt.datetime | None, apt: str) -> str | None:
        if not t:
            return None
        info = REMOTE[apt]
        return self._t("local_time", time=t.astimezone(self._zone(apt)).strftime("%H:%M"), name=info["namn"])

    def remote_lines(self, n: dict, kind: str, old: dict, apt: str) -> list[Line]:
        name = REMOTE[apt]["namn"]
        out: list[Line] = []
        if kind == "departures":
            if n.get("disk") and n["disk"] != old.get("disk"):
                old["disk"] = n["disk"]
                out.append(("gate", self._t("checkin", name=name, desk=n["disk"])))
            if n.get("gate") and n["gate"] != old.get("gate"):
                opens = self._remote_local(n.get("oppnar"), apt)
                term = self._t("terminal_part", t=n["terminal"]) if n.get("terminal") else ""
                out.append(("gate", f"{name}: " + self._t("gate", gate=n["gate"]) + term + self._prev(old.get("gate"))
                            + (self._t("opens", time=opens) if opens else "")))
                old["gate"] = n["gate"]
        elif n.get("bagage") and n["bagage"] != old.get("bagage"):
            out.append(("baggage", f"{name}: " + self._t("belt", belt=n["bagage"]) + self._prev(old.get("bagage"))))
            old["bagage"] = n["bagage"]
        st = n.get("status")
        if st and st not in ("Scheduled", "On Time", "Estimated") and st != old.get("status"):
            old["status"] = st
            out.append(("progress", f"{name}: {self._status(st)}"))
        return out

    def _other_end(self, f: dict, apt: str) -> dt.datetime:
        """When the flight departs from / lands at the other airport."""
        if f.get("andra_lokal"):
            try:
                naive = dt.datetime.strptime(f["andra_lokal"], "%Y-%m-%d %H:%M")
                return naive.replace(tzinfo=self._zone(apt))
            except (ValueError, KeyError):
                pass
        fl = self.fr24_flight(f["nummer"])
        if fl:
            side = "departure" if f["typ"] == "arrivals" else "arrival"
            when = _epoch(fl.get(f"time_scheduled_{side}"))
            if when:
                return when
        sched = dt_util.parse_datetime(f["planerad_lokal"])
        dur = dt.timedelta(hours=REMOTE[apt]["timmar"])  # rough: flight time to/from Stockholm
        return sched - dur if f["typ"] == "arrivals" else sched + dur

    async def remote_info(self, f: dict, now: dt.datetime) -> list[Line]:
        """Gate/check-in when departing from, and baggage belt when arriving at, airports with their own board."""
        if not self.conf.get(CONF_OTHER_AIRPORTS):
            return []
        apt = f["fran"] if f["typ"] == "arrivals" else f["till"]
        if apt not in REMOTE:
            return []
        old = f.setdefault("fjarr", f.pop("doha", {}) if apt == "DOH" else {})
        if old.get("klar"):
            return []
        mid = self._other_end(f, apt)
        if f["typ"] == "arrivals":  # departure from there: from check-in until just after take-off
            lo, hi = mid - dt.timedelta(hours=5.5), mid + dt.timedelta(hours=2.5)
        else:  # landing there: around the landing until the bags are out
            lo, hi = mid - dt.timedelta(hours=2.5), mid + dt.timedelta(hours=2.5)
        if now < lo:
            return []
        if now > hi + dt.timedelta(hours=1):
            old["klar"] = True
            return []
        kind = "departures" if f["typ"] == "arrivals" else "arrivals"
        day = mid.astimezone(self._zone(apt))
        try:
            rows = await self._remote_rows(apt, kind, f["nummer"], day)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("The board in %s could not be read for %s: %s", apt, f["nummer"], err)
            return []
        if not rows:
            return []
        n = rows[0]
        lines = self.remote_lines(n, kind, old, apt)
        if kind == "departures" and n.get("lyft"):
            old["klar"] = True
        if kind == "arrivals" and (n.get("klar") or (n.get("landat") and old.get("bagage"))):
            old["klar"] = True
        return lines

    # ---- the 5-minute loop
    async def poll(self, *_: Any) -> None:
        now = dt_util.now()
        try:
            await self.fr24_sync(now)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Flightradar24 sync failed: %s", err)
        for key, f in list(self.flights.items()):
            if f.get("borttagen"):
                continue
            try:
                await self._poll_one(key, f, now)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Watching %s failed", key)
            try:
                await live_activity.update(self, key, f, now)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Live Activity for %s failed", key)
        self._save()

    async def _poll_one(self, key: str, f: dict, now: dt.datetime) -> None:
        if f.get("parkering"):
            await parking.check(self, f, now)  # drives and parks: no pick-up, ETA home instead
        else:
            await self.leave_check(f, now)
        other = await self.remote_info(f, now)  # its own time window
        if other:
            await self._log_and_notify(f, other, now, (f["fran"] if f["typ"] == "arrivals" else f["till"]).lower())
        if not self._due(f, now):
            return
        # Interval: denser the closer (every 5 min within 6 h, otherwise every 30).
        sched = dt_util.parse_datetime(f["planerad_lokal"])
        if abs(sched - now) > dt.timedelta(hours=6) and now.minute % 30 >= 5:
            return
        bag_lines = await self.baggage(f, now)
        if bag_lines:
            await self._log_and_notify(f, bag_lines, now, "swedavia")
        if f.get("fr24_klar"):
            return
        if self._swedavia_full():
            try:
                raw = find_on_board(await self._board(f["typ"], f["datum"]), f["nummer"])
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Swedavia could not be read for %s: %s", key, err)
                return
            if raw is None:
                return
            new = parse_flight(raw, f["typ"], self.lang)
        else:
            fl = self.fr24_flight(f["nummer"])
            if fl is None:
                return
            new = parse_fr24(fl, f["typ"])
        if f["typ"] == "arrivals" and not new.get("gate"):
            # Arlanda's board often publishes the arrival gate late; Flightradar24 usually knows it hours earlier.
            fl24 = self.fr24_flight(f["nummer"])
            if fl24 and fl24.get("airport_destination_gate"):
                new["gate"] = str(fl24["airport_destination_gate"])
        # Compare with what has already been reported (also by the baggage watcher): no double notifications.
        seen = dict(f["senast"]) if f.get("senast") else None
        sent = f.setdefault("meddelat", {})
        if seen is not None:
            for k in ("bagageband", "gate", "gate_status", "forsta_vaskan"):
                if sent.get(k):
                    seen[k] = sent[k]
        lines = self.changes(seen, new, f["typ"])
        for k in ("bagageband", "gate", "gate_status", "forsta_vaskan"):
            if new.get(k):
                sent[k] = new[k]
        lines += self._quiet_eta(f, new, lines)
        first = f.get("senast") is None
        f["senast"] = new
        f["uppdaterad"] = now.isoformat()
        if first:
            lines = [("reminder", self._intro(f, new)), *lines]
        # An hour before the (estimated) landing at home.
        land = _utc(new["beraknad"]) or _utc(new["planerad"])
        if f["typ"] == "arrivals" and land and not new["faktisk"] and not f.get("timme_kvar"):
            left = land - dt_util.utcnow()
            if dt.timedelta(0) < left <= BEFORE_LANDING:
                f["timme_kvar"] = True
                term = new.get("terminal")
                term = self._t("terminal_part", t=term[1:] if str(term).startswith("T") else term) if term else ""
                lines.append(("reminder", self._t("lands_in", min=round(left.total_seconds() / 60), time=_hm(land)) + term))
        if lines:
            await self._log_and_notify(f, lines, now)

    def _quiet_eta(self, f: dict, new: dict, lines: list[Line]) -> list[Line]:
        """Log changes of the estimate that are too small to notify about, so the log keeps up with the flight."""
        est, sched = _utc(new["beraknad"]), _utc(new["planerad"])
        if not est or not sched or new["faktisk"]:
            return []
        logged = _utc(f.get("loggad_eta"))
        f["loggad_eta"] = new["beraknad"]
        if any(cat == "delay" for cat, _ in lines) or logged is None:
            return []
        if abs((est - logged).total_seconds()) < QUIET_ETA_MIN * 60:
            f["loggad_eta"] = logged.isoformat()  # measure from what the log last said, so slow drifts add up
            return []
        diff = round((est - sched).total_seconds() / 60)
        sign = "+" if diff > 0 else "−" if diff < 0 else "±"
        word = self._t("word_departure" if f["typ"] == "departures" else "word_landing")
        return [("quiet", self._t("new_est", word=word, est=_hm(est), sched=_hm(sched), diff=f"{sign}{abs(diff)}"))]

    def _intro(self, f: dict, new: dict) -> str:
        sched = _utc(new["planerad"]) or dt_util.parse_datetime(f["planerad_lokal"])
        if f["typ"] == "departures":
            be = sched - dt.timedelta(hours=float(self.conf.get(CONF_HOURS_BEFORE, 2))) if sched else None
            term = f", {new['terminal']}" if new.get("terminal") else ""
            return self._t("intro_dep", time=_hm(sched), term=term, airport=self.home_name, be=_hm(be))
        est = self._t("intro_est", time=_hm(_utc(new["beraknad"]))) if new.get("beraknad") else ""
        return self._t("intro_arr", time=_hm(sched), est=est)

    # ---- time to leave for the airport (departure, drop-off and pick-up)
    def _origin_xy(self) -> tuple[float, float] | None:
        z = self.hass.states.get(self.conf.get(CONF_ORIGIN) or "zone.home")
        if z and z.attributes.get("latitude") is not None:
            return float(z.attributes["latitude"]), float(z.attributes["longitude"])
        return None

    async def airport_xy(self) -> tuple[float, float] | None:
        c = self.conf.get(CONF_AIRPORT_COORDS) or {}
        if c.get("latitude") is not None and c.get("longitude") is not None:
            return float(c["latitude"]), float(c["longitude"])
        if self._airport_xy:
            return self._airport_xy
        self._airport_xy = await lookup_airport(self.hass, self.home, self.home_name)
        return self._airport_xy

    def _waze_region(self) -> str:
        cc = str(getattr(self.hass.config, "country", "") or "").upper()
        return "us" if cc == "US" else "na" if cc in ("CA", "MX") else "il" if cc == "IL" else "au" if cc in ("AU", "NZ") else "eu"

    async def drive_minutes(self, a: tuple[float, float] | None = None, b: tuple[float, float] | None = None) -> int | None:
        """Driving time in the traffic right now (Waze Travel Time integration). Default: home → the airport."""
        if not self.hass.services.has_service("waze_travel_time", "get_travel_times"):
            return None
        a, b = a or self._origin_xy(), b or await self.airport_xy()
        if not a or not b:
            return None
        try:
            resp = await self.hass.services.async_call(
                "waze_travel_time", "get_travel_times",
                {"origin": f"{a[0]},{a[1]}", "destination": f"{b[0]},{b[1]}", "region": self._waze_region()},
                blocking=True, return_response=True)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Waze: %s", err)
            return None
        times = [r["duration"] for r in (resp or {}).get("routes") or [] if r.get("duration")]
        return round(min(times)) if times else None

    def _phones_of(self, names: list[str]) -> set[str]:
        per = self.conf.get(CONF_TRAVELER_NOTIFY) or {}
        return {p for n in names for p in per.get(n) or []}

    async def leave_check(self, f: dict, now: dt.datetime) -> None:
        if "leave" not in set(self.conf.get(CONF_CATEGORIES) or []):
            return
        last = f.get("senast") or {}
        if f["typ"] == "departures":
            sched = _utc(last.get("planerad")) or dt_util.parse_datetime(f["planerad_lokal"])
            target = sched - dt.timedelta(hours=float(self.conf.get(CONF_HOURS_BEFORE, 2)))
        else:
            if last.get("faktisk") and _utc(last["faktisk"]) < now - dt.timedelta(minutes=30):
                return
            land = _utc(last.get("faktisk")) or _utc(last.get("beraknad")) or _utc(last.get("planerad")) \
                or dt_util.parse_datetime(f["planerad_lokal"])
            target = land + dt.timedelta(minutes=int(self.conf.get(CONF_PICKUP_MARGIN, 15)))
        if not target or now >= target or target - now > dt.timedelta(hours=4):
            return
        drive = f.get("restid") or {}
        fresh = drive.get("tid") and now - dt_util.parse_datetime(drive["tid"]) < dt.timedelta(minutes=10)
        if not fresh:
            mins = await self.drive_minutes()
            if mins is None:
                return
            drive = f["restid"] = {"tid": now.isoformat(), "min": mins}
        leave = target - dt.timedelta(minutes=drive["min"])
        lead = dt.timedelta(minutes=int(self.conf.get(CONF_LEAVE_LEAD, 10)))
        sent = dt_util.parse_datetime(f["aka"]) if f.get("aka") else None
        # Already told: only again if a delayed landing moved the leave time 15+ min later.
        if sent and not (f["typ"] == "arrivals" and leave - sent >= dt.timedelta(minutes=15)):
            return
        if now < leave - lead:
            return
        f["aka"] = leave.isoformat()
        on_board = self.travelers_of(f)
        who = f"{f['vem']}: " if f.get("vem") else ""
        if f["typ"] == "departures":
            text = self._t("leave_dep", who=who, num=f["nummer"], dep=_hm(sched), leave=_hm(leave),
                           airport=self.home_name, be=_hm(target), min=drive["min"])
            phones = self.recipients(f)
        else:
            text = self._t("leave_arr", who=who, num=f["nummer"], place=f["fran"], land=_hm(land), leave=_hm(leave),
                           min=drive["min"])
            # Pick-up: everyone chosen for all flights or for other travelers, but not those on the plane.
            mine = self._phones_of(on_board)
            others = self._phones_of([n for n in self.conf.get(CONF_TRAVELERS) or [] if n not in on_board])
            phones = [p for p in [*(self.conf.get(CONF_NOTIFY_ALL) or []), *sorted(others)] if p not in mine]
        drivers = [n for n in f.get("skjuts") or [] if n not in on_board]
        if drivers:
            # Someone was chosen to drive. Departures: everyone already gets it (recipients include the driver).
            # Pick-ups: only the driver; if one of them has no phone here, the phones for all flights get it with
            # their name, so someone can call them.
            text = "🚗 " + " & ".join(drivers) + ": " + text
        if drivers and f["typ"] == "arrivals":
            mine = self._phones_of(on_board)
            phones = sorted(self._phones_of(drivers))
            if any(not (self.conf.get(CONF_TRAVELER_NOTIFY) or {}).get(n) for n in drivers):
                phones += [p for p in self.conf.get(CONF_NOTIFY_ALL) or [] if p not in mine]
        if now >= leave:
            text += " " + self._t("leave_now")
        f["notiser"] = (f.get("notiser") or [])[-20:] + [{"tid": now.isoformat(), "text": [text], "kalla": "leave"}]
        title = self._t("leave_title", airport=self.home_name)
        maps = self.nav_url(await self.airport_xy())
        fkey = self._key_of(f)
        for target_svc in dict.fromkeys(p for p in phones if isinstance(p, str) and "." in p):
            dom, svc = target_svc.split(".", 1)
            data: dict[str, Any] = {"tag": f"leave-{f['nummer']}-{f['datum']}",
                                    "push": {"interruption-level": "time-sensitive"}, **ANDROID_DATA}
            actions = []
            if maps:
                # With CarPlay or Android Auto connected, the route opens in the car as well.
                data["url"] = data["clickAction"] = maps
                actions.append({"action": "URI", "title": self._t("act_drive"), "uri": maps})
            if fkey and target_svc.startswith("notify.mobile_app_"):
                actions.append(self._live_button(fkey, target_svc))
            if actions:
                data["actions"] = actions
            try:
                await self.hass.services.async_call(dom, svc, {"title": title, "message": text, "data": data}, blocking=False)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Notification to %s failed: %s", target_svc, err)

    # ---- notifications
    def _key_of(self, f: dict) -> str | None:
        return next((k for k, v in self.flights.items() if v is f), None)

    def nav_url(self, dest: tuple[float, float] | None) -> str | None:
        """Driving directions to the airport from where the phone is, in the chosen app."""
        if not dest:
            return None
        lat, lon = dest
        nav = self.conf.get(CONF_NAVIGATOR) or "apple"
        if nav == "waze":
            return f"https://waze.com/ul?ll={lat},{lon}&navigate=yes"
        if nav == "google":
            return f"https://www.google.com/maps/dir/?api=1&destination={lat},{lon}&travelmode=driving"
        return f"https://maps.apple.com/?daddr={lat},{lon}&dirflg=d"

    def _live_button(self, key: str, target: str) -> dict:
        return {"action": f"{LIVE_ACTION}{key}|{target}", "title": self._t("act_live")}

    def _live_offer(self, f: dict, target: str) -> bool:
        """Offer "Show in the car" while the flight's Live Activity isn't already on that phone."""
        st = f.get("live_activity") or {}
        if st.get("ended") or not target.startswith("notify.mobile_app_"):
            return False
        return not ((self.conf.get(CONF_LIVE_ACTIVITY) and st.get("started")) or target in (st.get("phones") or []))

    async def on_action(self, event) -> None:
        """A phone pressed "Show in the car": start the flight's Live Activity there (lock screen, CarPlay)."""
        act = str(event.data.get("action") or "")
        if not act.startswith(LIVE_ACTION):
            return
        key, _, target = act[len(LIVE_ACTION):].partition("|")
        f = self.flights.get(key)
        if not f or not target.startswith("notify.mobile_app_") or target not in self.recipients(f):
            return
        st = f.setdefault("live_activity", {})
        if st.get("ended"):
            return
        phones = st.setdefault("phones", [])
        if target not in phones:
            phones.append(target)
        try:
            await live_activity.update(self, key, f, dt_util.utcnow(), force=True)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Live Activity for %s failed", key)
        self._save()

    def travelers_of(self, f: dict) -> list[str]:
        """Travelers named in the event title prefix ("Anna: …", "Anna & Erik: …", "All: …"), plus those added
        with the set_current_flight action, minus those cleared. The calendar rewrites the title, so the two kinds
        are kept apart."""
        travelers = list(self.conf.get(CONF_TRAVELERS) or [])
        who = (f.get("vem") or "").casefold()
        chosen: list[str] = []
        if who:
            parts = {p.strip() for p in re.split(r"\s*(?:,|&|\+|/)\s*", who) if p.strip()}
            if parts & {self._t("all").casefold(), "all", "alla", "everyone"}:
                chosen = travelers
            else:
                chosen = [p for p in travelers if p.casefold() in parts]
        extra, cleared = f.get("extra") or [], set(f.get("rensade") or [])
        return [p for p in travelers if (p in chosen or p in extra) and p not in cleared]

    def _drivers_in(self, description: str) -> list[str]:
        """Travelers named on a "Picked up by: …" / "Dropped off by: …" line (any language) in the event."""
        labels = "|".join(re.escape(x) for x in driver_labels())
        m = re.search(rf"^\s*(?:{labels})\s*:\s*(.+)$", description, re.MULTILINE | re.IGNORECASE)
        if not m:
            return []
        parts = {p.strip().casefold() for p in re.split(r"\s*(?:,|&|\+|/)\s*", m.group(1)) if p.strip()}
        return [n for n in self.conf.get(CONF_TRAVELERS) or [] if n.casefold() in parts]

    def recipients(self, f: dict) -> list[str]:
        """Everyone who follows the flight: phones for all flights, the travelers' and the driver's phones."""
        out = list(self.conf.get(CONF_NOTIFY_ALL) or [])
        per = self.conf.get(CONF_TRAVELER_NOTIFY) or {}
        for name in [*self.travelers_of(f), *(f.get("skjuts") or [])]:
            out += per.get(name) or []
        return list(dict.fromkeys(x for x in out if isinstance(x, str) and "." in x))

    async def _log_and_notify(self, f: dict, lines: list[Line], now: dt.datetime, source: str | None = None) -> None:
        entry = {"tid": now.isoformat(), "text": [txt for _, txt in lines]}
        if source:
            entry["kalla"] = source
        f["notiser"] = (f.get("notiser") or [])[-20:] + [entry]
        wanted = set(self.conf.get(CONF_CATEGORIES) or [])
        texts = [txt for cat, txt in lines if cat in wanted]
        if texts:
            await self._notify(f, texts)

    async def _notify(self, f: dict, lines: list[str]) -> None:
        who = f"{f['vem']}: " if f.get("vem") else ""
        key = "title_dep" if f["typ"] == "departures" else "title_arr"
        place = f["till"] if f["typ"] == "departures" else f["fran"]
        title = "✈️ " + self._t(key, who=who, num=f["nummer"], place=place)
        fkey = self._key_of(f)
        page = f"/{PANEL_PATH}?f={fkey}" if fkey else f"/{PANEL_PATH}"
        for target in self.recipients(f):
            dom, svc = target.split(".", 1)
            data: dict[str, Any] = {
                "group": f"flight-{f['nummer']}", "tag": f"flight-{f['nummer']}-{f['datum']}",
                # Time sensitive: gets through focus modes (e.g. Driving) and can be read out by Siri in CarPlay.
                "push": {"interruption-level": "time-sensitive"},
                # A tap opens the flight on the Flights page (it has a Flightradar24 button).
                "url": page, "clickAction": page,
                **ANDROID_DATA,
            }
            if fkey and self._live_offer(f, target):
                data["actions"] = [self._live_button(fkey, target)]
            try:
                await self.hass.services.async_call(
                    dom, svc, {"title": title, "message": "\n".join(lines), "data": data}, blocking=False,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Notification to %s failed: %s", target, err)

    async def set_flight(self, traveler: str, number: str) -> dict:
        """Follow this flight for the traveler from now on, without a calendar event: Flightradar24 finds it by
        its number. Replaces the traveler's current flight. Returns what was set, or raises ValueError (text)."""
        number = number.strip().upper().replace(" ", "")
        if not FLIGHT_RE.match(number):
            raise ValueError(f"{number!r} is not a flight number like QR168")
        if not self._fr24_ok():
            raise ValueError("Flightradar24 is not set up")
        if not self.fr24_flight(number):
            await self._fr24_set(FR24_ADD, number)
            for _ in range(20):
                if self.fr24_flight(number):
                    break
                await asyncio.sleep(1)
        fl = self.fr24_flight(number)
        if not fl:
            raise ValueError(f"Flightradar24 does not know flight {number}")
        src, dst = fl.get("airport_origin_code_iata"), fl.get("airport_destination_code_iata")
        kind = "arrivals" if dst == self.home else "departures" if src == self.home else None
        if not kind:
            raise ValueError(f"{number} flies {src} → {dst}: only flights to or from {self.home} can be followed")
        side = "arrival" if kind == "arrivals" else "departure"
        when = _epoch(fl.get(f"time_scheduled_{side}"))
        if not when or abs(when - dt_util.utcnow()) > dt.timedelta(hours=36):
            raise ValueError(f"The next {number} is not within a day and a half")
        sched = dt_util.as_local(when)
        key = f"{number}_{sched:%Y-%m-%d}_{kind}"
        # Replace the traveler's current flight.
        from .current import current_flight  # noqa: PLC0415 (it imports from here)

        old = current_flight(self, traveler)
        if old and self._key_of(old) != key:
            await self.clear_flight(old, traveler)
        f = self.flights.setdefault(key, {"senast": None, "notiser": []})
        f.update(nummer=number, fran=src, till=dst, datum=f"{sched:%Y-%m-%d}", typ=kind,
                 planerad_lokal=sched.isoformat(), titel=f"{traveler}: {number}", kalender=None, andra_lokal=None)
        f.setdefault("skjuts", [])
        f.pop("borttagen", None)
        f["rensade"] = [x for x in f.get("rensade") or [] if x != traveler]
        f["fr24"] = "tracked"
        f.setdefault("vem", traveler)
        if traveler not in f.setdefault("extra", []):
            f["extra"].append(traveler)
        self._save()
        await self.poll()
        return {"flight": number, "type": "arrival" if kind == "arrivals" else "departure", "from": src, "to": dst,
                "scheduled": sched.isoformat()}

    async def clear_flight(self, f: dict, traveler: str) -> None:
        """Take a traveler off a flight. With nobody left, the flight is no longer watched. The record is kept,
        so the next calendar scan does not bring it back."""
        f["rensade"] = [*(f.get("rensade") or []), traveler]
        if not self.travelers_of(f):
            f["borttagen"] = True
            await self.fr24_sync(dt_util.now())
        self._save()

    async def set_drivers(self, key: str, names: list[str]) -> bool:
        """Change who picks up / drops off (the calendar may be create-only, so it is kept here and wins over the
        event). The new and the released drivers are told; if one of them has no phone here, the phones for all
        flights get it so someone can call them."""
        f = self.flights.get(key)
        if not f:
            return False
        travelers = list(self.conf.get(CONF_TRAVELERS) or [])
        names = [n for n in travelers if n in names and n not in self.travelers_of(f)]
        old = list(f.get("skjuts") or [])
        if names == old:
            return True
        f["skjuts_byte"] = f["skjuts"] = names
        now = dt_util.now()
        sched = dt_util.parse_datetime(f.get("planerad_lokal") or "")
        arr = f["typ"] == "arrivals"
        what = self._t("drv_arr" if arr else "drv_dep", who=f.get("vem") or "", num=f["nummer"],
                       place=f["fran"] if arr else f["till"], day=f"{sched:%d/%m}" if sched else "",
                       time=_hm(sched) if sched else "")
        new, off = [n for n in names if n not in old], [n for n in old if n not in names]
        texts: list[tuple[list[str], str]] = []
        if new:
            texts.append((new, "🚗 " + " & ".join(new) + ": " + what))
        if off:
            texts.append((off, self._t("drv_off", names=" & ".join(off), who=f.get("vem") or "", num=f["nummer"],
                                       new=" & ".join(names) or self._t("drv_nobody"))))
        f["notiser"] = (f.get("notiser") or [])[-20:] + [{"tid": now.isoformat(), "text": [t for _, t in texts],
                                                          "kalla": "driver"}]
        self._save()
        per = self.conf.get(CONF_TRAVELER_NOTIFY) or {}
        fkey = self._key_of(f)
        page = f"/{PANEL_PATH}?f={fkey}" if fkey else f"/{PANEL_PATH}"
        for who, text in texts:
            phones = sorted(self._phones_of(who))
            if any(not per.get(n) for n in who):
                phones += [p for p in self.conf.get(CONF_NOTIFY_ALL) or [] if p not in phones]
            for target in dict.fromkeys(p for p in phones if isinstance(p, str) and "." in p):
                dom, svc = target.split(".", 1)
                try:
                    await self.hass.services.async_call(dom, svc, {
                        "title": "🚗 " + self._t("drv_title"), "message": text,
                        "data": {"url": page, "clickAction": page, **ANDROID_DATA}}, blocking=False)
                except Exception as err:  # noqa: BLE001
                    _LOGGER.warning("Notification to %s failed: %s", target, err)
        return True

    async def attach_parking(self, who: list[str], place: str, address: str = "", start: str | None = None,
                             end: str | None = None, shuttle: int | None = None) -> list[dict] | str:
        """A car park booking (read from a confirmation) → the traveler's departure (on `start`, else the next one)
        and the flight home (on `end`, else the next one). Returns the flights, or an error text."""
        now = dt_util.now()

        def mine(f: dict) -> bool:
            return not who or bool(set(self.travelers_of(f)) & set(who))

        deps = sorted((f["planerad_lokal"], k) for k, f in self.flights.items()
                      if f["typ"] == "departures" and mine(f) and dt_util.parse_datetime(f["planerad_lokal"]) > now)
        if not deps:
            return self._t("park_no_flight")
        key = next((k for d, k in deps if start and d[:10] == start), deps[0][1])
        err = await self.set_parking(key, place, address, shuttle, end)
        if err:
            return err
        keys = [key] + ([self.flights[key]["parkering"]["koppling"]] if self.flights[key]["parkering"].get("koppling") else [])
        return [{"nummer": self.flights[k]["nummer"], "datum": self.flights[k]["datum"]} for k in keys]

    async def set_parking(self, key: str, place: str, address: str = "", shuttle: int | None = None,
                          end: str | None = None) -> str | None:
        """Drives and parks at `place` (empty = off). Also set on the same traveler's next flight home.
        Returns an error text, or None."""
        f = self.flights.get(key)
        if not f:
            return self._t("err_gone")
        place = place.strip()[:40]
        if not place:
            keys = [key]
            p = f.get("parkering")
            if p and p.get("koppling"):
                keys.append(p["koppling"])
            for k in keys:
                if k in self.flights:
                    self.flights[k].pop("parkering", None)
            self._save()
            return None
        xy = await parking.geocode(self, place, address)
        if not xy:
            return self._t("park_err", place=place)
        p = {"namn": place, "lat": xy[0], "lon": xy[1], "buss": int(shuttle or parking.SHUTTLE)}
        f["parkering"] = dict(p)
        f["skjuts_byte"] = f["skjuts"] = []  # drives themselves: nobody picks up / drops off
        if f["typ"] == "departures":
            sched = dt_util.parse_datetime(f["planerad_lokal"])
            home = sorted((v["planerad_lokal"], k) for k, v in self.flights.items()
                          if v["typ"] == "arrivals" and v.get("vem") == f.get("vem")
                          and sched < dt_util.parse_datetime(v["planerad_lokal"]) < sched + dt.timedelta(days=60))
            if home:
                k = next((k for d, k in home if end and d[:10] == end), home[0][1])
                self.flights[k]["parkering"] = dict(p)
                self.flights[k]["skjuts_byte"] = self.flights[k]["skjuts"] = []
                f["parkering"]["koppling"] = k
        self.last_parking = place
        self._save()
        return None

    def fr24_url(self, f: dict) -> str:
        """The flight on Flightradar24's map while it is tracked, otherwise the flight number's page."""
        fl = self.fr24_flight(f["nummer"])
        if fl and fl.get("id") and fl.get("callsign"):
            return f"https://www.flightradar24.com/{fl['callsign']}/{fl['id']}"
        return f"https://www.flightradar24.com/data/flights/{f['nummer'].lower()}"

    def upcoming(self) -> list[dict]:
        now = dt_util.now()
        out = []
        for key, f in self.flights.items():
            sched = dt_util.parse_datetime(f.get("planerad_lokal") or "")
            if sched and sched > now - WATCH_AFTER and not f.get("borttagen"):
                out.append({**f, "key": key})
        return sorted(out, key=lambda f: f["planerad_lokal"])


async def lookup_airport(hass: HomeAssistant, iata: str, name: str) -> tuple[float, float] | None:
    """Find the airport's position once via OpenStreetMap (can be set by hand in the options)."""
    sess = async_get_clientsession(hass)
    for q in dict.fromkeys([f"{name} airport", f"{iata} airport", name]):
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


__all__ = ["FR24_EVENTS", "Watcher", "lookup_airport"]
