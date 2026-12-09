# ✈️ Flight Watch (Flygbevakning)

A Home Assistant integration that follows the flights in your calendars and tells the right phones what is happening:
delays, take-off, landing, gate, baggage belt and **when it is time to leave for the airport**, both when someone is
flying and when someone has to be picked up.

The UI and every notification follow Home Assistant's language: English, Svenska, Norsk, Dansk, Suomi, Deutsch,
Français, Español, Italiano, Nederlands, Polski and Português. Other languages fall back to English.

## What it does

- **Finds flights in your calendars.** An event with a line such as
  `Flight: QR168 ARN→DOH 2026-11-12 14:55` is watched. The time is local time at your home airport. The
  **Flights** page in the sidebar adds these events for you.
- **Watches them.** From 24 hours before the flight, and every 5 minutes in the last 6 hours, it reports:
  - a new estimated time (±10 min), and when the flight is back on time;
  - status: boarding, gate closed, took off, landed, at the gate;
  - gate and check-in desk at both airports;
  - baggage belt, first bag out and all bags out;
  - an "about one hour to landing" reminder.
- **Time to leave 🚗.** It uses the driving time from your home zone to the airport in current traffic, from Waze
  Travel Time:
  - *departures and drop-offs:* a notification in time to be at the airport the chosen number of hours before
    departure;
  - *pick-ups:* a notification based on the **live landing estimate**. If the flight is delayed, a new notification is
    sent. It goes to the people picking up, not to the traveler.
- **Flights page.** Upload a screenshot or PDF of the booking, paste text such as *"QR167 from Doha 3 December"*, or
  fill in the flight by hand. Choose who is travelling, then save. Each flight shows:
  - live data: progress, altitude and speed;
  - the event log;
  - the booking it came from. The booking is stored privately and only admins can see it.
- **Sensor:** `sensor.flygbevakning_nasta_flyg` holds the next flight, with its details as attributes.
- **Action `flygbevakning.set_current_flight`** (fields `traveler` and `flight`, for example `QR168`) follows a
  flight by its number from now on, with no calendar event. It needs Flightradar24 and a flight to or from your home
  airport within a day and a half, and replaces the traveler's current flight. A calendar event for the same flight does not remove them.
- **Action `flygbevakning.clear_current_flight`** (field `traveler`) stops following that person's current flight,
  for example after a cancellation. Others on the same flight keep it.
- **One device per traveler** holds their flight sensors and device tracker.
- **Current flight:** per traveler, from a day before the flight until 45 minutes after landing: the flight number,
  and separate sensors for status, origin, destination, departure, arrival, delay, progress, terminal, gate and
  baggage belt. Origin and destination carry the airport name, city, country, position and time zone as
  attributes (from Flightradar24).
- **Device trackers:** one per traveler (needs Flightradar24). It follows the plane from leaving the gate until
  arrival and has no position otherwise. Add it to the person in **Settings → People** to see them on the map.
- **Live Activity (optional, off by default).** One live notification per flight that updates in place:
  - It shows status, the time with any delay, gate, baggage belt, progress in the air and a countdown.
  - On iPhone it appears on the Lock Screen and in the Dynamic Island, and in CarPlay from iOS 26. On Android it is
    an updating notification with a progress bar (a Live Update with a status-bar chip on Android 16), and it
    shows in Android Auto.
  - It starts 3 hours before a landing, or 2 hours before a departure. For departures it follows the flight until
    it lands at the other end.
  - It closes after the bags have arrived. The flight log also keeps up with smaller changes, which are logged
    without a notification.
  - It goes to the phones that get the flight's notifications. Turn on **Live Activities** in the Home Assistant
    app on each phone (it is a Labs feature and needs Home Assistant 2026.7 or later).
- **Buttons on the notifications.**
  - **✈️ Show in the car** starts the flight's Live Activity on that phone right away, even if the option above is
    off. With CarPlay (iOS 26) or Android Auto connected, it shows in the car.
  - **🚗 Navigate there** on the time-to-leave notification opens the route to the airport in Apple Maps, Google
    Maps or Waze (you choose under Configure). With CarPlay or Android Auto connected, the route shows in the car.
  - All flight notifications are sent as time sensitive on iPhone and high priority on Android, and they show in
    Android Auto, so they get through while driving.

