"""Live Activity: one live notification per flight that updates in place on the phones.

On iPhone it shows on the Lock Screen and in the Dynamic Island (and in CarPlay from iOS 26); Android shows it as an
updating progress notification. It needs the Home Assistant app's Live Activities to be turned on in the phone.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import Any

from homeassistant.util import dt as dt_util

from .const import ANDROID_DATA, CONF_LIVE_ACTIVITY, PANEL_PATH
from .i18n import t
from .sources import _hm

_LOGGER = logging.getLogger(__name__)

# Start this long before the time at home. Departures start later: the flight itself follows, and Apple ends a
# Live Activity after 8 hours.
LIVE_BEFORE = {"arrivals": dt.timedelta(hours=3), "departures": dt.timedelta(hours=2)}
LIVE_RENEW = dt.timedelta(hours=7, minutes=30)  # replace it with a new one before Apple's 8 hours run out
ROUTINE_GAP = dt.timedelta(minutes=10)  # progress-only updates at most this often (iOS throttles)
DELAY_SHOWN_MIN = 5  # show "(+12 min)" from this many minutes off the timetable


def _p(v: Any) -> dt.datetime | None:
    return dt_util.parse_datetime(v) if isinstance(v, str) and v else None


def tag_of(f: dict) -> str:
    gen = (f.get("live_activity") or {}).get("gen") or 0
    return f"flight_{f['nummer']}_{f['datum'].replace('-', '')}" + (f"_{gen}" if gen else "")


def _off(est: dt.datetime | None, sched: dt.datetime | None) -> str:
    if not est or not sched:
        return ""
    diff = round((est - sched).total_seconds() / 60)
    if abs(diff) < DELAY_SHOWN_MIN:
        return ""
    return f" ({'+' if diff > 0 else '−'}{abs(diff)} min)"


def _finished(f: dict, d: dict, now: dt.datetime) -> bool:
    times, live, home = d["tider"], d.get("live") or {}, d["hemma"]
    if (f.get("senast") or {}).get("status_kod") == "CAN":
        anchor = _p(times["beraknad"]) or _p(times["planerad"])
        return bool(anchor and now > anchor + dt.timedelta(hours=1))
    if f["typ"] == "arrivals":
        first_bag, landed = _p(home.get("forsta_vaskan")), _p(times["faktisk"])
        return bool((first_bag and now - first_bag > dt.timedelta(minutes=20))
                    or (landed and now - landed > dt.timedelta(minutes=75)))
    # Departures: follow the flight until it has landed at the other end.
    landed_there = _p(live.get("landade"))
    if landed_there:
        return now - landed_there > dt.timedelta(minutes=30)
    took_off = _p(times["faktisk"]) or _p(live.get("avgick"))
    return bool(took_off and not live and now - took_off > dt.timedelta(hours=1))


def content(w, f: dict, d: dict, now: dt.datetime) -> dict:
    """Title, text and the live parts for one flight, in the user's language."""
    lang = w.lang
    times, live, home = d["tider"], d.get("live") or {}, d["hemma"]
    sched, est, actual = _p(times["planerad"]), _p(times["beraknad"]), _p(times["faktisk"])
    who = f"{f['vem']}: " if f.get("vem") else ""
    other = (d.get("andra") or {}).get("namn") or (f["fran"] if f["typ"] == "arrivals" else f["till"])
    parts: list[str] = []
    progress = when = None
    if f["typ"] == "arrivals":
        title = "✈️ " + t(lang, "title_arr", who=who, num=f["nummer"], place=other)
        icon = "mdi:airplane-landing"
        if actual:
            parts.append(t(lang, "live_landed", t=_hm(actual)))
            crit = _hm(actual)
        else:
            land = est or sched
            parts.append(t(lang, "live_lands", t=_hm(land)) + _off(land, sched))
            crit = _hm(land)
            progress = live.get("framsteg")
            when = land if land and land > now else None
        if home.get("gate"):
            parts.append(t(lang, "gate_short", x=home["gate"]))
        if home.get("bagageband"):
            parts.append(t(lang, "belt_short", x=home["bagageband"]))
            if home.get("forsta_vaskan"):
                parts.append(t(lang, "status_bags_on_belt"))
        elif home.get("terminal"):
            parts.append(str(home["terminal"]))
    else:
        title = "✈️ " + t(lang, "title_dep", who=who, num=f["nummer"], place=other)
        icon = "mdi:airplane-takeoff"
        took_off = actual or _p(live.get("avgick"))
        landed_there = _p(live.get("landade"))
        eta_there = _p(live.get("beraknad_landning"))
        if landed_there:
            parts.append(t(lang, "live_landed", t=_hm(landed_there)))
            crit = _hm(landed_there)
        elif took_off:
            parts.append(t(lang, "live_took_off", t=_hm(took_off)))
            if eta_there:
                parts.append(t(lang, "live_lands", t=_hm(eta_there)))
                when = eta_there if eta_there > now else None
            crit = _hm(eta_there or took_off)
            progress = live.get("framsteg")
        else:
            dep = est or sched
            parts.append(t(lang, "live_dep", t=_hm(dep)) + _off(dep, sched))
            crit = _hm(dep)
            when = dep if dep and dep > now else None
            if home.get("gate"):
                parts.append(t(lang, "gate_short", x=home["gate"]))
            if home.get("gate_status"):
                parts.append(str(home["gate_status"]))
            elif home.get("terminal"):
                parts.append(str(home["terminal"]))
    if d.get("status") and not actual and not (f["typ"] == "departures" and live.get("avgick")):
        parts.insert(0, str(d["status"]))
    return {"title": title, "message": " · ".join(parts), "critical_text": crit, "icon": icon,
            "progress": progress, "when": when}


