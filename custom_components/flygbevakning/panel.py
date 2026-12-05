"""The Flights page: add flights (image, PDF, text or by hand), choose who travels and see watched flights."""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import re
import secrets
from pathlib import Path

from aiohttp import web

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .booking import (
    norm_date,
    ai_task_entity, clean_leg, create_event, flight_event, match_travelers, parse_json, prefix, prompt,
)
from .const import (
    CONF_AIRPORT, CONF_AIRPORT_NAME, CONF_CALENDARS, CONF_HOURS_BEFORE, CONF_SAVE_CALENDAR, CONF_TRAVELERS, DOMAIN,
    FR24_BEFORE, MAX_BYTES, PANEL_PATH, REMOTE, STATIC_URL, STATUS_KEY, WATCH_BEFORE,
)
from .i18n import lang_of, panel_texts, status, t
from .lookup import find_number

_LOGGER = logging.getLogger(__name__)
VERSION = "2.5.1"
FILE_RE = re.compile(r"^\d{8}-\d{6}_[0-9a-f]{8}\.[a-z0-9]{2,5}$")
STATUS_CODE = {"SCH": "status_scheduled", "AIR": "status_in_air", "LAN": "status_landed", "ACT": "status_departed"}


def _watcher(hass: HomeAssistant):
    w = hass.data.get(DOMAIN, {}).get("watcher")
    if w is None:
        raise web.HTTPServiceUnavailable
    return w


def _check_admin(request: web.Request) -> None:
    if not request["hass_user"].is_admin:
        raise web.HTTPForbidden


def _save_calendar(conf: dict) -> str | None:
    return conf.get(CONF_SAVE_CALENDAR) or ((conf.get(CONF_CALENDARS) or [None])[0])


def _booking_dir(hass: HomeAssistant) -> Path:
    return Path(hass.config.path(".storage", "flygbevakning_bookings"))