## Who gets notified

You choose this in the settings, and both options can be combined:

- **Phones that get every flight:** for example both parents.
- **Phones per traveler:** for example Anna's phone for Anna's flights.
  - A flight belongs to a traveler through the name before the colon in the event title, for example `Anna: …`,
    `Anna & Erik: …` or `All: …`. The Flights page writes this name for you.
  - Pick-up reminders go to everyone chosen *except* the phones of the people on the plane.
- **Who picks up or drops off (optional).** On the Flights page, tap a name once for *travelling* ✈️ and twice for
  *picks up / drops off* 🚗. The event gets a line such as `Picked up by: Grandma`, which you can also write
  yourself. That person follows the flight's notifications, and the "time to leave" reminder for a pick-up goes only to
  them. If they have no phone in Home Assistant, it goes to the phones for every flight, with their name, so someone
  can call them. The driving time is still counted from your home zone.

## Data sources (all free, no API keys)

| Source | Gives | Needs |
|---|---|---|
| [Flightradar24 integration](https://github.com/AlexandrErohin/home-assistant-flightradar24) (HACS) | Live times, take-off, landing, gate events | Optional, but recommended |
| Swedavia's open board | Gate, gate status, baggage belt and bags at Swedish airports (ARN, GOT, BMA, MMX, LLA, UME, OSD, VBY, KRN, RNB) | Nothing |
| The other airport's open board | Check-in desk, gate, belt and status for Doha, Dubai, Keflavík, Gatwick, Luton, Frankfurt, Sabiha Gökçen, Avinor (Norway) and Aena (Spain) | Nothing |
| [Waze Travel Time](https://www.home-assistant.io/integrations/waze_travel_time/) | Driving time to the airport | Add the integration once, with any route |
| OpenStreetMap (Nominatim) | Finds the airport's position once during set-up | Nothing |
| An AI task (for example Google Gemini or OpenAI) | Reads bookings from images, PDFs and text | Optional |

## Installation

1. In HACS, open ⋮ → **Custom repositories**, add `https://github.com/lolander/flygbevakning` and choose the type
   **Integration**.
2. Install **Flight Watch** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration → Flight Watch**.
4. Set it up in three steps:
   1. **Airport and calendars:** the IATA code (for example `ARN`), the name used in texts, the calendars to watch,
      the calendar new flights are saved in, and how early to be at the airport.
   2. **Phones and travelers:** the phones that get every flight, and optionally the travelers. If you add travelers,
      a third step lets you choose the phones for each traveler.
   3. **Travel time and extras:**
      - the zone to drive from;
      - the airport position, which you can adjust on a map;
      - the pick-up margin and how early to remind;
      - the AI task;
      - which notifications to send;
      - the data sources.

You can change everything later under **Configure**, or with the cog on the Flights page (admins only). Configure opens a menu, so you can go straight to the part you want.

For "time to leave", also add **Waze Travel Time**: **Settings → Add integration → Waze Travel Time**. Any origin and
destination will do. Flight Watch only uses its service. You can turn off polling for that entry.

## Services

- `flygbevakning.refresh`: reads the calendars and the boards right away, and returns the upcoming flights.

## Privacy

- Everything runs in your Home Assistant.
- Bookings are stored in `.storage/flygbevakning_bookings`. Only logged-in admins can see them on the Flights page.
- When an AI task reads a booking, the image goes to that AI provider.
- Flight numbers are looked up on public flight boards.
- Your home zone's coordinates are only sent to Waze to calculate the driving time.

---

### På svenska

Flight Watch följer flygen i dina kalendrar och skickar notiser till de telefoner du väljer:
- förseningar;
- start och landning;
- gate och bagageband;
- **när det är dags att åka till flygplatsen**, både vid avresa och lämning och vid hämtning. Vid hämtning används den
  beräknade landningstiden live.

Installera via HACS (anpassat repo, typ Integration) och lägg sedan till **Flight Watch** under Enheter och tjänster.
Allt ställs in i gränssnittet och kan ändras under **Konfigurera**.