async def update(w, key: str, f: dict, now: dt.datetime, force: bool = False) -> None:
    """Start, update or end the flight's Live Activity. Called from every poll and on Flightradar24 events."""
    st = f.setdefault("live_activity", {})
    if st.get("ended"):
        return
    # Phones that pressed "Show in the car" get it even when the option is off, and before the usual start.
    asked = [x for x in st.get("phones") or [] if x in w.recipients(f)]
    if not w.conf.get(CONF_LIVE_ACTIVITY) and not asked:
        if st.get("started"):  # the option was turned off while it ran
            targets = [x for x in w.recipients(f) if x.startswith("notify.mobile_app_")]
            await _send(w, targets, {"message": "clear_notification", "data": {"tag": tag_of(f)}})
            st["ended"] = True
        return
    if w.conf.get(CONF_LIVE_ACTIVITY):
        targets = [x for x in w.recipients(f) if x.startswith("notify.mobile_app_")]
    else:
        targets = asked
    if not targets:
        return
    from .panel import _details  # noqa: PLC0415 (the panel imports the watcher)

    d = _details(w.hass, key)
    if not d:
        return
    started = _p(st.get("started"))
    if started and now - started > LIVE_RENEW and not _finished(f, d, now):
        await _send(w, targets, {"message": "clear_notification", "data": {"tag": tag_of(f)}})
        st.update(gen=(st.get("gen") or 0) + 1, started=None, sig=None, renew=True)
        started = None
    if not started and not st.get("renew"):
        times = d["tider"]
        anchor = _p(times["beraknad"]) or _p(times["planerad"]) or _p(f.get("planerad_lokal"))
        too_early = not anchor or (now < anchor - LIVE_BEFORE[f["typ"]] and not asked)
        if too_early or (anchor and now > anchor + dt.timedelta(hours=2)) or _finished(f, d, now):
            return  # too early, or nothing left worth following
    tag = tag_of(f)
    if started and _finished(f, d, now):
        await _send(w, targets, {"message": "clear_notification", "data": {"tag": tag}})
        st["ended"] = True
        return
    c = content(w, f, d, now)
    sig = f"{c['title']}|{c['message']}|{c['critical_text']}"
    last = _p(st.get("sent"))
    progress_moved = c["progress"] is not None and c["progress"] != st.get("progress")
    if not (force or not started or sig != st.get("sig") or (progress_moved and last and now - last >= ROUTINE_GAP)):
        return
    data: dict[str, Any] = {
        "tag": tag, "live_update": True, "critical_text": c["critical_text"],
        "notification_icon": c["icon"], "url": f"/{PANEL_PATH}?f={key}",
        # Android: updates replace the notification without a new sound, and it shows in Android Auto.
        "alert_once": True, **ANDROID_DATA,
    }
    if c["progress"] is not None:
        data.update(progress=int(c["progress"]), progress_max=100)
    if c["when"]:
        data.update(when=int(c["when"].timestamp()), chronometer=True)
    if started:
        data["silent"] = sig == st.get("sig")  # progress-only updates are low priority
    await _send(w, targets, {"title": c["title"], "message": c["message"], "data": data})
    st.update(started=(started or now).isoformat(), sent=now.isoformat(), sig=sig, progress=c["progress"], renew=False)


async def _send(w, targets: list[str], payload: dict) -> None:
    for target in targets:
        dom, svc = target.split(".", 1)
        try:
            await w.hass.services.async_call(dom, svc, payload, blocking=False)
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Live Activity to %s failed: %s", target, err)