class ListView(HomeAssistantView):
    url = "/api/flygbevakning/list"
    name = "api:flygbevakning:list"

    async def get(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        _check_admin(request)
        w = _watcher(hass)
        lang = lang_of(hass)
        out = []
        for f in w.upcoming():
            s = f.get("senast") or {}
            out.append({
                "key": f["key"], "nummer": f["nummer"], "typ": f["typ"], "fran": f["fran"], "till": f["till"],
                "planerad": f["planerad_lokal"], "vem": f.get("vem") or "", "skjuts": f.get("skjuts") or [],
                "titel": f.get("titel") or "",
                "status": s.get("status"), "beraknad": s.get("beraknad"), "faktisk": s.get("faktisk"),
                "terminal": s.get("terminal"), "gate": s.get("gate"), "bagageband": s.get("bagageband"),
                "uppdaterad": f.get("uppdaterad"),
            })
        conf = w.conf
        return self.json({
            "flyg": out, "familj": list(conf.get(CONF_TRAVELERS) or []), "kalender": _save_calendar(conf),
            "flygplats": conf[CONF_AIRPORT], "flygplats_namn": conf.get(CONF_AIRPORT_NAME) or conf[CONF_AIRPORT],
            "timmar": conf.get(CONF_HOURS_BEFORE, 2), "ai": bool(ai_task_entity(hass, conf)),
            "lang": lang,
            "texter": {**panel_texts(lang), "panel_title_ui": t(lang, "panel_title"), "err_who": t(lang, "err_who")},
            "titel_avg": t(lang, "ev_dep_title", airport="{airport}", num="{num}", dest="{dest}"),
            "titel_ank": t(lang, "ev_arr_title", airport="{airport}", num="{num}", origin="{origin}"),
        })


def _details(hass: HomeAssistant, key: str) -> dict | None:
    """Everything the watcher knows about a flight, in the same order as the notifications."""
    w = _watcher(hass)
    lang = lang_of(hass)
    f = w.flights.get(key)
    if not f:
        return None
    now = dt_util.now()
    s = f.get("senast") or {}
    sent = f.get("meddelat") or {}
    bag = f.get("bagage") or {}
    sched = dt_util.parse_datetime(f["planerad_lokal"])
    arr = f["typ"] == "arrivals"

    live = None
    fl = w.fr24_flight(f["nummer"])
    if fl:
        def ts(k):
            v = fl.get(k)
            try:
                return dt_util.utc_from_timestamp(float(v)).isoformat() if v else None
            except (TypeError, ValueError):
                return None
        dep, eta = ts("time_real_departure"), ts("time_estimated_arrival")
        progress = None
        if dep and eta and not fl.get("time_real_arrival"):
            a, e = dt_util.parse_datetime(dep), dt_util.parse_datetime(eta)
            if e > a:
                progress = max(0, min(100, round((now - a) / (e - a) * 100)))
        live = {
            "fran": fl.get("airport_origin_city") or f["fran"], "till": fl.get("airport_destination_city") or f["till"],
            "planerad_avgang": ts("time_scheduled_departure"), "avgick": dep,
            "planerad_landning": ts("time_scheduled_arrival"), "beraknad_landning": eta, "landade": ts("time_real_arrival"),
            "hojd_m": round(fl["altitude"] * 0.3048) if isinstance(fl.get("altitude"), (int, float)) and fl["altitude"] else None,
            "fart_kmh": round(fl["ground_speed"] * 1.852) if isinstance(fl.get("ground_speed"), (int, float)) and fl["ground_speed"] else None,
            "flygplan": fl.get("aircraft_model") or fl.get("aircraft_code"), "framsteg": progress,
            "lat": fl.get("latitude"), "lon": fl.get("longitude"),
        }

    apt = f["fran"] if arr else f["till"]
    other = f.get("fjarr") or {}
    dest = f.get("destination") or {}
    andra = {
        "namn": REMOTE.get(apt, {}).get("namn") or (live or {}).get("fran" if arr else "till") or apt,
        "disk": other.get("disk"), "gate": other.get("gate") or dest.get("gate"),
        "bagageband": other.get("bagage") or dest.get("bagage"),
        "status": status(lang, other.get("status"), STATUS_KEY),
    }
    starts = None
    if not f.get("senast"):
        begin = min(sched - WATCH_BEFORE, sched - FR24_BEFORE[f["typ"]])
        starts = (sched - FR24_BEFORE[f["typ"]]).isoformat() if begin > now else None
    code = STATUS_CODE.get(s.get("status_kod") or "")
    bk = hass.data[DOMAIN].get("bookings", {}).get(key) or {}
    return {
        "key": key, "nummer": f["nummer"], "vem": f.get("vem") or "", "skjuts": f.get("skjuts") or [], "typ": f["typ"],
        "parkering": {k: v for k, v in (f.get("parkering") or {}).items() if k in ("namn", "eta", "hemma")} or None,
        "senaste_parkering": w.last_parking or next((v["parkering"]["namn"] for v in w.flights.values() if v.get("parkering")), ""),
        "fran": f["fran"], "till": f["till"], "planerad_lokal": f["planerad_lokal"],
        "status": s.get("status") or (t(lang, code) if code else None),
        "tider": {"planerad": s.get("planerad") or sched.isoformat(), "beraknad": s.get("beraknad"), "faktisk": s.get("faktisk")},
        "hemma": {
            "terminal": s.get("terminal"), "gate": sent.get("gate") or bag.get("gate") or s.get("gate"),
            "gate_status": sent.get("gate_status") or bag.get("gate_status") or s.get("gate_status"),
            "bagageband": sent.get("bagageband") or bag.get("band") or s.get("bagageband"),
            "forsta_vaskan": sent.get("forsta_vaskan") or bag.get("forsta") or s.get("forsta_vaskan"),
            "beraknad_forsta": bag.get("beraknad_forsta"), "sista_vaskan": bag.get("sista"),
        },
        "andra": andra, "live": live,
        "handelser": list(reversed(f.get("notiser") or [])),
        "uppdaterad": f.get("uppdaterad"), "bevakning_startar": starts,
        "flygplats_namn": w.home_name, "fr24_url": w.fr24_url(f),
        "bokning": {"fil": bool(bk.get("fil")), "typ": bk.get("typ"), "kalla": bk.get("kalla")} if bk else None,
    }


class FlightView(HomeAssistantView):
    url = "/api/flygbevakning/flight/{key}"
    name = "api:flygbevakning:flight"

    async def get(self, request: web.Request, key: str) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        _check_admin(request)
        d = _details(hass, key)
        if d is None:
            return self.json_message(t(lang_of(hass), "err_gone"), 404)
        return self.json(d)


class DriverView(HomeAssistantView):
    """Change who picks up / drops off: {"key", "skjuts": [names]}."""

    url = "/api/flygbevakning/driver"
    name = "api:flygbevakning:driver"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        _check_admin(request)
        body = await request.json()
        names = [str(n) for n in body.get("skjuts") or [] if isinstance(n, str)]
        if not await _watcher(hass).set_drivers(str(body.get("key") or ""), names):
            return self.json_message(t(lang_of(hass), "err_gone"), 404)
        return self.json(_details(hass, str(body["key"])))


class ParkingView(HomeAssistantView):
    """Drives and parks: {"key", "plats": "P1"} – empty plats turns it off."""

    url = "/api/flygbevakning/parking"
    name = "api:flygbevakning:parking"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        _check_admin(request)
        body = await request.json()
        key = str(body.get("key") or "")
        err = await _watcher(hass).set_parking(key, str(body.get("plats") or ""))
        if err:
            return self.json_message(err, 400)
        return self.json(_details(hass, key))


class BookingFileView(HomeAssistantView):
    """The booking image/PDF for a flight (logged-in admins only)."""

    url = "/api/flygbevakning/booking/{key}"
    name = "api:flygbevakning:booking"

    async def get(self, request: web.Request, key: str) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        _check_admin(request)
        bk = hass.data[DOMAIN].get("bookings", {}).get(key) or {}
        name = bk.get("fil") or ""
        if not FILE_RE.match(name):
            raise web.HTTPNotFound
        path = _booking_dir(hass) / name
        if not await hass.async_add_executor_job(path.is_file):
            raise web.HTTPNotFound
        return web.FileResponse(path, headers={"Content-Type": bk.get("typ") or "application/octet-stream",
                                               "Cache-Control": "private, max-age=3600"})


class ParseView(HomeAssistantView):
    """Image/PDF (multipart "file") or free text (multipart "text") → flight legs via the AI task."""

    url = "/api/flygbevakning/parse"
    name = "api:flygbevakning:parse"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        _check_admin(request)
        w = _watcher(hass)
        lang = lang_of(hass)
        entity = ai_task_entity(hass, w.conf)
        if not entity:
            return self.json_message(t(lang, "err_no_ai"), 400)
        reader = await request.multipart()
        text, attachment, name, chosen = "", None, None, []
        while True:
            field = await reader.next()
            if field is None:
                break
            if field.name == "text":
                text = (await field.text())[:4000]
            elif field.name == "fil":  # answering a question about a booking already uploaded: read it again
                prev = (await field.text()).strip()
                path = _booking_dir(hass) / prev
                if re.fullmatch(r"\d{8}-\d{6}_[0-9a-f]{8}\.[a-z0-9]{2,5}", prev) and await hass.async_add_executor_job(path.is_file):
                    name = prev
                    attachment = {"media_content_type": mimetypes.guess_type(prev)[0] or "image/png", "path": path}
            elif field.name == "vem":
                chosen = [x for x in (await field.text()).split(",") if x]
            elif field.name == "file":
                mime = (field.headers.get("Content-Type") or "").lower()
                if not mime or mime == "application/octet-stream":
                    mime = mimetypes.guess_type(field.filename or "")[0] or ""
                if not (mime.startswith("image/") or mime == "application/pdf"):
                    return self.json_message(t(lang, "err_type"), 400)
                data = await field.read(decode=False)
                if len(data) > MAX_BYTES:
                    return self.json_message(t(lang, "err_size"), 400)
                ext = (mimetypes.guess_extension(mime) or Path(field.filename or "").suffix or ".bin").lower()
                ext = ext if re.fullmatch(r"\.[a-z0-9]{2,5}", ext) else ".bin"
                name = f"{dt_util.now().strftime('%Y%m%d-%H%M%S')}_{secrets.token_hex(4)}{ext}"
                folder = _booking_dir(hass)

                def _write() -> None:
                    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                    (folder / name).write_bytes(data)

                await hass.async_add_executor_job(_write)
                attachment = {"media_content_type": mime, "path": folder / name}
        if not text.strip() and not attachment:
            return self.json_message(t(lang, "err_empty"), 400)

        instructions = prompt(lang) + (f"\n\nText from the user:\n{text}" if text.strip() else "")
        data = {"task_name": "Read flight booking", "entity_id": entity, "instructions": instructions}
        resp = await self._ask(hass, data, attachment, lang)
        if isinstance(resp, web.Response):
            return resp
        answer = (resp or {}).get("data")
        if not isinstance(answer, str):
            answer = json.dumps(answer, ensure_ascii=False)
        try:
            parsed = parse_json(answer)
        except (ValueError, json.JSONDecodeError):
            return self.json({"ben": [], "file": name, "note": t(lang, "err_format")})
        travelers = list(w.conf.get(CONF_TRAVELERS) or [])
        travelers = list(w.conf.get(CONF_TRAVELERS) or [])
        park = parsed.get("parking")
        if isinstance(park, dict) and park.get("name") and not parsed.get("flights"):
            who = [n for n in travelers if n in chosen] or match_travelers(park.get("who") or [], travelers, lang)
            try:
                shuttle = int(park.get("shuttle_minutes") or 0) or None
            except (TypeError, ValueError):
                shuttle = None
            if not who:
                return self.json({"ben": [], "file": name, "fraga": t(lang, "q_park_who", place=str(park["name"]).strip())})
            res = await w.attach_parking(who, str(park["name"]).strip()[:40], str(park.get("address") or "")[:120],
                                         norm_date(park.get("from_date")), norm_date(park.get("to_date")), shuttle)
            if isinstance(res, str):
                return self.json({"ben": [], "file": name, "note": res})
            flights = ", ".join(f"{x['nummer']} {x['datum'][8:10]}/{x['datum'][5:7]}" for x in res)
            return self.json({"ben": [], "file": name,
                              "parkering": t(lang, "park_linked", place=str(park["name"]).strip(), flights=flights)})
        legs, notes = [], [parsed.get("note") or ""]
        questions = [str(parsed.get("question") or "").strip()[:300]]
        for b in parsed.get("flights") or []:
            if isinstance(b, dict) and (r := clean_leg(b)):
                r["who"] = match_travelers(r["who"], travelers, lang)
                if not r["number"]:
                    route = f"{r['from']}→{r['to']} {r['dep_date']} {r['dep_time']}"
                    if num := await find_number(hass, r, r["airline"]):
                        r["number"] = num
                        notes.append(t(lang, "num_from_fr24", num=num, route=route))
                    else:
                        questions.append(t(lang, "q_number", route=route))
                r.pop("airline", None)
                legs.append(r)
        return self.json({"ben": legs, "file": name, "note": " ".join(n for n in notes if n),
                          "fraga": " ".join(q for q in questions if q)})

    async def _ask(self, hass: HomeAssistant, data: dict, attachment: dict | None, lang: str):
        """Call ai_task.generate_data, retrying when the AI service is overloaded."""
        copy = None
        try:
            if attachment:
                att, copy = await _attachment(hass, attachment)
                data = {**data, "attachments": [att]}
            for wait in (4, 10, 20, None):
                try:
                    return await hass.services.async_call("ai_task", "generate_data", data, blocking=True, return_response=True)
                except Exception as err:  # noqa: BLE001
                    busy = re.search(r"\b(503|429|500)\b|UNAVAILABLE|high demand|overloaded|RESOURCE_EXHAUSTED", str(err), re.I)
                    if busy and wait is not None:
                        await asyncio.sleep(wait)
                        continue
                    if busy:
                        return self.json_message(t(lang, "err_busy"), 503)
                    return self.json_message(t(lang, "err_ai", err=err), 502)
            return None
        except ValueError as err:
            return self.json_message(t(lang, "err_ai", err=err), 502)
        finally:
            if copy is not None:
                await hass.async_add_executor_job(lambda: copy.unlink(missing_ok=True))


async def _attachment(hass: HomeAssistant, att: dict) -> tuple[dict, Path]:
    """AI task attachments must come from a media source: put a temporary copy of the booking in a media folder
    (removed again right after the AI has read it). The kept copy stays in the private booking folder."""
    for key, base in (hass.config.media_dirs or {}).items():
        target = Path(base) / "flygbevakning_tmp"
        dst = target / att["path"].name

        def _copy() -> None:
            target.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(att["path"].read_bytes())

        try:
            await hass.async_add_executor_job(_copy)
        except OSError:
            continue
        return ({"media_content_id": f"media-source://media_source/{key}/flygbevakning_tmp/{dst.name}",
                 "media_content_type": att["media_content_type"]}, dst)
    raise ValueError("no media folder is available for the AI attachment")


class SaveView(HomeAssistantView):
    url = "/api/flygbevakning/save"
    name = "api:flygbevakning:save"

    async def post(self, request: web.Request) -> web.Response:
        hass: HomeAssistant = request.app["hass"]
        _check_admin(request)
        w = _watcher(hass)
        lang = lang_of(hass)
        body = await request.json()
        travelers = list(w.conf.get(CONF_TRAVELERS) or [])
        who = [n for n in travelers if n in (body.get("vem") or [])]
        drivers = [n for n in travelers if n in (body.get("skjuts") or []) and n not in who]
        if travelers and not who:
            return self.json_message(t(lang, "err_who"), 400)
        cal = _save_calendar(w.conf)
        if not cal or not hass.states.get(cal):
            return self.json_message(t(lang, "err_calendar"), 400)
        legs = []
        for raw in body.get("ben") or []:
            if isinstance(raw, dict) and (r := clean_leg(raw)):
                legs.append((r, str(raw.get("_file") or ""), str(raw.get("_text") or "")[:600]))
        if not legs:
            return self.json_message(t(lang, "err_invalid"), 400)
        user = request.get("hass_user")
        by = t(lang, "by", name=user.name) if user and user.name else ""
        try:
            base = get_url(hass, prefer_external=True, allow_cloud=False)
        except NoURLAvailableError:
            base = ""
        bookings = hass.data[DOMAIN].setdefault("bookings", {})
        results = []
        for leg, fil, src_text in legs:
            row = {"nummer": leg["number"], "fran": leg["from"], "till": leg["to"]}
            ev = flight_event(w.conf, lang, leg)
            if w.home not in (leg["from"], leg["to"]):
                results.append({**row, "ok": False, "fel": t(lang, "err_not_home", airport=w.home_name)})
                continue
            if not ev:
                results.append({**row, "ok": False, "fel": t(lang, "err_no_time")})
                continue
            if ev["key"] in w.flights:
                results.append({**row, "ok": False, "fel": t(lang, "err_exists")})
                continue
            ev["summary"] = prefix(who, travelers, lang) + ev["summary"]
            if src_text.strip():
                source = t(lang, "src_text", by=by, text=src_text.strip())
            elif FILE_RE.match(fil):
                source = t(lang, "src_upload", by=by)
            else:
                source = t(lang, "src_manual", by=by)
            if drivers:
                kind = "ev_driver_arr" if leg["to"] == w.home else "ev_driver_dep"
                ev["description"] += "\n" + t(lang, kind, names=", ".join(drivers))
            ev["description"] += "\n" + source
            if FILE_RE.match(fil) and base:
                ev["description"] += "\n" + t(lang, "ev_details", url=f"{base}/{PANEL_PATH}?f={ev['key']}")
            try:
                await create_event(hass, cal, ev)
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Could not save flight %s: %s", leg["number"], err)
                results.append({**row, "ok": False, "fel": str(err)})
                continue
            bookings[ev["key"]] = {"fil": fil if FILE_RE.match(fil) else None,
                                   "typ": mimetypes.guess_type(fil)[0] if FILE_RE.match(fil) else None,
                                   "kalla": source, "tid": dt_util.now().isoformat()}
            results.append({**row, "ok": True, "titel": ev["summary"]})
        hass.data[DOMAIN]["bookings_store"].async_delay_save(lambda: hass.data[DOMAIN]["bookings"], 2)
        if any(r["ok"] for r in results):
            await asyncio.sleep(2)
            await w.scan_calendars()
            hass.async_create_task(w.poll())
        return self.json({"resultat": results})


async def async_setup_panel(hass: HomeAssistant) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if not data.get("views"):
        store = Store(hass, 1, f"{DOMAIN}.bookings")
        data["bookings_store"] = store
        data["bookings"] = (await store.async_load()) or {}
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(Path(__file__).parent / "www"), False)]
        )
        for view in (ListView(), FlightView(), DriverView(), ParkingView(), BookingFileView(), ParseView(), SaveView()):
            hass.http.register_view(view)
        data["views"] = True
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_PATH,
        webcomponent_name="flygbevakning-panel",
        sidebar_title=t(lang_of(hass), "panel_title"),
        sidebar_icon="mdi:airplane",
        module_url=f"{STATIC_URL}/panel.js?v={VERSION}",
        require_admin=True,
        config={},
    )


def async_remove_panel(hass: HomeAssistant) -> None:
    frontend.async_remove_panel(hass, PANEL_PATH)
